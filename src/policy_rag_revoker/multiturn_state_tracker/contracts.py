"""Data contracts for multi-turn regulatory context carryover and query resolution."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ComplianceTurnInput:
    """Single user compliance question in a multi-turn conversation."""

    session_id: str
    question: str
    product_line: str | None = None
    jurisdiction: str | None = None
    inquiry_date: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "question": self.question,
            "product_line": self.product_line,
            "jurisdiction": self.jurisdiction,
            "inquiry_date": self.inquiry_date,
        }


@dataclass(frozen=True)
class RegulatoryContextState:
    """Persisted compliance slot state carried across conversation turns."""

    session_id: str
    product_line: str
    jurisdiction: str
    inquiry_date: str
    topic_anchors: tuple[str, ...] = ()
    turn_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "product_line": self.product_line,
            "jurisdiction": self.jurisdiction,
            "inquiry_date": self.inquiry_date,
            "topic_anchors": list(self.topic_anchors),
            "turn_count": self.turn_count,
        }


@dataclass(frozen=True)
class ResolvedFollowUpQuery:
    """Expanded compliance query with carried-over slots and override provenance."""

    session_id: str
    turn_index: int
    raw_question: str
    resolved_query: str
    product_line: str
    jurisdiction: str
    inquiry_date: str
    is_followup: bool
    carried_slots: tuple[str, ...] = ()
    overridden_slots: tuple[str, ...] = ()
    topic_anchors: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "turn_index": self.turn_index,
            "raw_question": self.raw_question,
            "resolved_query": self.resolved_query,
            "product_line": self.product_line,
            "jurisdiction": self.jurisdiction,
            "inquiry_date": self.inquiry_date,
            "is_followup": self.is_followup,
            "carried_slots": list(self.carried_slots),
            "overridden_slots": list(self.overridden_slots),
            "topic_anchors": list(self.topic_anchors),
        }


@dataclass(frozen=True)
class SessionSnapshot:
    """Session state plus recent turn history for audit or diagnostics."""

    state: RegulatoryContextState
    recent_turns: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state.to_dict(),
            "recent_turns": list(self.recent_turns),
        }
