"""Service layer for sentence-level citation verification and repeal-safe answer drafting."""

from __future__ import annotations

from typing import Any, Sequence

from policy_rag_revoker.clause_hybrid_retriever.contracts import RetrievalBundle
from policy_rag_revoker.core.policy_wal_db import (
    RepealedCitationViolation,
    normalize_iso_timestamp,
)
from policy_rag_revoker.effective_date_gate.service import EffectiveDateGateService
from policy_rag_revoker.repeal_chain_propagator.service import RepealChainService

from .contracts import AnswerSentence, CitationAuditReport
from .grounding_verifier import (
    draft_evidence_sentences,
    split_answer_sentences,
    verify_sentences_against_active_clauses,
)


class SentenceCitationCheckService:
    """Drafts and verifies compliance answers with strict zero-repealed-citation enforcement."""

    def __init__(
        self,
        effective_gate: EffectiveDateGateService,
        repeal_service: RepealChainService,
        citation_config: dict[str, Any] | None = None,
    ) -> None:
        self.effective_gate = effective_gate
        self.repeal_service = repeal_service
        cfg = citation_config or {}
        self.temperature = float(cfg.get("temperature", 0.65))
        self.min_sentence_support = float(cfg.get("min_sentence_support", 0.24))
        self.min_calibrated_confidence = float(cfg.get("min_calibrated_confidence", 0.42))
        self.min_retrieval_fused_score = float(cfg.get("min_retrieval_fused_score", 0.18))
        self.max_answer_sentences = int(cfg.get("max_answer_sentences", 4))
        self.strict_zero_repealed = bool(cfg.get("strict_zero_repealed", True))

    def verify_draft_sentences(
        self,
        sentences: Sequence[AnswerSentence],
        *,
        inquiry_ts: str,
        top_fused_score: float = 0.75,
        product_line: str | None = None,
        jurisdiction: str | None = None,
        raise_on_repealed: bool = False,
    ) -> CitationAuditReport:
        """Audit caller-supplied sentences against strictly active clauses at inquiry_ts."""
        canonical_ts = normalize_iso_timestamp(inquiry_ts)
        gate_snapshot = self.effective_gate.get_active_clauses(
            canonical_ts,
            product_line=product_line,
            jurisdiction=jurisdiction,
        )
        active_by_id = {clause.clause_id: clause for clause in gate_snapshot.active_clauses}
        report = verify_sentences_against_active_clauses(
            sentences,
            active_by_id,
            inquiry_ts=canonical_ts,
            policy_hash=gate_snapshot.policy_hash,
            top_fused_score=top_fused_score,
            temperature=self.temperature,
            min_sentence_support=self.min_sentence_support,
            min_calibrated_confidence=self.min_calibrated_confidence,
            min_retrieval_fused_score=self.min_retrieval_fused_score,
        )
        if raise_on_repealed and report.repealed_citation_attempts:
            raise RepealedCitationViolation(
                f"Blocked repealed/inactive citations: {', '.join(report.repealed_citation_attempts)}",
                details={"repealed_clause_ids": report.repealed_citation_attempts},
            )
        return report

    def answer_and_verify(
        self,
        bundle: RetrievalBundle,
        *,
        product_line: str | None = None,
        jurisdiction: str | None = None,
    ) -> CitationAuditReport:
        """Draft evidence-backed sentences from a retrieval bundle and audit every sentence."""
        top_fused = bundle.hits[0].fused_score if bundle.hits else 0.0
        sentences = draft_evidence_sentences(
            bundle.query_text,
            bundle.hits,
            max_sentences=self.max_answer_sentences,
            min_hit_fused=self.min_retrieval_fused_score,
        )
        return self.verify_draft_sentences(
            sentences,
            inquiry_ts=bundle.inquiry_ts,
            top_fused_score=top_fused,
            product_line=product_line,
            jurisdiction=jurisdiction,
            raise_on_repealed=False,
        )

    def audit_freeform_answer(
        self,
        answer_text: str,
        cited_clause_ids: Sequence[str],
        *,
        inquiry_ts: str,
        top_fused_score: float = 0.72,
        raise_on_repealed: bool = False,
    ) -> CitationAuditReport:
        """Split a freeform draft into sentences and verify every sentence against active clauses."""
        parts = split_answer_sentences(answer_text)
        sentences = [
            AnswerSentence(
                sentence_index=idx,
                text=part,
                cited_clause_ids=tuple(cited_clause_ids),
            )
            for idx, part in enumerate(parts, 1)
        ]
        return self.verify_draft_sentences(
            sentences,
            inquiry_ts=inquiry_ts,
            top_fused_score=top_fused_score,
            raise_on_repealed=raise_on_repealed,
        )
