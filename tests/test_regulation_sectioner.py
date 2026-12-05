"""Unit tests for M1 regulation_sectioner (Unicode exact spans, TRAP-45)."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from policy_rag_revoker.core.policy_wal_db import PolicyWalDatabase
from policy_rag_revoker.regulation_sectioner.contracts import RegulationDocument
from policy_rag_revoker.regulation_sectioner.service import RegulationSectionerService


class TestRegulationSectioner(unittest.TestCase):
    """Verify statute/clause segmentation and exact Unicode offset preservation."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db = PolicyWalDatabase(Path(self._tmpdir.name) / "sectioner.db")
        self.service = RegulationSectionerService(self.db)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_parses_chinese_articles_and_subclauses(self) -> None:
        raw = (
            "第一条 融资买入证券时保证金比例不得低于80%。\n"
            "第二条 维持担保比例低于130%时须追加担保物。\n"
            "（一）普通投资者追保后不得低于140%。\n"
            "（二）专业投资者签署协议后可设为135%。"
        )
        doc = RegulationDocument(
            rule_id="CSRC-M1-01",
            rule_family="MARGIN",
            title="融资融券暂行规则",
            issuer="CSRC",
            product_line="brokerage_margin",
            jurisdiction="CN-MAINLAND",
            effective_from="2024-01-01",
            raw_text=raw,
        )
        parsed = self.service.parse_only(doc)
        self.assertEqual(len(parsed.clauses), 4)
        self.assertEqual(parsed.clauses[0].article_no, "ART-1")
        self.assertEqual(parsed.clauses[1].article_no, "ART-2")
        self.assertEqual(parsed.clauses[2].clause_index, 2)
        self.assertEqual(parsed.clauses[3].clause_index, 3)

    def test_trap45_preserves_exact_unicode_offsets_with_fullwidth_and_symbols(self) -> None:
        """TRAP-45: NFKC normalization must never corrupt raw Unicode offsets [start, end)."""
        raw = (
            "　　第１２条　跨境理财通单个投资者上限为￥３００万元（含本金）　。\n"
            "（１）机构须披露年化托管费率０．２５％与Ｔ＋１报送要求。\n"
            "（２）跨境专用通道须逐笔核验资金来源并留存电子凭证。"
        )
        doc = RegulationDocument(
            rule_id="NFRA-UNI-45",
            rule_family="CROSS_BORDER_WM",
            title="跨境理财通信息披露",
            issuer="NFRA",
            product_line="wealth_management",
            jurisdiction="CROSS-BORDER",
            effective_from="2025-01-01",
            raw_text=raw,
        )
        parsed = self.service.ingest_regulation(doc)
        self.assertIsNotNone(parsed.diagnostic)
        assert parsed.diagnostic is not None
        self.assertTrue(parsed.diagnostic.all_offsets_valid)
        self.assertGreater(parsed.diagnostic.fullwidth_or_nfkc_shifted_clauses, 0)
        for clause in parsed.clauses:
            self.assertEqual(raw[clause.char_start : clause.char_end], clause.exact_text)
        reverified = self.service.verify_persisted_offsets("NFRA-UNI-45")
        self.assertTrue(reverified.all_offsets_valid)
        self.assertEqual(reverified.verified_exact_slices, len(parsed.clauses))

    def test_parses_english_article_and_section_headings(self) -> None:
        raw = (
            "Article 1 Capital adequacy ratio for broker-dealers shall remain above 10.5%.\n"
            "Section 2.3 Client margin collateral must be segregated daily."
        )
        doc = RegulationDocument(
            rule_id="HK-SFC-01",
            rule_family="HK_CAPITAL",
            title="Broker Capital Rules",
            issuer="SFC",
            product_line="brokerage_margin",
            jurisdiction="HK",
            effective_from="2024-05-01",
            raw_text=raw,
        )
        parsed = self.service.parse_only(doc)
        self.assertEqual(len(parsed.clauses), 2)
        self.assertEqual(parsed.clauses[0].article_no, "ART-1")
        self.assertEqual(parsed.clauses[1].article_no, "ART-2.3")
        for clause in parsed.clauses:
            self.assertEqual(raw[clause.char_start : clause.char_end], clause.exact_text)

    def test_persists_and_replaces_regulation_idempotently(self) -> None:
        doc_v1 = RegulationDocument(
            rule_id="RULE-IDEM-1",
            rule_family="SUITABILITY",
            title="适当性管理办法",
            issuer="CSRC",
            product_line="wealth_management",
            jurisdiction="CN-MAINLAND",
            effective_from="2024-01-01",
            raw_text="第一条 机构应当评估客户风险承受能力。",
        )
        self.service.ingest_regulation(doc_v1)
        doc_v1_updated = RegulationDocument(
            rule_id="RULE-IDEM-1",
            rule_family="SUITABILITY",
            title="适当性管理办法",
            issuer="CSRC",
            product_line="wealth_management",
            jurisdiction="CN-MAINLAND",
            effective_from="2024-01-01",
            raw_text="第一条 机构应当评估客户风险承受能力。\n第二条 向普通投资者销售高风险产品须双录。",
        )
        self.service.ingest_regulation(doc_v1_updated)
        stored = self.service.get_clauses_for_rule("RULE-IDEM-1")
        self.assertEqual(len(stored), 2)
        regs = self.service.list_regulations()
        self.assertEqual(len(regs), 1)
        self.assertEqual(regs[0]["clause_count"], 2)

    def test_handles_article_without_explicit_numbering(self) -> None:
        raw = "   金融机构办理高风险代销业务时应当完整保存风险揭示与客户确认记录。   "
        doc = RegulationDocument(
            rule_id="RULE-PLAIN-1",
            rule_family="GENERAL",
            title="通用合规提示",
            issuer="NFRA",
            product_line="general_compliance",
            jurisdiction="CN-MAINLAND",
            effective_from="2024-02-01",
            raw_text=raw,
        )
        parsed = self.service.parse_only(doc)
        self.assertEqual(len(parsed.clauses), 1)
        clause = parsed.clauses[0]
        self.assertEqual(clause.article_no, "ART-0")
        self.assertEqual(raw[clause.char_start : clause.char_end], clause.exact_text)

    def test_rejects_empty_regulation_text(self) -> None:
        doc = RegulationDocument(
            rule_id="RULE-EMPTY",
            rule_family="EMPTY",
            title="空文本测试",
            issuer="NFRA",
            product_line="general_compliance",
            jurisdiction="CN-MAINLAND",
            effective_from="2024-01-01",
            raw_text="   \n\t  ",
        )
        with self.assertRaises(ValueError):
            self.service.parse_only(doc)


if __name__ == "__main__":
    unittest.main()
