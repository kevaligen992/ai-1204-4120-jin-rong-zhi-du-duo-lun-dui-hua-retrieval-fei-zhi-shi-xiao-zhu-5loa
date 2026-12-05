"""Service layer for persisting multi-turn financial compliance session state."""

from __future__ import annotations

import json

from policy_rag_revoker.core.policy_wal_db import PolicyWalDatabase, utc_now_iso

from .context_carryover import resolve_turn_context
from .contracts import (
    ComplianceTurnInput,
    RegulatoryContextState,
    ResolvedFollowUpQuery,
    SessionSnapshot,
)


class MultiturnStateService:
    """Manages multi-turn regulatory session state and follow-up resolution in SQLite WAL."""

    def __init__(
        self,
        db: PolicyWalDatabase,
        *,
        default_product_line: str = "general_compliance",
        default_jurisdiction: str = "CN-MAINLAND",
        max_history_turns: int = 12,
        max_carried_topics: int = 5,
    ) -> None:
        self.db = db
        self.default_product_line = default_product_line
        self.default_jurisdiction = default_jurisdiction
        self.max_history_turns = max(1, int(max_history_turns))
        self.max_carried_topics = max(1, int(max_carried_topics))

    def get_state(self, session_id: str) -> RegulatoryContextState | None:
        """Load current persisted context state for a compliance session."""
        with self.db.transaction() as conn:
            row = conn.execute(
                """
                SELECT session_id, product_line, jurisdiction, inquiry_date,
                       topic_anchors_json, turn_count
                FROM sessions
                WHERE session_id = ?
                """,
                (session_id,),
            ).fetchone()
        if row is None:
            return None
        anchors = tuple(json.loads(str(row["topic_anchors_json"])))
        return RegulatoryContextState(
            session_id=str(row["session_id"]),
            product_line=str(row["product_line"]),
            jurisdiction=str(row["jurisdiction"]),
            inquiry_date=str(row["inquiry_date"]),
            topic_anchors=anchors,
            turn_count=int(row["turn_count"]),
        )

    def advance_turn(
        self,
        turn_input: ComplianceTurnInput,
        *,
        default_inquiry_date: str = "2025-01-15T00:00:00Z",
    ) -> ResolvedFollowUpQuery:
        """Resolve a user turn against session state and persist updated context."""
        prior = self.get_state(turn_input.session_id)
        resolved, next_state = resolve_turn_context(
            turn_input,
            prior,
            default_product_line=self.default_product_line,
            default_jurisdiction=self.default_jurisdiction,
            default_inquiry_date=default_inquiry_date,
            max_carried_topics=self.max_carried_topics,
        )
        now_iso = utc_now_iso()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO sessions (
                    session_id, product_line, jurisdiction, inquiry_date,
                    topic_anchors_json, turn_count, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    product_line=excluded.product_line,
                    jurisdiction=excluded.jurisdiction,
                    inquiry_date=excluded.inquiry_date,
                    topic_anchors_json=excluded.topic_anchors_json,
                    turn_count=excluded.turn_count,
                    updated_at=excluded.updated_at
                """,
                (
                    next_state.session_id,
                    next_state.product_line,
                    next_state.jurisdiction,
                    next_state.inquiry_date,
                    json.dumps(list(next_state.topic_anchors), ensure_ascii=False),
                    next_state.turn_count,
                    now_iso,
                ),
            )
            conn.execute(
                """
                INSERT INTO session_turns (
                    session_id, turn_index, raw_question, resolved_query,
                    product_line, jurisdiction, inquiry_date, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    resolved.session_id,
                    resolved.turn_index,
                    resolved.raw_question,
                    resolved.resolved_query,
                    resolved.product_line,
                    resolved.jurisdiction,
                    resolved.inquiry_date,
                    now_iso,
                ),
            )
            conn.execute(
                """
                DELETE FROM session_turns
                WHERE session_id = ?
                  AND turn_id NOT IN (
                      SELECT turn_id FROM session_turns
                      WHERE session_id = ?
                      ORDER BY turn_index DESC
                      LIMIT ?
                  )
                """,
                (resolved.session_id, resolved.session_id, self.max_history_turns),
            )
        return resolved

    def get_snapshot(self, session_id: str) -> SessionSnapshot | None:
        """Return session state together with persisted recent turns."""
        state = self.get_state(session_id)
        if state is None:
            return None
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT turn_index, raw_question, resolved_query, product_line,
                       jurisdiction, inquiry_date, created_at
                FROM session_turns
                WHERE session_id = ?
                ORDER BY turn_index ASC
                """,
                (session_id,),
            ).fetchall()
        return SessionSnapshot(state=state, recent_turns=[dict(r) for r in rows])
