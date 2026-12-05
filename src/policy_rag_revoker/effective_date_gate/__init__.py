"""Module 4: Half-open effective date interval evaluator and overlap detector."""

from .contracts import (
    ClauseValidityWindow,
    EffectiveGateSnapshot,
    OverlapConflict,
    WindowEvaluation,
)
from .service import EffectiveDateGateService

__all__ = [
    "ClauseValidityWindow",
    "EffectiveDateGateService",
    "EffectiveGateSnapshot",
    "OverlapConflict",
    "WindowEvaluation",
]
