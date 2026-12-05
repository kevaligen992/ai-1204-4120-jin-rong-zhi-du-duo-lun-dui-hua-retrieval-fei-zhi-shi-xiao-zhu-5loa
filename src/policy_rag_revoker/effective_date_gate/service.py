"""Service layer for policy-hash-cached effective-date gating and overlap auditing."""

from __future__ import annotations

from collections import Counter

from policy_rag_revoker.core.policy_wal_db import (
    PolicyWalDatabase,
    normalize_iso_timestamp,
)
from policy_rag_revoker.repeal_chain_propagator.service import RepealChainService

from .contracts import (
    ClauseValidityWindow,
    EffectiveGateSnapshot,
    OverlapConflict,
    WindowEvaluation,
)
from .temporal_interval_gate import (
    assert_no_window_overlaps,
    detect_amendment_window_overlaps,
    evaluate_half_open_window,
)


class EffectiveDateGateService:
    """Filters active regulatory clauses at inquiry_ts with policy-hash cache invalidation."""

    def __init__(
        self,
        db: PolicyWalDatabase,
        repeal_service: RepealChainService,
    ) -> None:
        self.db = db
        self.repeal_service = repeal_service
        self._snapshot_cache: dict[str, tuple[str, EffectiveGateSnapshot]] = {}

    def _load_all_clauses(
        self,
        *,
        product_line: str | None = None,
        jurisdiction: str | None = None,
    ) -> list[ClauseValidityWindow]:
        query = """
            SELECT clause_id, rule_id, rule_family, article_no, heading,
                   exact_text, normalized_text, char_start, char_end,
                   product_line, jurisdiction, effective_from, repealed_at, status
            FROM clauses
            WHERE 1=1
        """
        params: list[str] = []
        if product_line and product_line != "general_compliance":
            query += " AND (product_line = ? OR product_line = 'general_compliance')"
            params.append(product_line)
        if jurisdiction and jurisdiction != "ALL":
            query += " AND (jurisdiction = ? OR jurisdiction = 'CN-MAINLAND')"
            params.append(jurisdiction)
        query += " ORDER BY effective_from ASC, clause_id ASC"
        with self.db.transaction() as conn:
            rows = conn.execute(query, params).fetchall()
        return [ClauseValidityWindow(**dict(row)) for row in rows]

    def get_active_clauses(
        self,
        inquiry_ts: str,
        *,
        product_line: str | None = None,
        jurisdiction: str | None = None,
    ) -> EffectiveGateSnapshot:
        """Return clauses strictly active on [effective_from, repealed_at) at inquiry_ts."""
        canonical_ts = normalize_iso_timestamp(inquiry_ts)
        scope_product = product_line or "ALL"
        scope_jurisdiction = jurisdiction or "ALL"
        cache_key, active_hash = self.repeal_service.make_cache_key(
            "effective_gate",
            canonical_ts,
            scope_product,
            scope_jurisdiction,
        )
        cached = self._snapshot_cache.get(cache_key)
        if cached is not None:
            cached_hash, cached_snapshot = cached
            probe = self.repeal_service.validate_cache_entry(cache_key, cached_hash)
            if probe.is_valid:
                return EffectiveGateSnapshot(
                    inquiry_ts=cached_snapshot.inquiry_ts,
                    policy_hash=cached_snapshot.policy_hash,
                    cache_hit=True,
                    active_clauses=list(cached_snapshot.active_clauses),
                    excluded_count=cached_snapshot.excluded_count,
                    excluded_reasons=dict(cached_snapshot.excluded_reasons),
                )

        # Purge stale entries whose policy_hash no longer matches active_hash (TRAP-54).
        stale_keys = [k for k, (h, _) in self._snapshot_cache.items() if h != active_hash]
        for key in stale_keys:
            self._snapshot_cache.pop(key, None)

        candidates = self._load_all_clauses(
            product_line=product_line,
            jurisdiction=jurisdiction,
        )
        active: list[ClauseValidityWindow] = []
        excluded_reasons: Counter[str] = Counter()
        for clause in candidates:
            verdict = evaluate_half_open_window(clause, canonical_ts)
            if verdict.is_active:
                active.append(clause)
            else:
                excluded_reasons[verdict.reason] += 1

        snapshot = EffectiveGateSnapshot(
            inquiry_ts=canonical_ts,
            policy_hash=active_hash,
            cache_hit=False,
            active_clauses=active,
            excluded_count=sum(excluded_reasons.values()),
            excluded_reasons=dict(excluded_reasons),
        )
        self._snapshot_cache[cache_key] = (active_hash, snapshot)
        return snapshot

    def evaluate_clause_by_id(self, clause_id: str, inquiry_ts: str) -> WindowEvaluation:
        """Evaluate a specific stored clause_id at inquiry_ts."""
        with self.db.transaction() as conn:
            row = conn.execute(
                """
                SELECT clause_id, rule_id, rule_family, article_no, heading,
                       exact_text, normalized_text, char_start, char_end,
                       product_line, jurisdiction, effective_from, repealed_at, status
                FROM clauses
                WHERE clause_id = ?
                """,
                (clause_id,),
            ).fetchone()
        if row is None:
            raise KeyError(f"Unknown clause_id: {clause_id}")
        window = ClauseValidityWindow(**dict(row))
        return evaluate_half_open_window(window, inquiry_ts)

    def audit_window_overlaps(self, *, strict: bool = False) -> list[OverlapConflict]:
        """Scan stored clauses for overlapping amendment windows (TRAP-25)."""
        all_clauses = self._load_all_clauses()
        if strict:
            assert_no_window_overlaps(all_clauses)
        return detect_amendment_window_overlaps(all_clauses)

    def cache_size(self) -> int:
        """Return number of currently retained cache entries."""
        return len(self._snapshot_cache)
