"""Service layer for SQLite WAL repeal propagation and policy-hash epoch tracking."""

from __future__ import annotations

import json
import sqlite3

from policy_rag_revoker.core.policy_wal_db import (
    PolicyWalDatabase,
    normalize_iso_timestamp,
    utc_now_iso,
)

from .contracts import (
    CacheProbeResult,
    PolicyEpochStamp,
    RepealEdgeRecord,
    RepealImpactReport,
)
from .repeal_graph_engine import (
    build_policy_cache_key,
    compute_policy_hash,
    compute_transitive_targets,
    probe_cache_validity,
    validate_acyclic_addition,
)


class RepealChainService:
    """Commits acyclic repeal edges and propagates policy-hash invalidation in SQLite WAL."""

    def __init__(self, db: PolicyWalDatabase) -> None:
        self.db = db

    def _load_edges_in_conn(self, conn: sqlite3.Connection) -> list[RepealEdgeRecord]:
        rows = conn.execute(
            """
            SELECT source_rule_id, target_rule_id, relation, target_article_no, effective_at, reason
            FROM repeal_edges
            ORDER BY edge_id ASC
            """
        ).fetchall()
        return [
            RepealEdgeRecord(
                source_rule_id=str(r["source_rule_id"]),
                target_rule_id=str(r["target_rule_id"]),
                relation=str(r["relation"]),
                target_article_no=str(r["target_article_no"]) if r["target_article_no"] else None,
                effective_at=str(r["effective_at"]),
                reason=str(r["reason"]),
            )
            for r in rows
        ]

    def _recompute_policy_hash_in_conn(self, conn: sqlite3.Connection) -> str:
        reg_rows = conn.execute(
            """
            SELECT rule_id, status, effective_from, repealed_at, content_sha256
            FROM regulations
            ORDER BY rule_id ASC
            """
        ).fetchall()
        clause_rows = conn.execute(
            """
            SELECT clause_id, status, repealed_at
            FROM clauses
            ORDER BY clause_id ASC
            """
        ).fetchall()
        edges = self._load_edges_in_conn(conn)
        reg_tuples = [
            (
                str(r["rule_id"]),
                str(r["status"]),
                str(r["effective_from"]),
                str(r["repealed_at"]) if r["repealed_at"] else None,
                str(r["content_sha256"]),
            )
            for r in reg_rows
        ]
        clause_tuples = [
            (
                str(c["clause_id"]),
                str(c["status"]),
                str(c["repealed_at"]) if c["repealed_at"] else None,
            )
            for c in clause_rows
        ]
        return compute_policy_hash(reg_tuples, clause_tuples, edges)

    def current_epoch(self) -> PolicyEpochStamp:
        """Return the latest committed policy epoch and policy graph hash."""
        with self.db.transaction() as conn:
            row = conn.execute(
                """
                SELECT epoch_id, policy_hash, trigger_event, affected_rule_ids_json, created_at
                FROM policy_epochs
                ORDER BY epoch_id DESC
                LIMIT 1
                """
            ).fetchone()
        if row is None:
            return PolicyEpochStamp(epoch_id=0, policy_hash="GENESIS", trigger_event="GENESIS")
        affected = tuple(json.loads(str(row["affected_rule_ids_json"])))
        return PolicyEpochStamp(
            epoch_id=int(row["epoch_id"]),
            policy_hash=str(row["policy_hash"]),
            trigger_event=str(row["trigger_event"]),
            affected_rule_ids=affected,
            created_at=str(row["created_at"]),
        )

    def bump_epoch_for_rule_change(
        self,
        trigger_event: str,
        affected_rule_ids: list[str],
    ) -> PolicyEpochStamp:
        """Recompute policy hash and append an epoch stamp after rule publication."""
        now_iso = utc_now_iso()
        with self.db.transaction() as conn:
            new_hash = self._recompute_policy_hash_in_conn(conn)
            cur = conn.execute(
                """
                INSERT INTO policy_epochs (policy_hash, trigger_event, affected_rule_ids_json, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (
                    new_hash,
                    trigger_event,
                    json.dumps(sorted(set(affected_rule_ids)), ensure_ascii=False),
                    now_iso,
                ),
            )
            epoch_id = int(cur.lastrowid)
        return PolicyEpochStamp(
            epoch_id=epoch_id,
            policy_hash=new_hash,
            trigger_event=trigger_event,
            affected_rule_ids=tuple(sorted(set(affected_rule_ids))),
            created_at=now_iso,
        )

    def record_repeal(self, edge: RepealEdgeRecord) -> RepealImpactReport:
        """Validate acyclicity, persist repeal edge, update clauses, and rotate policy hash."""
        canonical_edge = RepealEdgeRecord(
            source_rule_id=edge.source_rule_id.strip(),
            target_rule_id=edge.target_rule_id.strip(),
            relation=edge.relation.strip().upper(),
            target_article_no=edge.target_article_no.strip() if edge.target_article_no else None,
            effective_at=normalize_iso_timestamp(edge.effective_at),
            reason=edge.reason.strip(),
        )
        now_iso = utc_now_iso()
        with self.db.transaction() as conn:
            prev_row = conn.execute(
                "SELECT policy_hash FROM policy_epochs ORDER BY epoch_id DESC LIMIT 1"
            ).fetchone()
            previous_hash = str(prev_row["policy_hash"]) if prev_row else "GENESIS"

            existing_edges = self._load_edges_in_conn(conn)
            validate_acyclic_addition(existing_edges, canonical_edge)

            conn.execute(
                """
                INSERT INTO repeal_edges (
                    source_rule_id, target_rule_id, relation, target_article_no,
                    effective_at, reason, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    canonical_edge.source_rule_id,
                    canonical_edge.target_rule_id,
                    canonical_edge.relation,
                    canonical_edge.target_article_no,
                    canonical_edge.effective_at,
                    canonical_edge.reason,
                    now_iso,
                ),
            )

            all_edges = existing_edges + [canonical_edge]
            transitive_targets = compute_transitive_targets(all_edges, canonical_edge.source_rule_id)
            if canonical_edge.target_rule_id not in transitive_targets:
                transitive_targets.insert(0, canonical_edge.target_rule_id)

            repealed_clause_ids: list[str] = []
            if canonical_edge.relation == "PARTIAL_AMENDS" and canonical_edge.target_article_no:
                rows = conn.execute(
                    """
                    SELECT clause_id FROM clauses
                    WHERE rule_id = ? AND article_no = ?
                    ORDER BY char_start ASC
                    """,
                    (canonical_edge.target_rule_id, canonical_edge.target_article_no),
                ).fetchall()
                repealed_clause_ids = [str(r["clause_id"]) for r in rows]
                conn.execute(
                    """
                    UPDATE clauses
                    SET repealed_at = CASE
                        WHEN repealed_at IS NULL OR repealed_at > ? THEN ?
                        ELSE repealed_at
                    END,
                    status = 'PARTIALLY_REPEALED'
                    WHERE rule_id = ? AND article_no = ?
                    """,
                    (
                        canonical_edge.effective_at,
                        canonical_edge.effective_at,
                        canonical_edge.target_rule_id,
                        canonical_edge.target_article_no,
                    ),
                )
            else:
                for target_id in transitive_targets:
                    rows = conn.execute(
                        "SELECT clause_id FROM clauses WHERE rule_id = ? ORDER BY char_start ASC",
                        (target_id,),
                    ).fetchall()
                    repealed_clause_ids.extend(str(r["clause_id"]) for r in rows)
                    conn.execute(
                        """
                        UPDATE regulations
                        SET repealed_at = CASE
                            WHEN repealed_at IS NULL OR repealed_at > ? THEN ?
                            ELSE repealed_at
                        END,
                        status = 'REPEALED'
                        WHERE rule_id = ?
                        """,
                        (canonical_edge.effective_at, canonical_edge.effective_at, target_id),
                    )
                    conn.execute(
                        """
                        UPDATE clauses
                        SET repealed_at = CASE
                            WHEN repealed_at IS NULL OR repealed_at > ? THEN ?
                            ELSE repealed_at
                        END,
                        status = 'REPEALED'
                        WHERE rule_id = ?
                        """,
                        (canonical_edge.effective_at, canonical_edge.effective_at, target_id),
                    )

            new_hash = self._recompute_policy_hash_in_conn(conn)
            cur = conn.execute(
                """
                INSERT INTO policy_epochs (policy_hash, trigger_event, affected_rule_ids_json, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (
                    new_hash,
                    f"{canonical_edge.relation}:{canonical_edge.source_rule_id}->{canonical_edge.target_rule_id}",
                    json.dumps(transitive_targets, ensure_ascii=False),
                    now_iso,
                ),
            )
            epoch_id = int(cur.lastrowid)

        return RepealImpactReport(
            edge=canonical_edge,
            previous_policy_hash=previous_hash,
            new_policy_hash=new_hash,
            epoch_id=epoch_id,
            transitive_target_rules=transitive_targets,
            repealed_clause_ids=repealed_clause_ids,
            cache_invalidated=(new_hash != previous_hash),
        )

    def make_cache_key(self, namespace: str, *parts: str) -> tuple[str, str]:
        """Create a policy-hash-scoped cache key using the active epoch."""
        epoch = self.current_epoch()
        return build_policy_cache_key(namespace, epoch.policy_hash, *parts), epoch.policy_hash

    def validate_cache_entry(self, cache_key: str, cached_policy_hash: str) -> CacheProbeResult:
        """Check whether a cache entry is still valid under the current policy hash."""
        epoch = self.current_epoch()
        return probe_cache_validity(cache_key, cached_policy_hash, epoch.policy_hash)

    def list_edges(self) -> list[RepealEdgeRecord]:
        """Return all persisted repeal and amendment edges."""
        with self.db.transaction() as conn:
            return self._load_edges_in_conn(conn)
