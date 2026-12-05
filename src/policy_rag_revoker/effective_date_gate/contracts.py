"""Data contracts for half-open effective-date gating and amendment overlap checks."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ClauseValidityWindow:
    """Clause metadata with half-open effective window [effective_from, repealed_at)."""

    clause_id: str
    rule_id: str
    rule_family: str
    article_no: str
    heading: str
    exact_text: str
    normalized_text: str
    char_start: int
    char_end: int
    product_line: str
    jurisdiction: str
    effective_from: str
    repealed_at: str | None
    status: str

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
            "product_line": self.product_line,
            "jurisdiction": self.jurisdiction,
            "effective_from": self.effective_from,
            "repealed_at": self.repealed_at,
            "status": self.status,
        }


@dataclass(frozen=True)
class WindowEvaluation:
    """Temporal validity decision for one clause at a specific inquiry timestamp."""

    clause_id: str
    rule_id: str
    is_active: bool
    reason: str
    inquiry_ts: str
    effective_from: str
    repealed_at: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "clause_id": self.clause_id,
            "rule_id": self.rule_id,
            "is_active": self.is_active,
            "reason": self.reason,
            "inquiry_ts": self.inquiry_ts,
            "effective_from": self.effective_from,
            "repealed_at": self.repealed_at,
        }


@dataclass(frozen=True)
class OverlapConflict:
    """Detected overlap between two half-open effective windows in the same article scope."""

    rule_family: str
    article_no: str
    product_line: str
    jurisdiction: str
    left_rule_id: str
    left_clause_id: str
    left_window: tuple[str, str | None]
    right_rule_id: str
    right_clause_id: str
    right_window: tuple[str, str | None]
    overlap_start: str
    overlap_end: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_family": self.rule_family,
            "article_no": self.article_no,
            "product_line": self.product_line,
            "jurisdiction": self.jurisdiction,
            "left_rule_id": self.left_rule_id,
            "left_clause_id": self.left_clause_id,
            "left_window": list(self.left_window),
            "right_rule_id": self.right_rule_id,
            "right_clause_id": self.right_clause_id,
            "right_window": list(self.right_window),
            "overlap_start": self.overlap_start,
            "overlap_end": self.overlap_end,
        }


@dataclass(frozen=True)
class EffectiveGateSnapshot:
    """Active clauses filtered at inquiry_ts alongside cache and exclusion statistics."""

    inquiry_ts: str
    policy_hash: str
    cache_hit: bool
    active_clauses: list[ClauseValidityWindow] = field(default_factory=list)
    excluded_count: int = 0
    excluded_reasons: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "inquiry_ts": self.inquiry_ts,
            "policy_hash": self.policy_hash,
            "cache_hit": self.cache_hit,
            "active_count": len(self.active_clauses),
            "excluded_count": self.excluded_count,
            "excluded_reasons": dict(self.excluded_reasons),
            "active_clause_ids": [c.clause_id for c in self.active_clauses],
        }
