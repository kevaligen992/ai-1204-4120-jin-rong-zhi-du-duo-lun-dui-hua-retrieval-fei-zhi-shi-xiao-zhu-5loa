"""SQLite WAL storage, atomic JSON manifest persistence, and domain exceptions."""

from __future__ import annotations

import contextlib
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from typing import Any, Iterator


class PolicyError(Exception):
    """Base exception for compliance policy retrieval and repeal propagation."""

    code: str = "POLICY_ERROR"

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}


class RepealCycleError(PolicyError):
    """Raised when a statute repeal or amendment edge introduces a directed cycle."""

    code: str = "REPEAL_CYCLE_DETECTED"


class EffectiveWindowOverlapError(PolicyError):
    """Raised when two active amendment windows overlap for the same article scope."""

    code: str = "EFFECTIVE_WINDOW_OVERLAP"


class RepealedCitationViolation(PolicyError):
    """Raised when an answer attempts to cite a repealed or inactive clause."""

    code: str = "REPEALED_CITATION_VIOLATION"


class UngroundedAnswerError(PolicyError):
    """Raised when drafted sentences lack sufficient active clause grounding."""

    code: str = "UNGROUNDED_ANSWER"


DEFAULT_CONFIG: dict[str, Any] = {
    "service_name": "policy_rag_revoker",
    "storage": {"wal_busy_timeout_ms": 5000, "synchronous_mode": "NORMAL"},
    "sectioner": {"min_clause_chars": 8, "preserve_exact_unicode_offsets": True},
    "multiturn": {
        "max_history_turns": 12,
        "default_jurisdiction": "CN-MAINLAND",
        "default_product_line": "general_compliance",
        "max_carried_topics": 5,
    },
    "retrieval": {
        "bm25_k1": 1.4,
        "bm25_b": 0.75,
        "dense_dim": 96,
        "rrf_k": 40,
        "bm25_weight": 0.48,
        "dense_weight": 0.52,
        "calibration_slope": 1.35,
        "default_top_k": 5,
        "min_lexical_or_dense_score": 0.12,
    },
    "citation_gate": {
        "temperature": 0.65,
        "min_sentence_support": 0.24,
        "min_calibrated_confidence": 0.42,
        "min_retrieval_fused_score": 0.18,
        "max_answer_sentences": 4,
        "strict_zero_repealed": True,
    },
}


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS regulations (
    rule_id TEXT PRIMARY KEY,
    rule_family TEXT NOT NULL,
    title TEXT NOT NULL,
    issuer TEXT NOT NULL,
    product_line TEXT NOT NULL,
    jurisdiction TEXT NOT NULL,
    effective_from TEXT NOT NULL,
    repealed_at TEXT,
    status TEXT NOT NULL DEFAULT 'ACTIVE',
    raw_text TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS clauses (
    clause_id TEXT PRIMARY KEY,
    rule_id TEXT NOT NULL,
    rule_family TEXT NOT NULL,
    article_no TEXT NOT NULL,
    clause_index INTEGER NOT NULL,
    heading TEXT NOT NULL,
    exact_text TEXT NOT NULL,
    normalized_text TEXT NOT NULL,
    char_start INTEGER NOT NULL,
    char_end INTEGER NOT NULL,
    product_line TEXT NOT NULL,
    jurisdiction TEXT NOT NULL,
    effective_from TEXT NOT NULL,
    repealed_at TEXT,
    status TEXT NOT NULL DEFAULT 'ACTIVE',
    FOREIGN KEY(rule_id) REFERENCES regulations(rule_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_clauses_rule_id ON clauses(rule_id);
CREATE INDEX IF NOT EXISTS idx_clauses_scope ON clauses(product_line, jurisdiction, status);
CREATE INDEX IF NOT EXISTS idx_clauses_family_article ON clauses(rule_family, article_no);

CREATE TABLE IF NOT EXISTS repeal_edges (
    edge_id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_rule_id TEXT NOT NULL,
    target_rule_id TEXT NOT NULL,
    relation TEXT NOT NULL,
    target_article_no TEXT,
    effective_at TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_repeal_source ON repeal_edges(source_rule_id);
CREATE INDEX IF NOT EXISTS idx_repeal_target ON repeal_edges(target_rule_id);

CREATE TABLE IF NOT EXISTS policy_epochs (
    epoch_id INTEGER PRIMARY KEY AUTOINCREMENT,
    policy_hash TEXT NOT NULL,
    trigger_event TEXT NOT NULL,
    affected_rule_ids_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    product_line TEXT NOT NULL,
    jurisdiction TEXT NOT NULL,
    inquiry_date TEXT NOT NULL,
    topic_anchors_json TEXT NOT NULL,
    turn_count INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS session_turns (
    turn_id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    turn_index INTEGER NOT NULL,
    raw_question TEXT NOT NULL,
    resolved_query TEXT NOT NULL,
    product_line TEXT NOT NULL,
    jurisdiction TEXT NOT NULL,
    inquiry_date TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY(session_id) REFERENCES sessions(session_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS qa_ledger (
    receipt_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    turn_index INTEGER NOT NULL,
    question TEXT NOT NULL,
    resolved_query TEXT NOT NULL,
    inquiry_date TEXT NOT NULL,
    policy_hash TEXT NOT NULL,
    abstained INTEGER NOT NULL,
    refusal_reason TEXT NOT NULL,
    answer_text TEXT NOT NULL,
    calibrated_confidence REAL NOT NULL,
    zero_repealed_verified INTEGER NOT NULL,
    stale_after_repeal INTEGER NOT NULL DEFAULT 0,
    receipt_sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ledger_citations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    receipt_id TEXT NOT NULL,
    sentence_index INTEGER NOT NULL,
    clause_id TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    article_no TEXT NOT NULL,
    char_start INTEGER NOT NULL,
    char_end INTEGER NOT NULL,
    support_score REAL NOT NULL,
    FOREIGN KEY(receipt_id) REFERENCES qa_ledger(receipt_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_ledger_citations_rule ON ledger_citations(rule_id);
CREATE INDEX IF NOT EXISTS idx_ledger_citations_clause ON ledger_citations(clause_id);

CREATE TABLE IF NOT EXISTS invalidation_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    policy_hash TEXT NOT NULL,
    source_rule_id TEXT NOT NULL,
    target_rule_id TEXT NOT NULL,
    affected_clauses_count INTEGER NOT NULL,
    impacted_receipts_count INTEGER NOT NULL,
    effective_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def utc_now_iso() -> str:
    """Return current UTC timestamp in second-precision ISO-8601 format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_iso_timestamp(value: str) -> str:
    """Normalize YYYY-MM-DD or ISO-8601 timestamp string into canonical UTC ISO form."""
    text = value.strip()
    if not text:
        raise ValueError("Timestamp string must not be empty")
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        datetime.strptime(text, "%Y-%m-%d")
        return f"{text}T00:00:00Z"
    normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    else:
        parsed = parsed.astimezone(timezone.utc)
    return parsed.strftime("%Y-%m-%dT%H:%M:%SZ")


def load_rag_config(config_path: str | Path | None = None) -> dict[str, Any]:
    """Load JSON configuration merged over built-in defaults."""
    merged = json.loads(json.dumps(DEFAULT_CONFIG))
    if config_path is None:
        env_path = os.environ.get("POLICY_CONFIG_PATH")
        if env_path:
            config_path = Path(env_path)
    if config_path is not None:
        path = Path(config_path)
        if path.is_file():
            loaded = json.loads(path.read_text(encoding="utf-8"))
            for section, value in loaded.items():
                if isinstance(value, dict) and isinstance(merged.get(section), dict):
                    merged[section].update(value)
                else:
                    merged[section] = value
    return merged


def atomic_write_json(target_path: str | Path, payload: dict[str, Any]) -> str:
    """Persist JSON manifest atomically via temp file + fsync + os.replace."""
    dest = Path(target_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
    digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=".tmp", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, dest)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise
    return digest


class PolicyWalDatabase:
    """SQLite WAL connection manager shared across compliance modules."""

    def __init__(self, db_path: str | Path, busy_timeout_ms: int = 5000) -> None:
        self.db_path = Path(db_path)
        self.busy_timeout_ms = max(500, int(busy_timeout_ms))
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize_schema()

    def connect(self) -> sqlite3.Connection:
        """Open a configured SQLite WAL connection."""
        conn = sqlite3.connect(str(self.db_path), timeout=self.busy_timeout_ms / 1000.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute(f"PRAGMA busy_timeout={self.busy_timeout_ms};")
        return conn

    @contextlib.contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Run statements inside an explicit SQLite transaction."""
        conn = self.connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def initialize_schema(self) -> None:
        """Create schema tables and seed initial policy epoch if empty."""
        with self.transaction() as conn:
            conn.executescript(SCHEMA_SQL)
            row = conn.execute("SELECT COUNT(*) AS cnt FROM policy_epochs").fetchone()
            if row and int(row["cnt"]) == 0:
                genesis_hash = hashlib.sha256(b"GENESIS_POLICY_EPOCH").hexdigest()
                conn.execute(
                    """
                    INSERT INTO policy_epochs (policy_hash, trigger_event, affected_rule_ids_json, created_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (genesis_hash, "GENESIS", "[]", utc_now_iso()),
                )

    def journal_mode(self) -> str:
        """Inspect active SQLite journal mode."""
        with self.transaction() as conn:
            row = conn.execute("PRAGMA journal_mode;").fetchone()
            return str(row[0]).lower() if row else ""
