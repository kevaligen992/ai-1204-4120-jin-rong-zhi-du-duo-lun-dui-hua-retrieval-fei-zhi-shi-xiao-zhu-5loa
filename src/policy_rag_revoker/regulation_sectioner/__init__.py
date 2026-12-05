"""Module 1: Financial compliance statute and clause sectioning with Unicode offsets."""

from .contracts import (
    ClauseSpan,
    ParsedRegulation,
    RegulationDocument,
    UnicodeOffsetDiagnostic,
)
from .service import RegulationSectionerService

__all__ = [
    "ClauseSpan",
    "ParsedRegulation",
    "RegulationDocument",
    "RegulationSectionerService",
    "UnicodeOffsetDiagnostic",
]
