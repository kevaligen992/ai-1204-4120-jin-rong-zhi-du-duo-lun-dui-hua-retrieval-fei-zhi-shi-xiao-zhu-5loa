"""Data contracts for sentence-level citation verification and OOD refusal gating."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class CitationBinding:
    """Exact clause span bound to a drafted answer sentence."""

    clause_id: str
    rule_id: str
    article_no: str
    char_start: int
    char_end: int
    quote_excerpt: str
    support_score: float
    is_active_at_inquiry: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "clause_id": self.clause_id,
            "rule_id": self.rule_id,
            "article_no": self.article_no,
            "char_start": self.char_start,
            "char_end": self.char_end,
            "quote_excerpt": self.quote_excerpt,
            "support_score": round(self.support_score, 6),
            "is_active_at_inquiry": self.is_active_at_inquiry,
        }


@dataclass(frozen=True)
class AnswerSentence:
    """Candidate answer sentence paired with its candidate citation clause IDs."""

    sentence_index: int
    text: str
    cited_clause_ids: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "sentence_index": self.sentence_index,
            "text": self.text,
            "cited_clause_ids": list(self.cited_clause_ids),
        }


@dataclass(frozen=True)
class SentenceVerification:
    """Per-sentence grounding and repeal-safety audit verdict."""

    sentence_index: int
    text: str
    grounded: bool
    support_score: float
    repealed_violations: list[str] = field(default_factory=list)
    bindings: list[CitationBinding] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "sentence_index": self.sentence_index,
            "text": self.text,
            "grounded": self.grounded,
            "support_score": round(self.support_score, 6),
            "repealed_violations": list(self.repealed_violations),
            "bindings": [b.to_dict() for b in self.bindings],
        }


@dataclass(frozen=True)
class CitationAuditReport:
    """Complete sentence-by-sentence verification report with calibrated refusal decision."""

    inquiry_ts: str
    policy_hash: str
    abstained: bool
    refusal_reason: str
    answer_text: str
    calibrated_confidence: float
    grounding_ratio: float
    zero_repealed_verified: bool
    repealed_citation_attempts: list[str] = field(default_factory=list)
    sentence_verifications: list[SentenceVerification] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "inquiry_ts": self.inquiry_ts,
            "policy_hash": self.policy_hash,
            "abstained": self.abstained,
            "refusal_reason": self.refusal_reason,
            "answer_text": self.answer_text,
            "calibrated_confidence": round(self.calibrated_confidence, 6),
            "grounding_ratio": round(self.grounding_ratio, 6),
            "zero_repealed_verified": self.zero_repealed_verified,
            "repealed_citation_attempts": list(self.repealed_citation_attempts),
            "sentence_verifications": [s.to_dict() for s in self.sentence_verifications],
        }
