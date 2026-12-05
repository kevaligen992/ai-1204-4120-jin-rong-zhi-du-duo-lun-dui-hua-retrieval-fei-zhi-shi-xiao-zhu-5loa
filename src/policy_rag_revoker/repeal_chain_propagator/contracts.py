"""Data contracts for repeal chain graph propagation and cache invalidation epochs."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class RepealEdgeRecord:
    """Directed regulatory repeal or partial amendment edge."""

    source_rule_id: str
    target_rule_id: str
    relation: str
    effective_at: str
    reason: str
    target_article_no: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_rule_id": self.source_rule_id,
            "target_rule_id": self.target_rule_id,
            "relation": self.relation,
            "target_article_no": self.target_article_no,
            "effective_at": self.effective_at,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class PolicyEpochStamp:
    """Immutable policy graph hash and monotonically increasing epoch counter."""

    epoch_id: int
    policy_hash: str
    trigger_event: str
    affected_rule_ids: tuple[str, ...] = ()
    created_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "epoch_id": self.epoch_id,
            "policy_hash": self.policy_hash,
            "trigger_event": self.trigger_event,
            "affected_rule_ids": list(self.affected_rule_ids),
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class CacheProbeResult:
    """Result of validating a cache entry against the active policy graph hash."""

    cache_key: str
    expected_policy_hash: str
    active_policy_hash: str
    is_valid: bool
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "cache_key": self.cache_key,
            "expected_policy_hash": self.expected_policy_hash,
            "active_policy_hash": self.active_policy_hash,
            "is_valid": self.is_valid,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class RepealImpactReport:
    """Propagation summary emitted after committing a repeal or amendment edge."""

    edge: RepealEdgeRecord
    previous_policy_hash: str
    new_policy_hash: str
    epoch_id: int
    transitive_target_rules: list[str] = field(default_factory=list)
    repealed_clause_ids: list[str] = field(default_factory=list)
    cache_invalidated: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "edge": self.edge.to_dict(),
            "previous_policy_hash": self.previous_policy_hash,
            "new_policy_hash": self.new_policy_hash,
            "epoch_id": self.epoch_id,
            "transitive_target_rules": list(self.transitive_target_rules),
            "repealed_clause_ids": list(self.repealed_clause_ids),
            "repealed_clause_count": len(self.repealed_clause_ids),
            "cache_invalidated": self.cache_invalidated,
        }
