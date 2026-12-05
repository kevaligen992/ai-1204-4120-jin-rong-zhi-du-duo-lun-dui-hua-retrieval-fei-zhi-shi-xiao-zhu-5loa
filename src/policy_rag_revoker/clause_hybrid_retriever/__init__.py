"""Module 5: Hybrid BM25 + dense semantic clause retriever with score calibration & RRF."""

from .contracts import (
    FusionCalibrationStats,
    RetrievalBundle,
    RetrievalRequest,
    ScoredClauseHit,
)
from .service import ClauseHybridRetrieverService

__all__ = [
    "ClauseHybridRetrieverService",
    "FusionCalibrationStats",
    "RetrievalBundle",
    "RetrievalRequest",
    "ScoredClauseHit",
]
