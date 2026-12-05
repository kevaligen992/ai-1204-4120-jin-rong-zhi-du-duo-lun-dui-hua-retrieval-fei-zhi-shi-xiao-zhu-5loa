"""Unit tests for M5 clause_hybrid_retriever (TRAP-50 score calibration/RRF & TRAP-54 cache)."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from policy_rag_revoker.clause_hybrid_retriever.contracts import RetrievalRequest
from policy_rag_revoker.clause_hybrid_retriever.service import (
    ClauseHybridRetrieverService,
)
from policy_rag_revoker.core.policy_wal_db import PolicyWalDatabase
from policy_rag_revoker.effective_date_gate.service import EffectiveDateGateService
from policy_rag_revoker.regulation_sectioner.contracts import RegulationDocument
from policy_rag_revoker.regulation_sectioner.service import RegulationSectionerService
from policy_rag_revoker.repeal_chain_propagator.contracts import RepealEdgeRecord
from policy_rag_revoker.repeal_chain_propagator.service import RepealChainService


class TestClauseHybridRetriever(unittest.TestCase):
    """Verify calibrated BM25 + dense RRF retrieval and strict repealed-clause exclusion."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db = PolicyWalDatabase(Path(self._tmpdir.name) / "retriever.db")
        self.sectioner = RegulationSectionerService(self.db)
        self.repeal = RepealChainService(self.db)
        self.gate = EffectiveDateGateService(self.db, self.repeal)
        self.retriever = ClauseHybridRetrieverService(self.gate, self.repeal)

        rules = [
            (
                "MARGIN-2023",
                "MARGIN",
                "brokerage_margin",
                "2023-09-01",
                "第一条 投资者融资买入证券时融资保证金比例不得低于80%。\n"
                "第二条 客户信用证券账户维持担保比例低于130%时应当追加担保物。",
            ),
            (
                "MARGIN-2025",
                "MARGIN",
                "brokerage_margin",
                "2025-02-01",
                "第一条 投资者融资买入证券时融资保证金比例上调为不得低于100%。\n"
                "第二条 客户维持担保比例低于135%时须在一个交易日内追保至145%。",
            ),
            (
                "WEALTH-2024",
                "WEALTH",
                "wealth_management",
                "2024-01-01",
                "第一条 商业银行代销R4及以上风险等级理财产品须全程录音录像双录留痕，并设24小时冷静期。",
            ),
        ]
        for rule_id, fam, pline, eff, text in rules:
            self.sectioner.ingest_regulation(
                RegulationDocument(
                    rule_id=rule_id,
                    rule_family=fam,
                    title=f"制度-{rule_id}",
                    issuer="CSRC",
                    product_line=pline,
                    jurisdiction="CN-MAINLAND",
                    effective_from=eff,
                    raw_text=text,
                )
            )
        self.repeal.bump_epoch_for_rule_change("SEED", [r[0] for r in rules])

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_trap50_calibrated_bm25_and_dense_scores_are_bounded_and_rrf_fused(self) -> None:
        """TRAP-50: Raw BM25 and dense cosine scores must be calibrated to [0, 1] before RRF."""
        bundle = self.retriever.retrieve(
            RetrievalRequest(
                query_text="融资保证金比例和维持担保比例最低要求",
                inquiry_ts="2024-06-01",
                product_line="brokerage_margin",
                top_k=5,
            )
        )
        self.assertGreaterEqual(len(bundle.hits), 2)
        self.assertIsNotNone(bundle.calibration_stats)
        for hit in bundle.hits:
            self.assertGreaterEqual(hit.calibrated_bm25, 0.0)
            self.assertLessEqual(hit.calibrated_bm25, 1.0)
            self.assertGreaterEqual(hit.calibrated_dense, 0.0)
            self.assertLessEqual(hit.calibrated_dense, 1.0)
            self.assertGreater(hit.rrf_score, 0.0)
            self.assertGreater(hit.fused_score, 0.0)

    def test_dense_semantic_concept_matching_recalls_synonym_query(self) -> None:
        """Dense concept projection recalls '两融追保' against '融资融券追加担保物'."""
        bundle = self.retriever.retrieve(
            RetrievalRequest(
                query_text="两融账户平仓线和追保要求",
                inquiry_ts="2024-06-01",
                product_line="brokerage_margin",
                top_k=3,
            )
        )
        self.assertTrue(bundle.hits)
        self.assertGreater(bundle.hits[0].raw_dense_cosine, 0.15)
        self.assertEqual(bundle.hits[0].rule_id, "MARGIN-2023")

    def test_trap54_repeal_immediately_invalidates_retriever_cache_and_drops_old_clauses(self) -> None:
        """TRAP-54: Retriever cache must invalidate on policy_hash change after repeal."""
        req = RetrievalRequest(
            query_text="融资保证金比例不得低于多少",
            inquiry_ts="2025-03-01",
            product_line="brokerage_margin",
            top_k=5,
        )
        before_first = self.retriever.retrieve(req)
        self.assertFalse(before_first.cache_hit)
        self.assertIn("MARGIN-2023", {h.rule_id for h in before_first.hits})

        before_cached = self.retriever.retrieve(req)
        self.assertTrue(before_cached.cache_hit)

        self.repeal.record_repeal(
            RepealEdgeRecord(
                source_rule_id="MARGIN-2025",
                target_rule_id="MARGIN-2023",
                relation="REPEALS",
                effective_at="2025-02-01",
                reason="废止2023版融资融券规定",
            )
        )
        after_repeal = self.retriever.retrieve(req)
        self.assertFalse(after_repeal.cache_hit)
        self.assertNotEqual(before_first.policy_hash, after_repeal.policy_hash)
        returned_rules = {h.rule_id for h in after_repeal.hits}
        self.assertNotIn("MARGIN-2023", returned_rules)
        self.assertIn("MARGIN-2025", returned_rules)

    def test_excludes_future_not_yet_effective_regulations(self) -> None:
        bundle = self.retriever.retrieve(
            RetrievalRequest(
                query_text="融资保证金比例",
                inquiry_ts="2024-06-01",
                product_line="brokerage_margin",
                top_k=5,
            )
        )
        returned_rules = {h.rule_id for h in bundle.hits}
        self.assertNotIn("MARGIN-2025", returned_rules)
        self.assertEqual(returned_rules, {"MARGIN-2023"})

    def test_scopes_retrieval_to_product_line(self) -> None:
        bundle = self.retriever.retrieve(
            RetrievalRequest(
                query_text="双录留痕 冷静期",
                inquiry_ts="2025-03-01",
                product_line="wealth_management",
                top_k=5,
            )
        )
        self.assertEqual(len(bundle.hits), 1)
        self.assertEqual(bundle.hits[0].rule_id, "WEALTH-2024")

    def test_returns_empty_hits_when_query_has_no_signal(self) -> None:
        bundle = self.retriever.retrieve(
            RetrievalRequest(
                query_text="火星火山口气象预报温度",
                inquiry_ts="2025-03-01",
                product_line="wealth_management",
                top_k=5,
            )
        )
        self.assertEqual(bundle.hits, [])


if __name__ == "__main__":
    unittest.main()
