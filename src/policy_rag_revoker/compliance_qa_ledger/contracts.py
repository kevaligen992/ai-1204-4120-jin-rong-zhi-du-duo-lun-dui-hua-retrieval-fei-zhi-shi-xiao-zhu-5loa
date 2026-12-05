"""Data contracts for compliance Q&A orchestration and repeal-lineage audit ledger."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class PublishRuleCommand:
    """Command to parse, validate, and publish a regulatory statute."""

    rule_id: str
    rule_family: str
    title: str
    issuer: str
    product_line: str
    jurisdiction: str
    effective_from: str
    raw_text: str
    repealed_at: str | None = None
    reject_overlaps: bool = False


@dataclass(frozen=True)
class RepealRuleCommand:
    """Command to record a statute repeal or partial article amendment."""

    source_rule_id: str
    target_rule_id: str
    relation: str
    effective_at: str
    reason: str
    target_article_no: str | None = None


@dataclass(frozen=True)
class ComplianceAskCommand:
    """Command to execute a multi-turn compliance retrieval and verification turn."""

    session_id: str
    question: str
    product_line: str | None = None
    jurisdiction: str | None = None
    inquiry_date: str | None = None
    top_k: int = 5


@dataclass(frozen=True)
class LedgerEntryRecord:
    """Persisted Q&A compliance receipt with citation lineage and staleness status."""

    receipt_id: str
    session_id: str
    turn_index: int
    question: str
    resolved_query: str
    inquiry_date: str
    policy_hash: str
    abstained: bool
    refusal_reason: str
    answer_text: str
    calibrated_confidence: float
    zero_repealed_verified: bool
    stale_after_repeal: bool
    receipt_sha256: str
    created_at: str
    citations: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "receipt_id": self.receipt_id,
            "session_id": self.session_id,
            "turn_index": self.turn_index,
            "question": self.question,
            "resolved_query": self.resolved_query,
            "inquiry_date": self.inquiry_date,
            "policy_hash": self.policy_hash,
            "abstained": self.abstained,
            "refusal_reason": self.refusal_reason,
            "answer_text": self.answer_text,
            "calibrated_confidence": round(self.calibrated_confidence, 6),
            "zero_repealed_verified": self.zero_repealed_verified,
            "stale_after_repeal": self.stale_after_repeal,
            "receipt_sha256": self.receipt_sha256,
            "created_at": self.created_at,
            "citations": list(self.citations),
        }


@dataclass(frozen=True)
class ComplianceAskOutcome:
    """End-to-end outcome returned to callers after a compliance ask turn."""

    receipt_id: str
    session_id: str
    turn_index: int
    resolved_query: str
    product_line: str
    jurisdiction: str
    inquiry_date: str
    policy_hash: str
    abstained: bool
    refusal_reason: str
    answer_text: str
    calibrated_confidence: float
    zero_repealed_verified: bool
    retrieval_cache_hit: bool
    excluded_inactive_clauses: int
    citations: list[dict[str, Any]] = field(default_factory=list)
    sentence_verifications: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "receipt_id": self.receipt_id,
            "session_id": self.session_id,
            "turn_index": self.turn_index,
            "resolved_query": self.resolved_query,
            "product_line": self.product_line,
            "jurisdiction": self.jurisdiction,
            "inquiry_date": self.inquiry_date,
            "policy_hash": self.policy_hash,
            "abstained": self.abstained,
            "refusal_reason": self.refusal_reason,
            "answer_text": self.answer_text,
            "calibrated_confidence": round(self.calibrated_confidence, 6),
            "zero_repealed_verified": self.zero_repealed_verified,
            "retrieval_cache_hit": self.retrieval_cache_hit,
            "excluded_inactive_clauses": self.excluded_inactive_clauses,
            "citations": list(self.citations),
            "sentence_verifications": list(self.sentence_verifications),
        }


@dataclass(frozen=True)
class LineageAuditSummary:
    """Ledger integrity and repeal-invalidation propagation summary."""

    current_policy_hash: str
    total_receipts: int
    answered_receipts: int
    abstained_receipts: int
    stale_after_repeal_count: int
    invalidation_events_count: int
    all_receipt_hashes_valid: bool
    zero_repealed_invariant_holds: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "current_policy_hash": self.current_policy_hash,
            "total_receipts": self.total_receipts,
            "answered_receipts": self.answered_receipts,
            "abstained_receipts": self.abstained_receipts,
            "stale_after_repeal_count": self.stale_after_repeal_count,
            "invalidation_events_count": self.invalidation_events_count,
            "all_receipt_hashes_valid": self.all_receipt_hashes_valid,
            "zero_repealed_invariant_holds": self.zero_repealed_invariant_holds,
        }
