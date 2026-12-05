"""Unit tests for M2 multiturn_state_tracker (session slot carryover and overrides)."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from policy_rag_revoker.core.policy_wal_db import PolicyWalDatabase
from policy_rag_revoker.multiturn_state_tracker.contracts import ComplianceTurnInput
from policy_rag_revoker.multiturn_state_tracker.service import MultiturnStateService


class TestMultiturnStateTracker(unittest.TestCase):
    """Verify multi-turn regulatory context tracking across follow-up questions."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db = PolicyWalDatabase(Path(self._tmpdir.name) / "multiturn.db")
        self.service = MultiturnStateService(self.db, max_history_turns=3)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_extracts_initial_slots_from_first_turn(self) -> None:
        turn1 = self.service.advance_turn(
            ComplianceTurnInput(
                session_id="sess-01",
                question="2024年6月15日上海地区证券公司融资融券的维持担保比例最低是多少？",
            )
        )
        self.assertEqual(turn1.turn_index, 1)
        self.assertEqual(turn1.product_line, "brokerage_margin")
        self.assertEqual(turn1.jurisdiction, "CN-SH")
        self.assertEqual(turn1.inquiry_date, "2024-06-15T00:00:00Z")
        self.assertFalse(turn1.is_followup)
        self.assertIn("融资融券", turn1.topic_anchors)

    def test_carries_over_slots_and_topics_on_elliptical_followup(self) -> None:
        self.service.advance_turn(
            ComplianceTurnInput(
                session_id="sess-02",
                question="2024年6月1日证券公司融资融券保证金比例与维持担保比例要求是什么？",
            )
        )
        turn2 = self.service.advance_turn(
            ComplianceTurnInput(
                session_id="sess-02",
                question="那如果是专业投资者呢？",
            )
        )
        self.assertTrue(turn2.is_followup)
        self.assertEqual(turn2.product_line, "brokerage_margin")
        self.assertEqual(turn2.inquiry_date, "2024-06-01T00:00:00Z")
        self.assertIn("product_line", turn2.carried_slots)
        self.assertIn("inquiry_date", turn2.carried_slots)
        self.assertIn("融资融券", turn2.resolved_query)

    def test_overrides_inquiry_date_and_product_line_cleanly(self) -> None:
        self.service.advance_turn(
            ComplianceTurnInput(
                session_id="sess-03",
                question="2024年6月1日融资融券维持担保比例要求是多少？",
            )
        )
        turn2 = self.service.advance_turn(
            ComplianceTurnInput(
                session_id="sess-03",
                question="改按2025年3月1日查询商业银行理财产品双录留痕和冷静期要求。",
            )
        )
        self.assertEqual(turn2.product_line, "wealth_management")
        self.assertEqual(turn2.inquiry_date, "2025-03-01T00:00:00Z")
        self.assertIn("product_line", turn2.overridden_slots)
        self.assertIn("inquiry_date", turn2.overridden_slots)
        self.assertNotIn("融资融券", turn2.topic_anchors)

    def test_explicit_parameters_take_precedence_over_text_inference(self) -> None:
        turn = self.service.advance_turn(
            ComplianceTurnInput(
                session_id="sess-04",
                question="香港私募基金风险准备金如何计提？",
                product_line="private_fund",
                jurisdiction="CROSS-BORDER",
                inquiry_date="2025-04-01",
            )
        )
        self.assertEqual(turn.product_line, "private_fund")
        self.assertEqual(turn.jurisdiction, "CROSS-BORDER")
        self.assertEqual(turn.inquiry_date, "2025-04-01T00:00:00Z")

    def test_prunes_turn_history_to_sliding_window_limit(self) -> None:
        for idx in range(5):
            self.service.advance_turn(
                ComplianceTurnInput(
                    session_id="sess-05",
                    question=f"第{idx + 1}次追问融资融券维持担保比例。",
                    inquiry_date="2025-01-10",
                )
            )
        snapshot = self.service.get_snapshot("sess-05")
        self.assertIsNotNone(snapshot)
        assert snapshot is not None
        self.assertEqual(snapshot.state.turn_count, 5)
        self.assertEqual(len(snapshot.recent_turns), 3)
        self.assertEqual(snapshot.recent_turns[0]["turn_index"], 3)
        self.assertEqual(snapshot.recent_turns[-1]["turn_index"], 5)


if __name__ == "__main__":
    unittest.main()
