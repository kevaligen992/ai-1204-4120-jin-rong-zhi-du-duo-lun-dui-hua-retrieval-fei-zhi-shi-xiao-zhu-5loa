"""Unit tests for M6 sentence_citation_check (TRAP-44 calibrated OOD refusal & zero repealed)."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from policy_rag_revoker.clause_hybrid_retriever.contracts import RetrievalRequest
from policy_rag_revoker.clause_hybrid_retriever.service import (
    ClauseHybridRetrieverService,
)
from policy_rag_revoker.core.policy_wal_db import (
    PolicyWalDatabase,
    RepealedCitationViolation,
)
from policy_rag_revoker.effective_date_gate.service import EffectiveDateGateService
from policy_rag_revoker.regulation_sectioner.contracts import RegulationDocument
from policy_rag_revoker.regulation_sectioner.service import RegulationSectionerService
from policy_rag_revoker.repeal_chain_propagator.contracts import RepealEdgeRecord
from policy_rag_revoker.repeal_chain_propagator.service import RepealChainService
from policy_rag_revoker.sentence_citation_check.contracts import AnswerSentence
from policy_rag_revoker.sentence_citation_check.service import (
    SentenceCitationCheckService,
)


class TestSentenceCitationCheck(unittest.TestCase):
    """Verify sentence-level grounding, zero-repealed invariant, and OOD refusal."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db = PolicyWalDatabase(Path(self._tmpdir.name) / "citation.db")
        self.sectioner = RegulationSectionerService(self.db)
        self.repeal = RepealChainService(self.db)
        self.gate = EffectiveDateGateService(self.db, self.repeal)
        self.retriever = ClauseHybridRetrieverService(self.gate, self.repeal)
        self.checker = SentenceCitationCheckService(self.gate, self.repeal)

        self.sectioner.ingest_regulation(
            RegulationDocument(
                rule_id="CSRC-M-2023",
                rule_family="MARGIN",
                title="两融旧规",
                issuer="CSRC",
                product_line="brokerage_margin",
                jurisdiction="CN-MAINLAND",
                effective_from="2023-09-01",
                raw_text="第一条 投资者融资买入证券时融资保证金比例不得低于80%。",
            )
        )
        self.sectioner.ingest_regulation(
            RegulationDocument(
                rule_id="CSRC-M-2025",
                rule_family="MARGIN",
                title="两融新规",
                issuer="CSRC",
                product_line="brokerage_margin",
                jurisdiction="CN-MAINLAND",
                effective_from="2025-02-01",
                raw_text="第一条 投资者融资买入证券时融资保证金比例调整为不得低于100%。",
            )
        )
        self.repeal.bump_epoch_for_rule_change("SEED", ["CSRC-M-2023", "CSRC-M-2025"])

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_grounding_passes_for_active_evidence_backed_answer(self) -> None:
        bundle = self.retriever.retrieve(
            RetrievalRequest(
                query_text="融资买入证券时融资保证金比例最低是多少",
                inquiry_ts="2024-06-01",
                product_line="brokerage_margin",
            )
        )
        report = self.checker.answer_and_verify(bundle, product_line="brokerage_margin")
        self.assertFalse(report.abstained)
        self.assertTrue(report.zero_repealed_verified)
        self.assertEqual(report.grounding_ratio, 1.0)
        self.assertGreaterEqual(report.calibrated_confidence, 0.42)
        self.assertEqual(len(report.sentence_verifications), 1)
        self.assertEqual(
            report.sentence_verifications[0].bindings[0].rule_id, "CSRC-M-2023"
        )

    def test_trap44_refuses_ood_ungrounded_question_with_calibrated_confidence(self) -> None:
        """TRAP-44: OOD queries must trigger calibrated refusal instead of hallucinated answers."""
        bundle = self.retriever.retrieve(
            RetrievalRequest(
                query_text="明天上海外滩天气和火星光伏发电成本是多少",
                inquiry_ts="2025-03-01",
                product_line="brokerage_margin",
            )
        )
        report = self.checker.answer_and_verify(bundle, product_line="brokerage_margin")
        self.assertTrue(report.abstained)
        self.assertEqual(report.refusal_reason, "NO_ACTIVE_EVIDENCE_OR_OOD_QUERY")
        self.assertLess(report.calibrated_confidence, 0.42)
        self.assertTrue(report.zero_repealed_verified)

    def test_blocks_draft_sentence_citing_repealed_clause_strictly(self) -> None:
        self.repeal.record_repeal(
            RepealEdgeRecord(
                source_rule_id="CSRC-M-2025",
                target_rule_id="CSRC-M-2023",
                relation="REPEALS",
                effective_at="2025-02-01",
                reason="废止2023版两融旧规",
            )
        )
        stale_clause_id = self.sectioner.get_clauses_for_rule("CSRC-M-2023")[0].clause_id
        draft = [
            AnswerSentence(
                sentence_index=1,
                text="投资者融资买入证券时融资保证金比例不得低于80%。",
                cited_clause_ids=(stale_clause_id,),
            )
        ]
        report = self.checker.verify_draft_sentences(
            draft,
            inquiry_ts="2025-03-01",
            product_line="brokerage_margin",
        )
        self.assertTrue(report.abstained)
        self.assertEqual(report.refusal_reason, "REPEALED_OR_INACTIVE_CITATION_BLOCKED")
        self.assertIn(stale_clause_id, report.repealed_citation_attempts)
        self.assertTrue(report.zero_repealed_verified)

    def test_raises_repealed_citation_violation_when_strict_flag_enabled(self) -> None:
        self.repeal.record_repeal(
            RepealEdgeRecord(
                source_rule_id="CSRC-M-2025",
                target_rule_id="CSRC-M-2023",
                relation="REPEALS",
                effective_at="2025-02-01",
                reason="废止旧规",
            )
        )
        stale_clause_id = self.sectioner.get_clauses_for_rule("CSRC-M-2023")[0].clause_id
        with self.assertRaises(RepealedCitationViolation):
            self.checker.audit_freeform_answer(
                "融资保证金比例不得低于80%。",
                [stale_clause_id],
                inquiry_ts="2025-03-01",
                raise_on_repealed=True,
            )

    def test_trap44_refuses_draft_with_fabricated_ungrounded_sentence(self) -> None:
        """TRAP-44: Partially ungrounded or fabricated claims must trigger refusal."""
        active_clause_id = self.sectioner.get_clauses_for_rule("CSRC-M-2025")[0].clause_id
        report = self.checker.audit_freeform_answer(
            "投资者融资买入证券时融资保证金比例调整为不得低于100%。"
            "同时监管豁免全部加密货币期货保证金至5%。",
            [active_clause_id],
            inquiry_ts="2025-03-01",
        )
        self.assertTrue(report.abstained)
        self.assertLess(report.grounding_ratio, 1.0)
        self.assertIn("REFUSAL", report.refusal_reason)

    def test_numeric_hallucination_penalizes_sentence_support(self) -> None:
        active_clause_id = self.sectioner.get_clauses_for_rule("CSRC-M-2025")[0].clause_id
        report = self.checker.verify_draft_sentences(
            [
                AnswerSentence(
                    sentence_index=1,
                    text="融资比例仅需10%且无担保要求。",
                    cited_clause_ids=(active_clause_id,),
                )
            ],
            inquiry_ts="2025-03-01",
            top_fused_score=0.45,
        )
        self.assertTrue(report.abstained)
        self.assertLess(report.sentence_verifications[0].support_score, 0.30)


if __name__ == "__main__":
    unittest.main()
