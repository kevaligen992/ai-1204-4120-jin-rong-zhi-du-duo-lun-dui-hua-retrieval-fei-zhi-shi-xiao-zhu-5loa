"""Sentence-level grounding verifier and calibrated OOD refusal gate (TRAP-44)."""

from __future__ import annotations

import math
import re
from typing import Mapping, Sequence
import unicodedata

from policy_rag_revoker.clause_hybrid_retriever.contracts import ScoredClauseHit
from policy_rag_revoker.effective_date_gate.contracts import ClauseValidityWindow

from .contracts import (
    AnswerSentence,
    CitationAuditReport,
    CitationBinding,
    SentenceVerification,
)

SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？；;!\?])\s*|\n+")
CITATION_PREFIX_RE = re.compile(r"^依据《[^》]+》[A-Za-z0-9._-]+[，,、:\s]*")
CJK_BIGRAM_RE = re.compile(r"[\u4e00-\u9fff]+")
ASCII_WORD_RE = re.compile(r"[a-z0-9]+(?:[.%_-][a-z0-9]+)*", re.IGNORECASE)
NUMBER_PATTERN_RE = re.compile(r"\d+(?:\.\d+)?%?")


def extract_grounding_units(text: str) -> set[str]:
    """Extract normalized lexical bigrams and numeric/ASCII units for entailment check."""
    normalized = unicodedata.normalize("NFKC", text).lower()
    units: set[str] = set(ASCII_WORD_RE.findall(normalized))
    for span in CJK_BIGRAM_RE.findall(normalized):
        if len(span) == 1:
            units.add(span)
        else:
            for idx in range(len(span) - 1):
                units.add(span[idx : idx + 2])
    return units


def split_answer_sentences(answer_text: str) -> list[str]:
    """Split a multi-sentence compliance answer into non-empty atomic sentences."""
    parts = [segment.strip() for segment in SENTENCE_SPLIT_RE.split(answer_text) if segment.strip()]
    return parts


def compute_sentence_support_score(sentence: str, clause_text: str) -> float:
    """Measure sentence-to-clause lexical entailment and numeric consistency in [0, 1]."""
    claim_body = CITATION_PREFIX_RE.sub("", sentence.strip())
    sent_units = extract_grounding_units(claim_body)
    clause_units = extract_grounding_units(clause_text)
    if not sent_units or not clause_units:
        return 0.0
    overlap = len(sent_units & clause_units)
    recall = overlap / max(1, len(sent_units))

    sent_nums = set(NUMBER_PATTERN_RE.findall(unicodedata.normalize("NFKC", claim_body)))
    clause_nums = set(NUMBER_PATTERN_RE.findall(unicodedata.normalize("NFKC", clause_text)))
    if sent_nums:
        num_overlap = len(sent_nums & clause_nums) / len(sent_nums)
        # Penalize fabricated numeric thresholds that do not appear in the cited clause.
        numeric_factor = 0.25 + 0.75 * num_overlap
    else:
        numeric_factor = 1.0
    return max(0.0, min(1.0, recall * numeric_factor))


def calibrate_confidence(
    top_fused_score: float,
    mean_support: float,
    grounding_ratio: float,
    *,
    temperature: float = 0.65,
) -> float:
    """Compute temperature-scaled calibrated confidence score in [0, 1] (TRAP-44)."""
    temp = max(0.1, float(temperature))
    raw_margin = (0.45 * top_fused_score + 0.35 * mean_support + 0.20 * grounding_ratio) - 0.38
    logit = raw_margin / temp
    return 1.0 / (1.0 + math.exp(-logit))


def draft_evidence_sentences(
    query_text: str,
    hits: Sequence[ScoredClauseHit],
    *,
    max_sentences: int = 3,
    min_hit_fused: float = 0.18,
) -> list[AnswerSentence]:
    """Synthesize evidence-backed compliance sentences directly citing retrieved clauses."""
    query_units = extract_grounding_units(query_text)
    drafted: list[AnswerSentence] = []
    for hit in hits:
        if hit.fused_score < min_hit_fused:
            continue
        clause_units = extract_grounding_units(hit.normalized_text)
        query_overlap = len(query_units & clause_units) / max(1, len(query_units))
        if query_overlap < 0.08 and hit.raw_dense_cosine < 0.28:
            continue
        excerpt = hit.exact_text.replace("\n", " ").strip()
        if len(excerpt) > 120:
            excerpt = excerpt[:120].rstrip()
        excerpt = excerpt.rstrip("。.;；")
        sentence_text = f"依据《{hit.rule_id}》{hit.article_no}，{excerpt}。"
        drafted.append(
            AnswerSentence(
                sentence_index=len(drafted) + 1,
                text=sentence_text,
                cited_clause_ids=(hit.clause_id,),
            )
        )
        if len(drafted) >= max_sentences:
            break
    return drafted


def verify_sentences_against_active_clauses(
    sentences: Sequence[AnswerSentence],
    active_clauses_by_id: Mapping[str, ClauseValidityWindow],
    *,
    inquiry_ts: str,
    policy_hash: str,
    top_fused_score: float,
    temperature: float = 0.65,
    min_sentence_support: float = 0.24,
    min_calibrated_confidence: float = 0.42,
    min_retrieval_fused_score: float = 0.18,
) -> CitationAuditReport:
    """Verify every sentence against active clauses and apply calibrated OOD refusal (TRAP-44)."""
    if not sentences or top_fused_score < min_retrieval_fused_score:
        conf = calibrate_confidence(top_fused_score, 0.0, 0.0, temperature=temperature)
        reason = (
            "NO_ACTIVE_EVIDENCE_OR_OOD_QUERY"
            if top_fused_score < min_retrieval_fused_score
            else "NO_GROUNDED_SENTENCES_DRAFTED"
        )
        return CitationAuditReport(
            inquiry_ts=inquiry_ts,
            policy_hash=policy_hash,
            abstained=True,
            refusal_reason=reason,
            answer_text="当前生效合规制度库中未检索到与该问题充分匹配的现行有效条文，已触发拒答保护。",
            calibrated_confidence=conf,
            grounding_ratio=0.0,
            zero_repealed_verified=True,
            repealed_citation_attempts=[],
            sentence_verifications=[],
        )

    verifications: list[SentenceVerification] = []
    repealed_attempts: list[str] = []
    grounded_count = 0
    support_scores: list[float] = []

    for sent in sentences:
        bindings: list[CitationBinding] = []
        sent_repealed: list[str] = []
        candidate_ids = list(sent.cited_clause_ids)

        if not candidate_ids:
            # Attempt best-match binding strictly among active clauses.
            best_clause: ClauseValidityWindow | None = None
            best_score = 0.0
            for clause in active_clauses_by_id.values():
                score = compute_sentence_support_score(sent.text, clause.exact_text)
                if score > best_score:
                    best_score = score
                    best_clause = clause
            if best_clause is not None and best_score >= min_sentence_support:
                candidate_ids = [best_clause.clause_id]

        best_sent_support = 0.0
        for clause_id in candidate_ids:
            active_clause = active_clauses_by_id.get(clause_id)
            if active_clause is None:
                sent_repealed.append(clause_id)
                repealed_attempts.append(clause_id)
                continue
            support = compute_sentence_support_score(sent.text, active_clause.exact_text)
            best_sent_support = max(best_sent_support, support)
            if support >= min_sentence_support:
                bindings.append(
                    CitationBinding(
                        clause_id=active_clause.clause_id,
                        rule_id=active_clause.rule_id,
                        article_no=active_clause.article_no,
                        char_start=active_clause.char_start,
                        char_end=active_clause.char_end,
                        quote_excerpt=active_clause.exact_text[:100],
                        support_score=support,
                        is_active_at_inquiry=True,
                    )
                )

        is_grounded = bool(bindings) and not sent_repealed and best_sent_support >= min_sentence_support
        if is_grounded:
            grounded_count += 1
        support_scores.append(best_sent_support)
        verifications.append(
            SentenceVerification(
                sentence_index=sent.sentence_index,
                text=sent.text,
                grounded=is_grounded,
                support_score=best_sent_support,
                repealed_violations=sent_repealed,
                bindings=bindings,
            )
        )

    grounding_ratio = grounded_count / max(1, len(sentences))
    mean_support = sum(support_scores) / max(1, len(support_scores))
    calibrated_conf = calibrate_confidence(
        top_fused_score,
        mean_support,
        grounding_ratio,
        temperature=temperature,
    )

    if repealed_attempts:
        return CitationAuditReport(
            inquiry_ts=inquiry_ts,
            policy_hash=policy_hash,
            abstained=True,
            refusal_reason="REPEALED_OR_INACTIVE_CITATION_BLOCKED",
            answer_text="检测到候选引文包含已废止或未生效条款，系统已拦截输出以保障零废止引用。",
            calibrated_confidence=0.0,
            grounding_ratio=grounding_ratio,
            zero_repealed_verified=True,
            repealed_citation_attempts=sorted(set(repealed_attempts)),
            sentence_verifications=verifications,
        )

    if grounding_ratio < 1.0 or calibrated_conf < min_calibrated_confidence:
        reason = (
            "LOW_CALIBRATED_CONFIDENCE_OOD_REFUSAL"
            if calibrated_conf < min_calibrated_confidence
            else "PARTIALLY_UNGROUNDED_SENTENCE_REFUSAL"
        )
        return CitationAuditReport(
            inquiry_ts=inquiry_ts,
            policy_hash=policy_hash,
            abstained=True,
            refusal_reason=reason,
            answer_text="逐句核验显示部分表述缺少现行有效条文充分支撑或校准置信度低于阈值，已触发拒答。",
            calibrated_confidence=calibrated_conf,
            grounding_ratio=grounding_ratio,
            zero_repealed_verified=True,
            repealed_citation_attempts=[],
            sentence_verifications=verifications,
        )

    final_answer = " ".join(v.text for v in verifications)
    return CitationAuditReport(
        inquiry_ts=inquiry_ts,
        policy_hash=policy_hash,
        abstained=False,
        refusal_reason="",
        answer_text=final_answer,
        calibrated_confidence=calibrated_conf,
        grounding_ratio=grounding_ratio,
        zero_repealed_verified=True,
        repealed_citation_attempts=[],
        sentence_verifications=verifications,
    )
