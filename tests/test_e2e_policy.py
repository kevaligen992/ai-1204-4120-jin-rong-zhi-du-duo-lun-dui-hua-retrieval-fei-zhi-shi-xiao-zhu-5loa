"""End-to-end tests covering CLI subcommands and HTTP JSON API server."""

from __future__ import annotations

import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock
import urllib.error
import urllib.request

from policy_rag_revoker.api import create_server, route_policy_api
from policy_rag_revoker.cli import main as cli_main
from policy_rag_revoker.compliance_qa_ledger.service import ComplianceQALedgerService


class TestEndToEndPolicyService(unittest.TestCase):
    """Verify full CLI workflows, HTTP router, and live ThreadingHTTPServer roundtrips."""

    def test_cli_demo_exits_zero_and_produces_zero_repealed_post_turn(self) -> None:
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            code = cli_main(["demo"])
        self.assertEqual(code, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["mode"], "demo")
        post_turn = payload["post_repeal_turn"]
        self.assertFalse(post_turn["abstained"])
        self.assertTrue(post_turn["zero_repealed_verified"])
        cited_rules = {c["rule_id"] for c in post_turn["citations"]}
        self.assertIn("CSRC-MARGIN-2025", cited_rules)
        self.assertNotIn("CSRC-MARGIN-2023", cited_rules)
        self.assertTrue(payload["lineage_audit"]["all_receipt_hashes_valid"])

    def test_cli_degraded_exercises_all_five_guards(self) -> None:
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            code = cli_main(["degraded"])
        self.assertEqual(code, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["mode"], "degraded")
        self.assertTrue(payload["unicode_offset_check"]["all_offsets_valid"])
        self.assertTrue(payload["cyclic_repeal_guard"]["rejected"])
        self.assertFalse(payload["exact_boundary_guard"]["is_active"])
        self.assertEqual(payload["exact_boundary_guard"]["reason"], "EXPIRED_AT_BOUNDARY")
        self.assertTrue(payload["overlap_window_guard"]["rejected"])
        self.assertTrue(payload["ood_refusal_guard"]["abstained"])

    def test_cli_publish_repeal_ask_and_ledger_subcommands(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "cli_flow.db")
            for args in (
                [
                    "--db", db_path, "publish-rule",
                    "--rule-id", "CLI-R1",
                    "--rule-family", "CLI-FAM",
                    "--title", "旧规则",
                    "--product-line", "brokerage_margin",
                    "--effective-from", "2024-01-01",
                    "--text", "第一条 融资保证金比例最低80%。",
                ],
                [
                    "--db", db_path, "publish-rule",
                    "--rule-id", "CLI-R2",
                    "--rule-family", "CLI-FAM",
                    "--title", "新规则",
                    "--product-line", "brokerage_margin",
                    "--effective-from", "2025-01-01",
                    "--text", "第一条 融资保证金比例最低100%。",
                ],
                [
                    "--db", db_path, "repeal",
                    "--source-rule-id", "CLI-R2",
                    "--target-rule-id", "CLI-R1",
                    "--effective-at", "2025-01-01",
                    "--reason", "新规废止旧规",
                ],
            ):
                buf = io.StringIO()
                with mock.patch("sys.stdout", buf):
                    self.assertEqual(cli_main(args), 0)

            ask_buf = io.StringIO()
            with mock.patch("sys.stdout", ask_buf):
                code = cli_main([
                    "--db", db_path, "ask",
                    "--session-id", "cli-s1",
                    "--question", "融资保证金比例最低是多少？",
                    "--inquiry-date", "2025-02-01",
                ])
            self.assertEqual(code, 0)
            ask_data = json.loads(ask_buf.getvalue())
            self.assertEqual({c["rule_id"] for c in ask_data["citations"]}, {"CLI-R2"})

            led_buf = io.StringIO()
            with mock.patch("sys.stdout", led_buf):
                self.assertEqual(cli_main(["--db", db_path, "ledger", "--session-id", "cli-s1"]), 0)
            led_data = json.loads(led_buf.getvalue())
            self.assertEqual(len(led_data["entries"]), 1)

    def test_pure_route_policy_api_handles_publish_repeal_conflict_and_ask(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            service = ComplianceQALedgerService(Path(tmpdir) / "router.db")
            status, health = route_policy_api("GET", "/healthz", None, service)
            self.assertEqual(status, 200)
            self.assertEqual(health["status"], "ok")

            status, routes = route_policy_api("GET", "/routes", None, service)
            self.assertEqual(status, 200)
            self.assertEqual(len(routes["routes"]), 6)

            s_pub, _ = route_policy_api(
                "POST",
                "/api/rules/publish",
                {
                    "rule_id": "API-R1",
                    "rule_family": "API-FAM",
                    "title": "银行理财规则",
                    "product_line": "wealth_management",
                    "effective_from": "2024-01-01",
                    "raw_text": "第一条 商业银行代销理财产品须完成客户风险承受能力评估和双录留痕。",
                },
                service,
            )
            self.assertEqual(s_pub, 201)

            s_cyc, err_body = route_policy_api(
                "POST",
                "/api/rules/repeal",
                {
                    "source_rule_id": "API-R1",
                    "target_rule_id": "API-R1",
                    "effective_at": "2025-01-01",
                    "reason": "非法自废止",
                },
                service,
            )
            self.assertEqual(s_cyc, 409)
            self.assertEqual(err_body["error"], "REPEAL_CYCLE_DETECTED")

            s_ask, ask_body = route_policy_api(
                "POST",
                "/api/ask",
                {
                    "session_id": "api-sess-1",
                    "question": "商业银行代销理财产品是否需要双录留痕？",
                    "inquiry_date": "2025-01-10",
                },
                service,
            )
            self.assertEqual(s_ask, 200)
            self.assertFalse(ask_body["abstained"])

    def test_live_threading_http_server_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            server = create_server("127.0.0.1", 0, Path(tmpdir) / "live.db")
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                base = f"http://127.0.0.1:{port}"
                with urllib.request.urlopen(f"{base}/healthz", timeout=3) as resp:
                    self.assertEqual(resp.status, 200)
                    data = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(data["journal_mode"], "wal")

                req = urllib.request.Request(
                    f"{base}/api/rules/publish",
                    data=json.dumps(
                        {
                            "rule_id": "HTTP-R1",
                            "rule_family": "HTTP-FAM",
                            "title": "私募准备金规则",
                            "product_line": "private_fund",
                            "effective_from": "2024-01-01",
                            "raw_text": "第一条 私募基金管理人应当按管理费收入的10%计提风险准备金。",
                        }
                    ).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=3) as resp:
                    self.assertEqual(resp.status, 201)

                with urllib.request.urlopen(f"{base}/api/ledger", timeout=3) as resp:
                    self.assertEqual(resp.status, 200)
                    ledger_data = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(ledger_data["audit"]["zero_repealed_invariant_holds"])
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=3)


if __name__ == "__main__":
    unittest.main()
