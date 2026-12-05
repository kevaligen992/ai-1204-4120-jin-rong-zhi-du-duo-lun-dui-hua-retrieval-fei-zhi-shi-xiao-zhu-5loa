"""Service layer for parsing and persisting regulatory clauses in SQLite WAL."""

from __future__ import annotations

from typing import Any

from policy_rag_revoker.core.policy_wal_db import (
    PolicyWalDatabase,
    normalize_iso_timestamp,
    utc_now_iso,
)

from .article_span_parser import parse_regulation_clauses, verify_unicode_offsets
from .contracts import (
    ClauseSpan,
    ParsedRegulation,
    RegulationDocument,
    UnicodeOffsetDiagnostic,
)


class RegulationSectionerService:
    """Parses financial compliance statutes and persists Unicode-exact clause spans."""

    def __init__(self, db: PolicyWalDatabase, min_clause_chars: int = 8) -> None:
        self.db = db
        self.min_clause_chars = max(1, int(min_clause_chars))

    def parse_only(self, document: RegulationDocument) -> ParsedRegulation:
        """Parse a regulation into clause spans without writing to SQLite."""
        canonical_doc = RegulationDocument(
            rule_id=document.rule_id.strip(),
            rule_family=document.rule_family.strip(),
            title=document.title.strip(),
            issuer=document.issuer.strip(),
            product_line=document.product_line.strip(),
            jurisdiction=document.jurisdiction.strip(),
            effective_from=normalize_iso_timestamp(document.effective_from),
            raw_text=document.raw_text,
            repealed_at=(
                normalize_iso_timestamp(document.repealed_at)
                if document.repealed_at
                else None
            ),
            status=document.status.strip().upper() or "ACTIVE",
        )
        return parse_regulation_clauses(canonical_doc, self.min_clause_chars)

    def ingest_regulation(self, document: RegulationDocument) -> ParsedRegulation:
        """Parse and atomically persist a regulation and all its clause spans."""
        parsed = self.parse_only(document)
        doc = parsed.document
        now_iso = utc_now_iso()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO regulations (
                    rule_id, rule_family, title, issuer, product_line, jurisdiction,
                    effective_from, repealed_at, status, raw_text, content_sha256, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(rule_id) DO UPDATE SET
                    rule_family=excluded.rule_family,
                    title=excluded.title,
                    issuer=excluded.issuer,
                    product_line=excluded.product_line,
                    jurisdiction=excluded.jurisdiction,
                    effective_from=excluded.effective_from,
                    repealed_at=excluded.repealed_at,
                    status=excluded.status,
                    raw_text=excluded.raw_text,
                    content_sha256=excluded.content_sha256
                """,
                (
                    doc.rule_id,
                    doc.rule_family,
                    doc.title,
                    doc.issuer,
                    doc.product_line,
                    doc.jurisdiction,
                    doc.effective_from,
                    doc.repealed_at,
                    doc.status,
                    doc.raw_text,
                    parsed.content_sha256,
                    now_iso,
                ),
            )
            conn.execute("DELETE FROM clauses WHERE rule_id = ?", (doc.rule_id,))
            conn.executemany(
                """
                INSERT INTO clauses (
                    clause_id, rule_id, rule_family, article_no, clause_index,
                    heading, exact_text, normalized_text, char_start, char_end,
                    product_line, jurisdiction, effective_from, repealed_at, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        c.clause_id,
                        c.rule_id,
                        c.rule_family,
                        c.article_no,
                        c.clause_index,
                        c.heading,
                        c.exact_text,
                        c.normalized_text,
                        c.char_start,
                        c.char_end,
                        c.product_line,
                        c.jurisdiction,
                        c.effective_from,
                        c.repealed_at,
                        c.status,
                    )
                    for c in parsed.clauses
                ],
            )
        return parsed

    def get_clauses_for_rule(self, rule_id: str) -> list[ClauseSpan]:
        """Fetch all persisted clause spans for a given regulation ID."""
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT clause_id, rule_id, rule_family, article_no, clause_index,
                       heading, exact_text, normalized_text, char_start, char_end,
                       product_line, jurisdiction, effective_from, repealed_at, status
                FROM clauses
                WHERE rule_id = ?
                ORDER BY char_start ASC
                """,
                (rule_id,),
            ).fetchall()
        return [ClauseSpan(**dict(row)) for row in rows]

    def verify_persisted_offsets(self, rule_id: str) -> UnicodeOffsetDiagnostic:
        """Re-verify stored clause offsets against stored raw regulation text."""
        with self.db.transaction() as conn:
            reg = conn.execute(
                "SELECT raw_text FROM regulations WHERE rule_id = ?", (rule_id,)
            ).fetchone()
            if reg is None:
                raise KeyError(f"Unknown rule_id: {rule_id}")
            raw_text = str(reg["raw_text"])
        clauses = self.get_clauses_for_rule(rule_id)
        return verify_unicode_offsets(raw_text, clauses)

    def list_regulations(self) -> list[dict[str, Any]]:
        """List stored regulations with clause counts."""
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT r.rule_id, r.rule_family, r.title, r.product_line, r.jurisdiction,
                       r.effective_from, r.repealed_at, r.status, COUNT(c.clause_id) AS clause_count
                FROM regulations r
                LEFT JOIN clauses c ON r.rule_id = c.rule_id
                GROUP BY r.rule_id
                ORDER BY r.effective_from ASC, r.rule_id ASC
                """
            ).fetchall()
        return [dict(row) for row in rows]
