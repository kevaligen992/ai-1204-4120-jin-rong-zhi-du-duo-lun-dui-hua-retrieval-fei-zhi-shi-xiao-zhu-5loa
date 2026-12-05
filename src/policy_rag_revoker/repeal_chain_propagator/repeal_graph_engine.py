"""Directed repeal graph cycle detector (TRAP-20) and policy-hash invalidator (TRAP-54)."""

from __future__ import annotations

from collections import deque
import hashlib
import json
from typing import Iterable, Sequence

from policy_rag_revoker.core.policy_wal_db import RepealCycleError

from .contracts import CacheProbeResult, RepealEdgeRecord

VALID_REPEAL_RELATIONS = frozenset({"REPEALS", "SUPERSEDES", "PARTIAL_AMENDS"})


def build_adjacency_list(edges: Iterable[RepealEdgeRecord]) -> dict[str, list[str]]:
    """Construct sorted directed adjacency list mapping source_rule_id -> target_rule_ids."""
    adjacency: dict[str, set[str]] = {}
    for edge in edges:
        adjacency.setdefault(edge.source_rule_id, set()).add(edge.target_rule_id)
        adjacency.setdefault(edge.target_rule_id, set())
    return {node: sorted(targets) for node, targets in sorted(adjacency.items())}


def find_directed_cycle(edges: Iterable[RepealEdgeRecord]) -> list[str] | None:
    """Detect any directed cycle via 3-color DFS and return the cycle path if found (TRAP-20)."""
    adjacency = build_adjacency_list(edges)
    color: dict[str, int] = {node: 0 for node in adjacency}
    stack: list[str] = []
    pos_in_stack: dict[str, int] = {}

    def dfs(node: str) -> list[str] | None:
        color[node] = 1
        pos_in_stack[node] = len(stack)
        stack.append(node)
        for neighbor in adjacency.get(node, ()):
            state = color.get(neighbor, 0)
            if state == 1:
                start_idx = pos_in_stack[neighbor]
                return stack[start_idx:] + [neighbor]
            if state == 0:
                found = dfs(neighbor)
                if found is not None:
                    return found
        stack.pop()
        pos_in_stack.pop(node, None)
        color[node] = 2
        return None

    for node in sorted(adjacency):
        if color[node] == 0:
            cycle = dfs(node)
            if cycle is not None:
                return cycle
    return None


def validate_acyclic_addition(
    existing_edges: Sequence[RepealEdgeRecord],
    candidate_edge: RepealEdgeRecord,
) -> None:
    """Validate relation type and reject self-loops or cycles before committing (TRAP-20)."""
    relation = candidate_edge.relation.strip().upper()
    if relation not in VALID_REPEAL_RELATIONS:
        raise ValueError(
            f"Unsupported repeal relation '{candidate_edge.relation}'; "
            f"expected one of {sorted(VALID_REPEAL_RELATIONS)}"
        )
    if candidate_edge.source_rule_id == candidate_edge.target_rule_id:
        raise RepealCycleError(
            f"Self-referential repeal edge rejected: {candidate_edge.source_rule_id} -> "
            f"{candidate_edge.target_rule_id}",
            details={"cycle": [candidate_edge.source_rule_id, candidate_edge.target_rule_id]},
        )
    combined = list(existing_edges) + [candidate_edge]
    cycle = find_directed_cycle(combined)
    if cycle is not None:
        raise RepealCycleError(
            f"Cyclic repeal chain rejected: {' -> '.join(cycle)}",
            details={"cycle": cycle},
        )


def compute_transitive_targets(
    edges: Iterable[RepealEdgeRecord],
    start_rule_id: str,
) -> list[str]:
    """Compute breadth-first transitive closure of target rules reachable from start_rule_id."""
    adjacency = build_adjacency_list(edges)
    visited: set[str] = set()
    ordered: list[str] = []
    queue: deque[str] = deque([start_rule_id])
    while queue:
        current = queue.popleft()
        for neighbor in adjacency.get(current, ()):
            if neighbor not in visited:
                visited.add(neighbor)
                ordered.append(neighbor)
                queue.append(neighbor)
    return ordered


def compute_policy_hash(
    regulation_fingerprints: Sequence[tuple[str, str, str, str | None, str]],
    clause_states: Sequence[tuple[str, str, str | None]],
    edges: Sequence[RepealEdgeRecord],
) -> str:
    """Compute canonical SHA-256 fingerprint over rules, clause validity, and repeal graph (TRAP-54)."""
    canonical_payload = {
        "regulations": sorted(
            [
                {
                    "rule_id": r_id,
                    "status": status,
                    "effective_from": eff,
                    "repealed_at": rep,
                    "content_sha256": sha,
                }
                for r_id, status, eff, rep, sha in regulation_fingerprints
            ],
            key=lambda item: item["rule_id"],
        ),
        "clauses": sorted(
            [
                {"clause_id": c_id, "status": c_status, "repealed_at": c_rep}
                for c_id, c_status, c_rep in clause_states
            ],
            key=lambda item: item["clause_id"],
        ),
        "repeal_edges": sorted(
            [
                {
                    "source": e.source_rule_id,
                    "target": e.target_rule_id,
                    "relation": e.relation,
                    "target_article_no": e.target_article_no,
                    "effective_at": e.effective_at,
                }
                for e in edges
            ],
            key=lambda item: (
                item["source"],
                item["target"],
                item["relation"],
                item["target_article_no"] or "",
                item["effective_at"],
            ),
        ),
    }
    encoded = json.dumps(canonical_payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_policy_cache_key(namespace: str, policy_hash: str, *parts: str) -> str:
    """Build deterministic cache key bound to the active policy graph hash (TRAP-54)."""
    joined = "|".join([namespace, policy_hash, *(str(p) for p in parts)])
    digest = hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16]
    return f"{namespace}:{policy_hash[:12]}:{digest}"


def probe_cache_validity(
    cache_key: str,
    cached_policy_hash: str,
    active_policy_hash: str,
) -> CacheProbeResult:
    """Verify whether a cached retrieval or gate entry matches the current policy hash (TRAP-54)."""
    is_valid = cached_policy_hash == active_policy_hash
    reason = "POLICY_HASH_MATCH" if is_valid else "STALE_POLICY_HASH_INVALIDATED"
    return CacheProbeResult(
        cache_key=cache_key,
        expected_policy_hash=cached_policy_hash,
        active_policy_hash=active_policy_hash,
        is_valid=is_valid,
        reason=reason,
    )
