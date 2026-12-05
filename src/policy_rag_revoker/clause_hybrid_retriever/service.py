"""Service layer for policy-hash-cached hybrid clause retrieval over active rules."""

from __future__ import annotations

from typing import Any

from policy_rag_revoker.core.policy_wal_db import normalize_iso_timestamp
from policy_rag_revoker.effective_date_gate.service import EffectiveDateGateService
from policy_rag_revoker.repeal_chain_propagator.service import RepealChainService

from .contracts import RetrievalBundle, RetrievalRequest
from .hybrid_rrf_ranker import fuse_bm25_and_dense


class ClauseHybridRetrieverService:
    """Retrieves strictly active regulatory clauses with calibrated BM25+dense RRF fusion."""

    def __init__(
        self,
        effective_gate: EffectiveDateGateService,
        repeal_service: RepealChainService,
        retrieval_config: dict[str, Any] | None = None,
    ) -> None:
        self.effective_gate = effective_gate
        self.repeal_service = repeal_service
        cfg = retrieval_config or {}
        self.bm25_k1 = float(cfg.get("bm25_k1", 1.4))
        self.bm25_b = float(cfg.get("bm25_b", 0.75))
        self.dense_dim = int(cfg.get("dense_dim", 96))
        self.rrf_k = int(cfg.get("rrf_k", 40))
        self.bm25_weight = float(cfg.get("bm25_weight", 0.48))
        self.dense_weight = float(cfg.get("dense_weight", 0.52))
        self.calibration_slope = float(cfg.get("calibration_slope", 1.35))
        self.default_top_k = int(cfg.get("default_top_k", 5))
        self.min_signal = float(cfg.get("min_lexical_or_dense_score", 0.12))
        self._retrieval_cache: dict[str, tuple[str, RetrievalBundle]] = {}

    def retrieve(self, request: RetrievalRequest) -> RetrievalBundle:
        """Retrieve ranked active clauses; stale caches are invalidated on repeal (TRAP-54)."""
        canonical_ts = normalize_iso_timestamp(request.inquiry_ts)
        top_k = request.top_k if request.top_k > 0 else self.default_top_k
        cache_key, active_hash = self.repeal_service.make_cache_key(
            "hybrid_retriever",
            request.query_text.strip(),
            canonical_ts,
            request.product_line or "ALL",
            request.jurisdiction or "ALL",
            str(top_k),
        )
        cached = self._retrieval_cache.get(cache_key)
        if cached is not None:
            cached_hash, cached_bundle = cached
            probe = self.repeal_service.validate_cache_entry(cache_key, cached_hash)
            if probe.is_valid:
                return RetrievalBundle(
                    query_text=cached_bundle.query_text,
                    inquiry_ts=cached_bundle.inquiry_ts,
                    policy_hash=cached_bundle.policy_hash,
                    cache_hit=True,
                    excluded_inactive_count=cached_bundle.excluded_inactive_count,
                    hits=list(cached_bundle.hits),
                    calibration_stats=cached_bundle.calibration_stats,
                )

        # Evict stale retrieval results from previous policy epochs (TRAP-54).
        stale_keys = [k for k, (h, _) in self._retrieval_cache.items() if h != active_hash]
        for key in stale_keys:
            self._retrieval_cache.pop(key, None)

        gate_snapshot = self.effective_gate.get_active_clauses(
            canonical_ts,
            product_line=request.product_line,
            jurisdiction=request.jurisdiction,
        )
        hits, stats = fuse_bm25_and_dense(
            request.query_text,
            gate_snapshot.active_clauses,
            bm25_k1=self.bm25_k1,
            bm25_b=self.bm25_b,
            dense_dim=self.dense_dim,
            rrf_k=self.rrf_k,
            bm25_weight=self.bm25_weight,
            dense_weight=self.dense_weight,
            calibration_slope=self.calibration_slope,
            top_k=top_k,
            min_signal=self.min_signal,
        )
        bundle = RetrievalBundle(
            query_text=request.query_text,
            inquiry_ts=canonical_ts,
            policy_hash=gate_snapshot.policy_hash,
            cache_hit=False,
            excluded_inactive_count=gate_snapshot.excluded_count,
            hits=hits,
            calibration_stats=stats,
        )
        self._retrieval_cache[cache_key] = (gate_snapshot.policy_hash, bundle)
        return bundle

    def cache_size(self) -> int:
        """Return count of active policy-hash-scoped retrieval cache entries."""
        return len(self._retrieval_cache)
