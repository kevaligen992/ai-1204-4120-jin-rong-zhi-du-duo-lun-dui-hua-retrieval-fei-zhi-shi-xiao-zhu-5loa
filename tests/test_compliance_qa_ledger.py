"""Unit tests for M7 compliance_qa_ledger (multi-module repeal propagation & audit)."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from policy_rag_revoker.compliance_qa_ledger.contracts import (
    ComplianceAskCommand,
    PublishRuleCommand,
    RepealRuleCommand,
)
from policy_rag_revoker.compliance_qa_ledger.service import ComplianceQALedgerService


class TestComplianceQALedger(unittest.TestCase):
    """Verify SQLite WAL ledger orchestration and repeal propagation across M3..M7."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "ledger.db"
        self.service = ComplianceQALedgerService(self.db_path)

        self.service.publish_rule(
            PublishRuleCommand(
                rule_id="CSRC-MARGIN-2023",
                rule_family="BROKERAGE_MARGIN_RATIO",
                title="两融暂行规定2023",
                issuer="CSRC",
                product_line="brokerage_margin",
                jurisdiction="CN-MAINLAND",
                effective_from="2023-09-01",
                raw_text=(
                    "第一条 投资者融资买入证券时融资保证金比例不得低于80%。\n"
                    "第二条 客户信用证券账户维持担保比例低于130%时证券公司应当通知追保。"
                ),
            )
        )

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_database_runs_in_sqlite_wal_mode(self) -> None:
        self.assertEqual(self.service.db.journal_mode(), "wal")

    def test_repeal_propagates_across_gate_retriever_verifier_and_marks_stale_receipt(self) -> None:
        """Repealing a rule invalidates M4/M5 caches, blocks old citations in M6, and flags M7 ledger."""
        before = self.service.ask(
            ComplianceAskCommand(
                session_id="prop-sess-1",
                question="2025年3月融资买入证券的融资保证金比例不得低于多少？",
                inquiry_date="2025-03-01",
            )
        )
        self.assertFalse(before.abstained)
        self.assertEqual(before.citations[0]["rule_id"], "CSRC-MARGIN-2023")

        self.service.publish_rule(
            PublishRuleCommand(
                rule_id="CSRC-MARGIN-2025",
                rule_family="BROKERAGE_MARGIN_RATIO",
                title="两融管理办法2025",
                issuer="CSRC",
                product_line="brokerage_margin",
                jurisdiction="CN-MAINLAND",
                effective_from="2025-02-01",
                raw_text="第一条 投资者融资买入证券时融资保证金比例调整为不得低于100%。",
            )
        )
        repeal_result = self.service.repeal_rule(
            RepealRuleCommand(
                source_rule_id="CSRC-MARGIN-2025",
                target_rule_id="CSRC-MARGIN-2023",
                relation="REPEALS",
                effective_at="2025-02-01",
                reason="2025新版废止2023旧版",
            )
        )
        self.assertIn(before.receipt_id, repeal_result["impacted_receipt_ids"])
        self.assertFalse(repeal_result["gate_cache_hit_after_repeal"])

        after = self.service.ask(
            ComplianceAskCommand(
                session_id="prop-sess-1",
                question="按2025年3月1日再查一次融资保证金比例最低是多少？",
                inquiry_date="2025-03-01",
            )
        )
        self.assertFalse(after.abstained)
        self.assertTrue(after.zero_repealed_verified)
        self.assertFalse(after.retrieval_cache_hit)
        cited_rules = {c["rule_id"] for c in after.citations}
        self.assertEqual(cited_rules, {"CSRC-MARGIN-2025"})
        self.assertNotIn("CSRC-MARGIN-2023", cited_rules)

        audit = self.service.audit_lineage()
        self.assertEqual(audit.stale_after_repeal_count, 1)
        self.assertEqual(audit.invalidation_events_count, 1)
        self.assertTrue(audit.all_receipt_hashes_valid)
        self.assertTrue(audit.zero_repealed_invariant_holds)

    def test_multiturn_followup_persists_resolved_query_and_citations_in_ledger(self) -> None:
        t1 = self.service.ask(
            ComplianceAskCommand(
                session_id="ledger-mt-1",
                question="2024年5月1日融资融券维持担保比例要求是什么？",
                inquiry_date="2024-05-01",
            )
        )
        t2 = self.service.ask(
            ComplianceAskCommand(
                session_id="ledger-mt-1",
                question="那它的保证金比例呢？",
            )
        )
        self.assertEqual(t1.turn_index, 1)
        self.assertEqual(t2.turn_index, 2)
        self.assertEqual(t2.product_line, "brokerage_margin")
        self.assertEqual(t2.inquiry_date, "2024-05-01T00:00:00Z")
        entries = self.service.query_ledger(session_id="ledger-mt-1")
        self.assertEqual(len(entries), 2)

    def test_abstention_receipt_recorded_with_zero_citations_and_valid_hash(self) -> None:
        outcome = self.service.ask(
            ComplianceAskCommand(
                session_id="ledger-ood-1",
                question="明天西湖天气如何？",
                inquiry_date="2025-03-01",
            )
        )
        self.assertTrue(outcome.abstained)
        self.assertEqual(outcome.citations, [])
        audit = self.service.audit_lineage()
        self.assertEqual(audit.abstained_receipts, 1)
        self.assertTrue(audit.all_receipt_hashes_valid)

    def test_partial_repeal_keeps_unamended_articles_queryable(self) -> None:
        self.service.publish_rule(
            PublishRuleCommand(
                rule_id="CSRC-MARGIN-SUPP",
                rule_family="BROKERAGE_MARGIN_RATIO",
                title="仅修订第一条补充通知",
                issuer="CSRC",
                product_line="brokerage_margin",
                jurisdiction="CN-MAINLAND",
                effective_from="2025-02-01",
                raw_text="第一条 融资买入保证金比例调整为95%。",
            )
        )
        self.service.repeal_rule(
            RepealRuleCommand(
                source_rule_id="CSRC-MARGIN-SUPP",
                target_rule_id="CSRC-MARGIN-2023",
                relation="PARTIAL_AMENDS",
                target_article_no="ART-1",
                effective_at="2025-02-01",
                reason="仅修订第一条",
            )
        )
        outcome = self.service.ask(
            ComplianceAskCommand(
                session_id="partial-sess",
                question="2025年3月维持担保比例低于130%时证券公司如何通知追保？",
                inquiry_date="2025-03-01",
            )
        )
        self.assertFalse(outcome.abstained)
        cited_articles = {(c["rule_id"], c["article_no"]) for c in outcome.citations}
        self.assertIn(("CSRC-MARGIN-2023", "ART-2"), cited_articles)
        self.assertNotIn(("CSRC-MARGIN-2023", "ART-1"), cited_articles)


if __name__ == "__main__":
    unittest.main()
