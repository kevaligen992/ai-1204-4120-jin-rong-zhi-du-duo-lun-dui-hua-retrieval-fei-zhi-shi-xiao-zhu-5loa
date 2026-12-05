"""Data contracts for compliance regulation parsing and exact Unicode spans."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class RegulationDocument:
    """Raw regulatory document submitted for clause sectioning and storage."""

    rule_id: str
    rule_family: str
    title: str
    issuer: str
    product_line: str
    jurisdiction: str
    effective_from: str
    raw_text: str
    repealed_at: str | None = None
    status: str = "ACTIVE"

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "rule_family": self.rule_family,
            "title": self.title,
            "issuer": self.issuer,
            "product_line": self.product_line,
            "jurisdiction": self.jurisdiction,
            "effective_from": self.effective_from,
            "repealed_at": self.repealed_at,
            "status": self.status,
            "raw_text_length": len(self.raw_text),
        }


@dataclass(frozen=True)
class ClauseSpan:
    """Single parsed statutory clause preserving exact Unicode offsets [start, end)."""

    clause_id: str
    rule_id: str
    rule_family: str
    article_no: str
    clause_index: int
    heading: str
    exact_text: str
    normalized_text: str
    char_start: int
    char_end: int
    product_line: str
    jurisdiction: str
    effective_from: str
    repealed_at: str | None = None
    status: str = "ACTIVE"

    def to_dict(self) -> dict[str, Any]:
        return {
            "clause_id": self.clause_id,
            "rule_id": self.rule_id,
            "rule_family": self.rule_family,
            "article_no": self.article_no,
            "clause_index": self.clause_index,
            "heading": self.heading,
            "exact_text": self.exact_text,
            "normalized_text": self.normalized_text,
            "char_start": self.char_start,
            "char_end": self.char_end,
            "product_line": self.product_line,
            "jurisdiction": self.jurisdiction,
            "effective_from": self.effective_from,
            "repealed_at": self.repealed_at,
            "status": self.status,
        }


@dataclass(frozen=True)
class UnicodeOffsetDiagnostic:
    """Offset fidelity verification report for TRAP-45 Unicode boundary handling."""

    total_clauses: int
    verified_exact_slices: int
    fullwidth_or_nfkc_shifted_clauses: int
    max_length_delta_after_nfkc: int
    all_offsets_valid: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_clauses": self.total_clauses,
            "verified_exact_slices": self.verified_exact_slices,
            "fullwidth_or_nfkc_shifted_clauses": self.fullwidth_or_nfkc_shifted_clauses,
            "max_length_delta_after_nfkc": self.max_length_delta_after_nfkc,
            "all_offsets_valid": self.all_offsets_valid,
        }


@dataclass(frozen=True)
class ParsedRegulation:
    """Complete parsing output including clauses, SHA-256 hash, and offset diagnostics."""

    document: RegulationDocument
    content_sha256: str
    clauses: list[ClauseSpan] = field(default_factory=list)
    diagnostic: UnicodeOffsetDiagnostic | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "document": self.document.to_dict(),
            "content_sha256": self.content_sha256,
            "clause_count": len(self.clauses),
            "clauses": [c.to_dict() for c in self.clauses],
            "diagnostic": self.diagnostic.to_dict() if self.diagnostic else None,
        }
