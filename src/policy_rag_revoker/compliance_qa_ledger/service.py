"""Service layer coordinating all 7 compliance modules over SQLite WAL."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from policy_rag_revoker.clause_hybrid_retriever.contracts import RetrievalRequest
from policy_rag_revoker.clause_hybrid_retriever.service import (
    ClauseHybridRetrieverService,
)
from policy_rag_revoker.core.policy_wal_db import (
    PolicyWalDatabase,
    load_rag_config,
    utc_now_iso,
)
from policy_rag_revoker.effective_date_gate.service import EffectiveDateGateService
from policy_rag_revoker.multiturn_state_tracker.contracts import ComplianceTurnInput
from policy_rag_revoker.multiturn_state_tracker.service import MultiturnStateService
from policy_rag_revoker.regulation_sectioner.contracts import RegulationDocument
from policy_rag_revoker.regulation_sectioner.service import RegulationSectionerService
from policy_rag_revoker.repeal_chain_propagator.contracts import RepealEdgeRecord
from policy_rag_revoker.repeal_chain_propagator.service import RepealChainService
from policy_rag_revoker.sentence_citation_check.service import (
    SentenceCitationCheckService,
)

from .contracts import (
    ComplianceAskCommand,
    ComplianceAskOutcome,
    LedgerEntryRecord,
    LineageAuditSummary,
    PublishRuleCommand,
    RepealRuleCommand,
)
from .lineage_orchestrator import (
    build_lineage_audit_summary,
    build_receipt_id,
    compute_receipt_sha256,
    find_impacted_receipt_ids,
    flatten_audit_citations,
)


class ComplianceQALedgerService:
    """Unified orchestrator propagating rule updates & repeals across M1..M7."""

    def __init__(
        self,
        db_path: str | Path,
        config_path: str | Path | None = None,
    ) -> None:
        self.config = load_rag_config(config_path)
        storage_cfg = self.config.get("storage", {})
        self.db = PolicyWalDatabase(
            db_path,
            busy_timeout_ms=int(storage_cfg.get("wal_busy_timeout_ms", 5000)),
        )
        sectioner_cfg = self.config.get("sectioner", {})
        multiturn_cfg = self.config.get("multiturn", {})

        self.sectioner = RegulationSectionerService(
            self.db,
            min_clause_chars=int(sectioner_cfg.get("min_clause_chars", 8)),
        )
        self.state_tracker = MultiturnStateService(
            self.db,
            default_product_line=str(
                multiturn_cfg.get("default_product_line", "general_compliance")
            ),
            default_jurisdiction=str(
                multiturn_cfg.get("default_jurisdiction", "CN-MAINLAND")
            ),
            max_history_turns=int(multiturn_cfg.get("max_history_turns", 12)),
            max_carried_topics=int(multiturn_cfg.get("max_carried_topics", 5)),
        )
        self.repeal_chain = RepealChainService(self.db)
        self.effective_gate = EffectiveDateGateService(self.db, self.repeal_chain)
        self.retriever = ClauseHybridRetrieverService(
            self.effective_gate,
            self.repeal_chain,
            retrieval_config=self.config.get("retrieval", {}),
        )
        self.citation_checker = SentenceCitationCheckService(
            self.effective_gate,
            self.repeal_chain,
            citation_config=self.config.get("citation_gate", {}),
        )

    def publish_rule(self, command: PublishRuleCommand) -> dict[str, Any]:
        """Ingest a regulation, audit amendment overlaps, and rotate policy epoch."""
        doc = RegulationDocument(
            rule_id=command.rule_id,
            rule_family=command.rule_family,
            title=command.title,
            issuer=command.issuer,
            product_line=command.product_line,
            jurisdiction=command.jurisdiction,
            effective_from=command.effective_from,
            raw_text=command.raw_text,
            repealed_at=command.repealed_at,
        )
        parsed = self.sectioner.ingest_regulation(doc)
        overlaps = self.effective_gate.audit_window_overlaps(
            strict=command.reject_overlaps
        )
        epoch = self.repeal_chain.bump_epoch_for_rule_change(
            f"PUBLISH:{parsed.document.rule_id}",
            [parsed.document.rule_id],
        )
        return {
            "rule_id": parsed.document.rule_id,
            "clause_count": len(parsed.clauses),
            "content_sha256": parsed.content_sha256,
            "unicode_diagnostic": parsed.diagnostic.to_dict() if parsed.diagnostic else None,
            "overlap_conflicts": [c.to_dict() for c in overlaps],
            "epoch": epoch.to_dict(),
        }

    def repeal_rule(self, command: RepealRuleCommand) -> dict[str, Any]:
        """Record an acyclic repeal edge and propagate invalidation across M3->M4->M5->M6->M7."""
        edge = RepealEdgeRecord(
            source_rule_id=command.source_rule_id,
            target_rule_id=command.target_rule_id,
            relation=command.relation,
            effective_at=command.effective_at,
            reason=command.reason,
            target_article_no=command.target_article_no,
        )
        impact = self.repeal_chain.record_repeal(edge)
        existing_entries = self.query_ledger(limit=1000)
        impacted_receipt_ids = find_impacted_receipt_ids(
            existing_entries,
            impact.repealed_clause_ids,
            impact.edge.effective_at,
        )
        now_iso = utc_now_iso()
        with self.db.transaction() as conn:
            for receipt_id in impacted_receipt_ids:
                conn.execute(
                    "UPDATE qa_ledger SET stale_after_repeal = 1 WHERE receipt_id = ?",
                    (receipt_id,),
                )
            conn.execute(
                """
                INSERT INTO invalidation_events (
                    policy_hash, source_rule_id, target_rule_id,
                    affected_clauses_count, impacted_receipts_count,
                    effective_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    impact.new_policy_hash,
                    impact.edge.source_rule_id,
                    impact.edge.target_rule_id,
                    len(impact.repealed_clause_ids),
                    len(impacted_receipt_ids),
                    impact.edge.effective_at,
                    now_iso,
                ),
            )
        # Immediately probe M4 & M5 with new epoch to confirm cache eviction.
        gate_post_probe = self.effective_gate.get_active_clauses(impact.edge.effective_at)
        return {
            "impact": impact.to_dict(),
            "impacted_receipt_ids": impacted_receipt_ids,
            "gate_active_count_at_effective_at": len(gate_post_probe.active_clauses),
            "gate_cache_hit_after_repeal": gate_post_probe.cache_hit,
            "policy_hash": impact.new_policy_hash,
        }

    def ask(self, command: ComplianceAskCommand) -> ComplianceAskOutcome:
        """Execute multi-turn compliance Q&A with retrieval, verification, and ledger logging."""
        turn_input = ComplianceTurnInput(
            session_id=command.session_id,
            question=command.question,
            product_line=command.product_line,
            jurisdiction=command.jurisdiction,
            inquiry_date=command.inquiry_date,
        )
        resolved = self.state_tracker.advance_turn(turn_input)
        retrieval_req = RetrievalRequest(
            query_text=resolved.resolved_query,
            inquiry_ts=resolved.inquiry_date,
            product_line=resolved.product_line,
            jurisdiction=resolved.jurisdiction,
            top_k=command.top_k,
        )
        bundle = self.retriever.retrieve(retrieval_req)
        audit = self.citation_checker.answer_and_verify(
            bundle,
            product_line=resolved.product_line,
            jurisdiction=resolved.jurisdiction,
        )
        sent_dicts = [s.to_dict() for s in audit.sentence_verifications]
        citations = [] if audit.abstained else flatten_audit_citations(sent_dicts)
        receipt_id = build_receipt_id(
            resolved.session_id, resolved.turn_index, audit.policy_hash
        )
        receipt_sha = compute_receipt_sha256(
            receipt_id=receipt_id,
            session_id=resolved.session_id,
            turn_index=resolved.turn_index,
            inquiry_date=resolved.inquiry_date,
            policy_hash=audit.policy_hash,
            abstained=audit.abstained,
            answer_text=audit.answer_text,
            cited_clause_ids=[c["clause_id"] for c in citations],
        )
        now_iso = utc_now_iso()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO qa_ledger (
                    receipt_id, session_id, turn_index, question, resolved_query,
                    inquiry_date, policy_hash, abstained, refusal_reason, answer_text,
                    calibrated_confidence, zero_repealed_verified, stale_after_repeal,
                    receipt_sha256, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                """,
                (
                    receipt_id,
                    resolved.session_id,
                    resolved.turn_index,
                    resolved.raw_question,
                    resolved.resolved_query,
                    resolved.inquiry_date,
                    audit.policy_hash,
                    1 if audit.abstained else 0,
                    audit.refusal_reason,
                    audit.answer_text,
                    audit.calibrated_confidence,
                    1 if audit.zero_repealed_verified else 0,
                    receipt_sha,
                    now_iso,
                ),
            )
            conn.execute("DELETE FROM ledger_citations WHERE receipt_id = ?", (receipt_id,))
            conn.executemany(
                """
                INSERT INTO ledger_citations (
                    receipt_id, sentence_index, clause_id, rule_id,
                    article_no, char_start, char_end, support_score
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        receipt_id,
                        c["sentence_index"],
                        c["clause_id"],
                        c["rule_id"],
                        c["article_no"],
                        c["char_start"],
                        c["char_end"],
                        c["support_score"],
                    )
                    for c in citations
                ],
            )

        return ComplianceAskOutcome(
            receipt_id=receipt_id,
            session_id=resolved.session_id,
            turn_index=resolved.turn_index,
            resolved_query=resolved.resolved_query,
            product_line=resolved.product_line,
            jurisdiction=resolved.jurisdiction,
            inquiry_date=resolved.inquiry_date,
            policy_hash=audit.policy_hash,
            abstained=audit.abstained,
            refusal_reason=audit.refusal_reason,
            answer_text=audit.answer_text,
            calibrated_confidence=audit.calibrated_confidence,
            zero_repealed_verified=audit.zero_repealed_verified,
            retrieval_cache_hit=bundle.cache_hit,
            excluded_inactive_clauses=bundle.excluded_inactive_count,
            citations=citations,
            sentence_verifications=sent_dicts,
        )

    def query_ledger(
        self,
        *,
        session_id: str | None = None,
        limit: int = 50,
    ) -> list[LedgerEntryRecord]:
        """Fetch persisted compliance Q&A ledger entries with their citations."""
        with self.db.transaction() as conn:
            if session_id:
                rows = conn.execute(
                    """
                    SELECT * FROM qa_ledger
                    WHERE session_id = ?
                    ORDER BY created_at DESC, turn_index DESC
                    LIMIT ?
                    """,
                    (session_id, max(1, int(limit))),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM qa_ledger
                    ORDER BY created_at DESC, turn_index DESC
                    LIMIT ?
                    """,
                    (max(1, int(limit)),),
                ).fetchall()
            entries: list[LedgerEntryRecord] = []
            for row in rows:
                cit_rows = conn.execute(
                    """
                    SELECT sentence_index, clause_id, rule_id, article_no,
                           char_start, char_end, support_score
                    FROM ledger_citations
                    WHERE receipt_id = ?
                    ORDER BY sentence_index ASC, id ASC
                    """,
                    (row["receipt_id"],),
                ).fetchall()
                entries.append(
                    LedgerEntryRecord(
                        receipt_id=str(row["receipt_id"]),
                        session_id=str(row["session_id"]),
                        turn_index=int(row["turn_index"]),
                        question=str(row["question"]),
                        resolved_query=str(row["resolved_query"]),
                        inquiry_date=str(row["inquiry_date"]),
                        policy_hash=str(row["policy_hash"]),
                        abstained=bool(row["abstained"]),
                        refusal_reason=str(row["refusal_reason"]),
                        answer_text=str(row["answer_text"]),
                        calibrated_confidence=float(row["calibrated_confidence"]),
                        zero_repealed_verified=bool(row["zero_repealed_verified"]),
                        stale_after_repeal=bool(row["stale_after_repeal"]),
                        receipt_sha256=str(row["receipt_sha256"]),
                        created_at=str(row["created_at"]),
                        citations=[dict(c) for c in cit_rows],
                    )
                )
        return entries

    def audit_lineage(self) -> LineageAuditSummary:
        """Run full cryptographic and invalidation-lineage audit across the Q&A ledger."""
        entries = self.query_ledger(limit=1000)
        epoch = self.repeal_chain.current_epoch()
        with self.db.transaction() as conn:
            ev_row = conn.execute("SELECT COUNT(*) AS cnt FROM invalidation_events").fetchone()
            event_count = int(ev_row["cnt"]) if ev_row else 0
        return build_lineage_audit_summary(
            current_policy_hash=epoch.policy_hash,
            entries=entries,
            invalidation_events_count=event_count,
        )
