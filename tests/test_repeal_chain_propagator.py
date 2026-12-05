"""Unit tests for M3 repeal_chain_propagator (TRAP-20 cycle detection & TRAP-54 hash invalidation)."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from policy_rag_revoker.core.policy_wal_db import PolicyWalDatabase, RepealCycleError
from policy_rag_revoker.regulation_sectioner.contracts import RegulationDocument
from policy_rag_revoker.regulation_sectioner.service import RegulationSectionerService
from policy_rag_revoker.repeal_chain_propagator.contracts import RepealEdgeRecord
from policy_rag_revoker.repeal_chain_propagator.service import RepealChainService


class TestRepealChainPropagator(unittest.TestCase):
    """Verify acyclic repeal propagation, partial amendments, and policy-hash epochs."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db = PolicyWalDatabase(Path(self._tmpdir.name) / "repeal.db")
        self.sectioner = RegulationSectionerService(self.db)
        self.repeal = RepealChainService(self.db)
        for rule_id, eff, text in (
            ("R-2022", "2022-01-01", "第一条 2022版规则。\n第二条 2022版第二条。"),
            ("R-2023", "2023-01-01", "第一条 2023版规则。\n第二条 2023版第二条。"),
            ("R-2025", "2025-01-01", "第一条 2025版规则。\n第二条 2025版第二条。"),
        ):
            self.sectioner.ingest_regulation(
                RegulationDocument(
                    rule_id=rule_id,
                    rule_family="FAM-MARGIN",
                    title=f"制度-{rule_id}",
                    issuer="CSRC",
                    product_line="brokerage_margin",
                    jurisdiction="CN-MAINLAND",
                    effective_from=eff,
                    raw_text=text,
                )
            )
        self.repeal.bump_epoch_for_rule_change("INIT", ["R-2022", "R-2023", "R-2025"])

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_trap20_rejects_cyclic_repeal_chain_a_to_b_to_a(self) -> None:
        """TRAP-20: Directed repeal cycle A->B->A must raise RepealCycleError without commit."""
        self.repeal.record_repeal(
            RepealEdgeRecord(
                source_rule_id="R-2023",
                target_rule_id="R-2022",
                relation="REPEALS",
                effective_at="2023-01-01",
                reason="2023版废止2022版",
            )
        )
        with self.assertRaises(RepealCycleError) as ctx:
            self.repeal.record_repeal(
                RepealEdgeRecord(
                    source_rule_id="R-2022",
                    target_rule_id="R-2023",
                    relation="REPEALS",
                    effective_at="2024-01-01",
                    reason="反向废止构成环路",
                )
            )
        self.assertIn("R-2022", ctx.exception.message)
        self.assertEqual(len(self.repeal.list_edges()), 1)

    def test_trap20_rejects_self_loop_repeal(self) -> None:
        """TRAP-20: A regulation cannot repeal itself."""
        with self.assertRaises(RepealCycleError):
            self.repeal.record_repeal(
                RepealEdgeRecord(
                    source_rule_id="R-2025",
                    target_rule_id="R-2025",
                    relation="REPEALS",
                    effective_at="2025-02-01",
                    reason="自引用废止",
                )
            )

    def test_transitive_repeal_marks_descendant_clauses_repealed(self) -> None:
        self.repeal.record_repeal(
            RepealEdgeRecord(
                source_rule_id="R-2023",
                target_rule_id="R-2022",
                relation="SUPERSEDES",
                effective_at="2023-01-01",
                reason="2023替代2022",
            )
        )
        impact = self.repeal.record_repeal(
            RepealEdgeRecord(
                source_rule_id="R-2025",
                target_rule_id="R-2023",
                relation="REPEALS",
                effective_at="2025-01-01",
                reason="2025废止2023",
            )
        )
        self.assertIn("R-2023", impact.transitive_target_rules)
        self.assertIn("R-2022", impact.transitive_target_rules)
        clauses_2023 = self.sectioner.get_clauses_for_rule("R-2023")
        self.assertTrue(all(c.repealed_at == "2025-01-01T00:00:00Z" for c in clauses_2023))

    def test_partial_amendment_repeals_only_target_article(self) -> None:
        impact = self.repeal.record_repeal(
            RepealEdgeRecord(
                source_rule_id="R-2025",
                target_rule_id="R-2023",
                relation="PARTIAL_AMENDS",
                target_article_no="ART-2",
                effective_at="2025-02-01",
                reason="仅废止2023版第二条",
            )
        )
        self.assertEqual(len(impact.repealed_clause_ids), 1)
        clauses = self.sectioner.get_clauses_for_rule("R-2023")
        art1 = next(c for c in clauses if c.article_no == "ART-1")
        art2 = next(c for c in clauses if c.article_no == "ART-2")
        self.assertIsNone(art1.repealed_at)
        self.assertEqual(art2.repealed_at, "2025-02-01T00:00:00Z")

    def test_trap54_policy_hash_rotates_and_invalidates_stale_cache_probe(self) -> None:
        """TRAP-54: Policy hash must rotate on repeal and immediately reject stale cache keys."""
        cache_key, old_hash = self.repeal.make_cache_key("retriever", "margin", "2025-03-01")
        before_probe = self.repeal.validate_cache_entry(cache_key, old_hash)
        self.assertTrue(before_probe.is_valid)

        impact = self.repeal.record_repeal(
            RepealEdgeRecord(
                source_rule_id="R-2025",
                target_rule_id="R-2023",
                relation="REPEALS",
                effective_at="2025-01-01",
                reason="废止触发缓存失效",
            )
        )
        self.assertTrue(impact.cache_invalidated)
        self.assertNotEqual(impact.previous_policy_hash, impact.new_policy_hash)

        after_probe = self.repeal.validate_cache_entry(cache_key, old_hash)
        self.assertFalse(after_probe.is_valid)
        self.assertEqual(after_probe.reason, "STALE_POLICY_HASH_INVALIDATED")

    def test_rejects_unsupported_repeal_relation(self) -> None:
        with self.assertRaises(ValueError):
            self.repeal.record_repeal(
                RepealEdgeRecord(
                    source_rule_id="R-2025",
                    target_rule_id="R-2023",
                    relation="INVALID_RELATION",
                    effective_at="2025-01-01",
                    reason="无效关系类型",
                )
            )


if __name__ == "__main__":
    unittest.main()
