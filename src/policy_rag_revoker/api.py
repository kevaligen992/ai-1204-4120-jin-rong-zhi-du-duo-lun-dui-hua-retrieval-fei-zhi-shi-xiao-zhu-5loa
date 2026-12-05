"""Pure-stdlib HTTP JSON API server and router for policy_rag_revoker."""

from __future__ import annotations

import argparse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from policy_rag_revoker.compliance_qa_ledger.contracts import (
    ComplianceAskCommand,
    PublishRuleCommand,
    RepealRuleCommand,
)
from policy_rag_revoker.compliance_qa_ledger.service import ComplianceQALedgerService
from policy_rag_revoker.core.policy_wal_db import (
    EffectiveWindowOverlapError,
    PolicyError,
    RepealCycleError,
)

ROUTES_CATALOG: tuple[dict[str, str], ...] = (
    {"method": "GET", "path": "/healthz", "summary": "Liveness probe and active policy hash"},
    {"method": "GET", "path": "/routes", "summary": "List available JSON API endpoints"},
    {"method": "POST", "path": "/api/rules/publish", "summary": "Parse and publish a regulation"},
    {"method": "POST", "path": "/api/rules/repeal", "summary": "Record repeal edge and propagate invalidation"},
    {"method": "POST", "path": "/api/ask", "summary": "Execute multi-turn compliance Q&A and citation check"},
    {"method": "GET", "path": "/api/ledger", "summary": "Inspect compliance Q&A receipts and lineage audit"},
)


def route_policy_api(
    method: str,
    raw_path: str,
    body: dict[str, Any] | None,
    service: ComplianceQALedgerService,
) -> tuple[int, dict[str, Any]]:
    """Pure HTTP router mapping compliance endpoints to ComplianceQALedgerService."""
    verb = method.upper()
    parsed = urlparse(raw_path)
    path = parsed.path.rstrip("/") or "/"
    query = parse_qs(parsed.query)
    payload = body or {}

    if verb == "GET" and path == "/healthz":
        epoch = service.repeal_chain.current_epoch()
        return HTTPStatus.OK, {
            "status": "ok",
            "service": "policy_rag_revoker",
            "journal_mode": service.db.journal_mode(),
            "epoch_id": epoch.epoch_id,
            "policy_hash": epoch.policy_hash,
        }

    if verb == "GET" and path == "/routes":
        return HTTPStatus.OK, {"routes": list(ROUTES_CATALOG)}

    if verb == "POST" and path == "/api/rules/publish":
        required = ("rule_id", "rule_family", "title", "product_line", "effective_from", "raw_text")
        missing = [field for field in required if not payload.get(field)]
        if missing:
            return HTTPStatus.BAD_REQUEST, {
                "error": "MISSING_FIELDS",
                "missing": missing,
            }
        try:
            result = service.publish_rule(
                PublishRuleCommand(
                    rule_id=str(payload["rule_id"]),
                    rule_family=str(payload["rule_family"]),
                    title=str(payload["title"]),
                    issuer=str(payload.get("issuer", "NFRA")),
                    product_line=str(payload["product_line"]),
                    jurisdiction=str(payload.get("jurisdiction", "CN-MAINLAND")),
                    effective_from=str(payload["effective_from"]),
                    raw_text=str(payload["raw_text"]),
                    repealed_at=payload.get("repealed_at"),
                    reject_overlaps=bool(payload.get("reject_overlaps", False)),
                )
            )
            return HTTPStatus.CREATED, result
        except EffectiveWindowOverlapError as exc:
            return HTTPStatus.CONFLICT, {
                "error": exc.code,
                "message": exc.message,
                "details": exc.details,
            }
        except (ValueError, PolicyError) as exc:
            return HTTPStatus.BAD_REQUEST, {"error": "INVALID_RULE", "message": str(exc)}

    if verb == "POST" and path == "/api/rules/repeal":
        required = ("source_rule_id", "target_rule_id", "effective_at", "reason")
        missing = [field for field in required if not payload.get(field)]
        if missing:
            return HTTPStatus.BAD_REQUEST, {
                "error": "MISSING_FIELDS",
                "missing": missing,
            }
        try:
            result = service.repeal_rule(
                RepealRuleCommand(
                    source_rule_id=str(payload["source_rule_id"]),
                    target_rule_id=str(payload["target_rule_id"]),
                    relation=str(payload.get("relation", "REPEALS")),
                    effective_at=str(payload["effective_at"]),
                    reason=str(payload["reason"]),
                    target_article_no=payload.get("target_article_no"),
                )
            )
            return HTTPStatus.OK, result
        except RepealCycleError as exc:
            return HTTPStatus.CONFLICT, {
                "error": exc.code,
                "message": exc.message,
                "details": exc.details,
            }
        except (ValueError, PolicyError) as exc:
            return HTTPStatus.BAD_REQUEST, {"error": "INVALID_REPEAL", "message": str(exc)}

    if verb == "POST" and path == "/api/ask":
        required = ("session_id", "question")
        missing = [field for field in required if not payload.get(field)]
        if missing:
            return HTTPStatus.BAD_REQUEST, {
                "error": "MISSING_FIELDS",
                "missing": missing,
            }
        try:
            outcome = service.ask(
                ComplianceAskCommand(
                    session_id=str(payload["session_id"]),
                    question=str(payload["question"]),
                    product_line=payload.get("product_line"),
                    jurisdiction=payload.get("jurisdiction"),
                    inquiry_date=payload.get("inquiry_date"),
                    top_k=int(payload.get("top_k", 5)),
                )
            )
            return HTTPStatus.OK, outcome.to_dict()
        except (ValueError, PolicyError) as exc:
            return HTTPStatus.BAD_REQUEST, {"error": "INVALID_ASK", "message": str(exc)}

    if verb == "GET" and path == "/api/ledger":
        session_id = query.get("session_id", [None])[0]
        limit_raw = query.get("limit", ["50"])[0]
        try:
            limit = max(1, min(500, int(limit_raw)))
        except ValueError:
            limit = 50
        entries = service.query_ledger(session_id=session_id, limit=limit)
        audit = service.audit_lineage()
        return HTTPStatus.OK, {
            "audit": audit.to_dict(),
            "entries": [entry.to_dict() for entry in entries],
        }

    return HTTPStatus.NOT_FOUND, {"error": "NOT_FOUND", "path": path}


class PolicyHTTPServer(ThreadingHTTPServer):
    """Threaded HTTP server carrying a shared ComplianceQALedgerService instance."""

    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        service: ComplianceQALedgerService,
    ) -> None:
        self.service = service
        super().__init__(server_address, PolicyHTTPHandler)


class PolicyHTTPHandler(BaseHTTPRequestHandler):
    """JSON-only HTTP handler delegating all requests to route_policy_api."""

    server: PolicyHTTPServer

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, status_code: int, body: dict[str, Any]) -> None:
        encoded = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(int(status_code))
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _read_json_body(self) -> tuple[dict[str, Any] | None, str | None]:
        length_header = self.headers.get("Content-Length")
        if not length_header:
            return {}, None
        try:
            content_length = int(length_header)
        except ValueError:
            return None, "Invalid Content-Length header"
        raw = self.rfile.read(max(0, content_length))
        if not raw.strip():
            return {}, None
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return None, f"Malformed JSON payload: {exc}"
        if not isinstance(parsed, dict):
            return None, "JSON request body must be an object"
        return parsed, None

    def do_GET(self) -> None:
        status, payload = route_policy_api("GET", self.path, None, self.server.service)
        self._send_json(status, payload)

    def do_POST(self) -> None:
        body, err = self._read_json_body()
        if err is not None:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "BAD_JSON", "message": err})
            return
        status, payload = route_policy_api("POST", self.path, body, self.server.service)
        self._send_json(status, payload)


def create_server(
    host: str,
    port: int,
    db_path: str | Path,
    config_path: str | Path | None = None,
) -> PolicyHTTPServer:
    """Instantiate a PolicyHTTPServer backed by SQLite WAL."""
    service = ComplianceQALedgerService(db_path, config_path=config_path)
    return PolicyHTTPServer((host, int(port)), service)


def main(argv: list[str] | None = None) -> int:
    """Start the ThreadingHTTPServer listening for JSON compliance API calls."""
    parser = argparse.ArgumentParser(description="Run policy_rag_revoker HTTP API server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--db",
        default=os.environ.get("POLICY_DB_PATH", "/app/data/policy_rag_revoker.db"),
    )
    parser.add_argument(
        "--config",
        default=os.environ.get("POLICY_CONFIG_PATH"),
    )
    args = parser.parse_args(argv)
    server = create_server(args.host, args.port, args.db, args.config)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
