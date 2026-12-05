"""Data contracts for hybrid BM25 + dense semantic compliance clause retrieval."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class RetrievalRequest:
    """Query specification scoped to an effective inquiry timestamp and business line."""

    query_text: str
    inquiry_ts: str
    product_line: str | None = None
    jurisdiction: str | None = None
    top_k: int = 5

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_text": self.query_text,
            "inquiry_ts": self.inquiry_ts,
            "product_line": self.product_line,
            "jurisdiction": self.jurisdiction,
            "top_k": self.top_k,
        }


@dataclass(frozen=True)
class ScoredClauseHit:
    """Single retrieved active clause with calibrated BM25, dense, and RRF scores."""

    clause_id: str
    rule_id: str
    rule_family: str
    article_no: str
    heading: str
    exact_text: str
    normalized_text: str
    char_start: int
    char_end: int
    effective_from: str
    repealed_at: str | None
    raw_bm25: float
    calibrated_bm25: float
    raw_dense_cosine: float
    calibrated_dense: float
    rrf_score: float
    fused_score: float
    bm25_rank: int
    dense_rank: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "clause_id": self.clause_id,
            "rule_id": self.rule_id,
            "rule_family": self.rule_family,
            "article_no": self.article_no,
            "heading": self.heading,
            "exact_text": self.exact_text,
            "char_start": self.char_start,
            "char_end": self.char_end,
            "effective_from": self.effective_from,
            "repealed_at": self.repealed_at,
            "raw_bm25": round(self.raw_bm25, 6),
            "calibrated_bm25": round(self.calibrated_bm25, 6),
            "raw_dense_cosine": round(self.raw_dense_cosine, 6),
            "calibrated_dense": round(self.calibrated_dense, 6),
            "rrf_score": round(self.rrf_score, 6),
            "fused_score": round(self.fused_score, 6),
            "bm25_rank": self.bm25_rank,
            "dense_rank": self.dense_rank,
        }


@dataclass(frozen=True)
class FusionCalibrationStats:
    """Distribution diagnostics confirming calibrated heterogeneous fusion (TRAP-50)."""

    candidate_count: int
    bm25_mean: float
    bm25_std: float
    dense_mean: float
    dense_std: float
    rrf_k: int
    bm25_weight: float
    dense_weight: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "candidate_count": self.candidate_count,
            "bm25_mean": round(self.bm25_mean, 6),
            "bm25_std": round(self.bm25_std, 6),
            "dense_mean": round(self.dense_mean, 6),
            "dense_std": round(self.dense_std, 6),
            "rrf_k": self.rrf_k,
            "bm25_weight": self.bm25_weight,
            "dense_weight": self.dense_weight,
        }


@dataclass(frozen=True)
class RetrievalBundle:
    """Complete retrieval output bound to an active policy hash and cache status."""

    query_text: str
    inquiry_ts: str
    policy_hash: str
    cache_hit: bool
    excluded_inactive_count: int
    hits: list[ScoredClauseHit] = field(default_factory=list)
    calibration_stats: FusionCalibrationStats | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_text": self.query_text,
            "inquiry_ts": self.inquiry_ts,
            "policy_hash": self.policy_hash,
            "cache_hit": self.cache_hit,
            "excluded_inactive_count": self.excluded_inactive_count,
            "hit_count": len(self.hits),
            "hits": [h.to_dict() for h in self.hits],
            "calibration_stats": (
                self.calibration_stats.to_dict() if self.calibration_stats else None
            ),
        }
