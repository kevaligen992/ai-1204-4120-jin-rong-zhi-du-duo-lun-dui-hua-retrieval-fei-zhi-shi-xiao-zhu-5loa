"""Unit tests for M4 effective_date_gate (TRAP-23 half-open bounds & TRAP-25 overlaps)."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from policy_rag_revoker.core.policy_wal_db import (
    EffectiveWindowOverlapError,
    PolicyWalDatabase,
)
from policy_rag_revoker.effective_date_gate.service import EffectiveDateGateService
from policy_rag_revoker.regulation_sectioner.contracts import RegulationDocument
from policy_rag_revoker.regulation_sectioner.service import RegulationSectionerService
from policy_rag_revoker.repeal_chain_propagator.contracts import RepealEdgeRecord
from policy_rag_revoker.repeal_chain_propagator.service import RepealChainService


class TestEffectiveDateGate(unittest.TestCase):
    """Verify half-open [effective_from, repealed_at) evaluation and overlap detection."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db = PolicyWalDatabase(Path(self._tmpdir.name) / "effective_gate.db")
        self.sectioner = RegulationSectionerService(self.db)
        self.repeal = RepealChainService(self.db)
        self.gate = EffectiveDateGateService(self.db, self.repeal)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def _add_rule(
        self,
        rule_id: str,
        family: str,
        eff: str,
        rep: str | None,
        text: str = "第一条 商业银行消费贷严禁违规流入资本市场。",
    ) -> None:
        self.sectioner.ingest_regulation(
            RegulationDocument(
                rule_id=rule_id,
                rule_family=family,
                title=f"规则-{rule_id}",
                issuer="NFRA",
                product_line="retail_lending",
                jurisdiction="CN-MAINLAND",
                effective_from=eff,
                repealed_at=rep,
                raw_text=text,
            )
        )
        self.repeal.bump_epoch_for_rule_change("PUBLISH", [rule_id])

    def test_trap23_half_open_boundary_includes_start_and_excludes_exact_repeal_ts(self) -> None:
        """TRAP-23: [effective_from, repealed_at) includes start and strictly excludes repealed_at."""
        self._add_rule("BND-2024", "LENDING_CAP", "2024-01-01", "2025-01-01")
        clause_id = self.sectioner.get_clauses_for_rule("BND-2024")[0].clause_id

        before = self.gate.evaluate_clause_by_id(clause_id, "2023-12-31T23:59:59Z")
        at_start = self.gate.evaluate_clause_by_id(clause_id, "2024-01-01T00:00:00Z")
        just_before_end = self.gate.evaluate_clause_by_id(clause_id, "2024-12-31T23:59:59Z")
        at_repeal = self.gate.evaluate_clause_by_id(clause_id, "2025-01-01T00:00:00Z")

        self.assertFalse(before.is_active)
        self.assertEqual(before.reason, "NOT_YET_EFFECTIVE")
        self.assertTrue(at_start.is_active)
        self.assertTrue(just_before_end.is_active)
        self.assertFalse(at_repeal.is_active)
        self.assertEqual(at_repeal.reason, "EXPIRED_AT_BOUNDARY")

    def test_trap25_detects_overlapping_amendment_windows_in_same_family_article(self) -> None:
        """TRAP-25: Overlapping amendment windows for the same article must be detected & blocked."""
        self._add_rule("OVLP-V1", "LENDING_CAP", "2024-01-01", "2025-06-01")
        self._add_rule("OVLP-V2", "LENDING_CAP", "2024-07-01", "2025-12-01")
        conflicts = self.gate.audit_window_overlaps(strict=False)
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0].left_rule_id, "OVLP-V1")
        self.assertEqual(conflicts[0].right_rule_id, "OVLP-V2")
        self.assertEqual(conflicts[0].overlap_start, "2024-07-01T00:00:00Z")
        self.assertEqual(conflicts[0].overlap_end, "2025-06-01T00:00:00Z")

        with self.assertRaises(EffectiveWindowOverlapError):
            self.gate.audit_window_overlaps(strict=True)

    def test_trap25_touching_half_open_windows_do_not_overlap(self) -> None:
        """TRAP-25 + TRAP-23: [2024-01-01, 2025-01-01) and [2025-01-01, None) touch cleanly."""
        self._add_rule("CONT-V1", "LENDING_CAP", "2024-01-01", "2025-01-01")
        self._add_rule("CONT-V2", "LENDING_CAP", "2025-01-01", None)
        conflicts = self.gate.audit_window_overlaps(strict=True)
        self.assertEqual(conflicts, [])

    def test_gate_cache_hits_on_same_epoch_and_invalidates_after_repeal(self) -> None:
        self._add_rule("CACHE-V1", "LENDING_CAP", "2024-01-01", None)
        self._add_rule("CACHE-V2", "LENDING_CAP", "2025-02-01", None)

        snap1 = self.gate.get_active_clauses("2025-03-01", product_line="retail_lending")
        self.assertFalse(snap1.cache_hit)
        self.assertEqual(len(snap1.active_clauses), 2)

        snap2 = self.gate.get_active_clauses("2025-03-01", product_line="retail_lending")
        self.assertTrue(snap2.cache_hit)

        self.repeal.record_repeal(
            RepealEdgeRecord(
                source_rule_id="CACHE-V2",
                target_rule_id="CACHE-V1",
                relation="REPEALS",
                effective_at="2025-02-01",
                reason="新版本废止旧版本",
            )
        )
        snap3 = self.gate.get_active_clauses("2025-03-01", product_line="retail_lending")
        self.assertFalse(snap3.cache_hit)
        self.assertEqual([c.rule_id for c in snap3.active_clauses], ["CACHE-V2"])
        self.assertEqual(snap3.excluded_count, 1)

    def test_inverted_effective_window_is_marked_inactive(self) -> None:
        self._add_rule("INV-1", "LENDING_CAP", "2025-05-01", "2025-01-01")
        clause_id = self.sectioner.get_clauses_for_rule("INV-1")[0].clause_id
        verdict = self.gate.evaluate_clause_by_id(clause_id, "2025-03-01")
        self.assertFalse(verdict.is_active)
        self.assertEqual(verdict.reason, "EMPTY_OR_INVERTED_WINDOW")

    def test_historical_inquiry_before_repeal_still_sees_prior_rule(self) -> None:
        self._add_rule("HIST-V1", "LENDING_CAP", "2023-01-01", "2025-01-01")
        self._add_rule("HIST-V2", "LENDING_CAP", "2025-01-01", None)
        snap_2024 = self.gate.get_active_clauses("2024-06-01", product_line="retail_lending")
        snap_2025 = self.gate.get_active_clauses("2025-01-01", product_line="retail_lending")
        self.assertEqual([c.rule_id for c in snap_2024.active_clauses], ["HIST-V1"])
        self.assertEqual([c.rule_id for c in snap_2025.active_clauses], ["HIST-V2"])


if __name__ == "__main__":
    unittest.main()
