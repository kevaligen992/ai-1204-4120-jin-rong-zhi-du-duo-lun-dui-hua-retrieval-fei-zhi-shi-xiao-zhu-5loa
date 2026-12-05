"""Heterogeneous BM25 + dense cosine score calibration and RRF fusion (TRAP-50)."""

from __future__ import annotations

from collections import Counter
import hashlib
import math
import re
from typing import Sequence
import unicodedata

from policy_rag_revoker.effective_date_gate.contracts import ClauseValidityWindow

from .contracts import FusionCalibrationStats, ScoredClauseHit

CJK_SPAN_RE = re.compile(r"[\u4e00-\u9fff]+")
ALNUM_TOKEN_RE = re.compile(r"[a-z0-9]+(?:[.%_-][a-z0-9]+)*", re.IGNORECASE)

# Domain concept clusters projected into shared dense semantic buckets.
COMPLIANCE_CONCEPT_CLUSTERS: dict[str, tuple[str, ...]] = {
    "CONCEPT_MARGIN_RATIO": ("融资融券", "两融", "保证金", "担保比例", "维持担保", "平仓线", "追保"),
    "CONCEPT_SUITABILITY": ("适当性", "风险承受", "风险等级", "匹配", "普通投资者", "专业投资者", "合格投资者"),
    "CONCEPT_WEALTH_SALES": ("银行理财", "理财产品", "代销", "双录", "录音录像", "冷静期", "风险揭示"),
    "CONCEPT_PRIVATE_FUND": ("私募基金", "私募证券", "杠杆", "风险准备金", "募集", "托管"),
    "CONCEPT_DISCLOSURE": ("信息披露", "定期报告", "重大事项", "关联交易", "净值公告"),
    "CONCEPT_REPEAL_TIME": ("生效", "施行", "废止", "修订", "过渡期", "暂行"),
}


def tokenize_compliance_text(text: str) -> list[str]:
    """Extract mixed CJK bigrams/unigrams and normalized ASCII/numeric tokens."""
    normalized = unicodedata.normalize("NFKC", text).lower()
    tokens: list[str] = []
    for word in ALNUM_TOKEN_RE.findall(normalized):
        tokens.append(word)
    for span in CJK_SPAN_RE.findall(normalized):
        length = len(span)
        if length == 1:
            tokens.append(span)
            continue
        for idx in range(length - 1):
            tokens.append(span[idx : idx + 2])
        if length <= 4:
            tokens.extend(list(span))
    return tokens


def extract_semantic_concepts(text: str) -> list[str]:
    """Map domain synonyms into shared dense semantic concept tokens."""
    normalized = unicodedata.normalize("NFKC", text).lower()
    concepts: list[str] = []
    for concept_id, phrases in COMPLIANCE_CONCEPT_CLUSTERS.items():
        hits = sum(1 for phrase in phrases if phrase in normalized)
        if hits > 0:
            concepts.extend([concept_id] * min(hits, 3))
    return concepts


def project_dense_vector(text: str, dim: int = 96) -> list[float]:
    """Deterministic L2-normalized dense vector via signed feature hashing + domain concepts."""
    vector = [0.0] * dim
    tokens = tokenize_compliance_text(text)
    concepts = extract_semantic_concepts(text)
    weighted_features: list[tuple[str, float]] = [(tok, 1.0) for tok in tokens]
    weighted_features.extend((cid, 2.4) for cid in concepts)
    if not weighted_features:
        return vector

    for feature, weight in weighted_features:
        digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
        slot_a = int.from_bytes(digest[:4], "big") % dim
        slot_b = int.from_bytes(digest[4:8], "big") % dim
        sign_a = 1.0 if (digest[0] & 1) == 0 else -1.0
        sign_b = 1.0 if (digest[4] & 1) == 0 else -1.0
        vector[slot_a] += sign_a * weight
        vector[slot_b] += sign_b * (weight * 0.5)

    norm = math.sqrt(sum(v * v for v in vector))
    if norm <= 1e-12:
        return vector
    return [v / norm for v in vector]


def cosine_similarity(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    """Compute bounded cosine similarity in [-1.0, 1.0] clamped to [0.0, 1.0] for retrieval."""
    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    return max(0.0, min(1.0, dot))


def compute_bm25_scores(
    query_tokens: Sequence[str],
    doc_token_lists: Sequence[list[str]],
    *,
    k1: float = 1.4,
    b: float = 0.75,
) -> list[float]:
    """Compute classic Okapi BM25 scores over active regulatory clauses."""
    doc_count = len(doc_token_lists)
    if doc_count == 0 or not query_tokens:
        return [0.0] * doc_count

    avg_dl = sum(len(doc) for doc in doc_token_lists) / max(1, doc_count)
    df: Counter[str] = Counter()
    term_freqs: list[Counter[str]] = []
    for doc in doc_token_lists:
        tf = Counter(doc)
        term_freqs.append(tf)
        for token in tf:
            df[token] += 1

    unique_query_terms = list(dict.fromkeys(query_tokens))
    scores: list[float] = []
    for doc_tokens, tf in zip(doc_token_lists, term_freqs):
        dl = len(doc_tokens)
        score = 0.0
        for term in unique_query_terms:
            freq = tf.get(term, 0)
            if freq == 0:
                continue
            doc_freq = df.get(term, 0)
            idf = math.log(1.0 + (doc_count - doc_freq + 0.5) / (doc_freq + 0.5))
            denom = freq + k1 * (1.0 - b + b * (dl / max(avg_dl, 1e-9)))
            score += idf * ((freq * (k1 + 1.0)) / max(denom, 1e-9))
        scores.append(score)
    return scores


def calibrate_channel_scores(
    raw_scores: Sequence[float],
    *,
    slope: float = 1.35,
    scale_floor: float = 1e-4,
) -> tuple[list[float], float, float]:
    """Calibrate heterogeneous channel scores into [0, 1] via z-score + sigmoid (TRAP-50).

    Zero-signal candidates retain calibrated score 0.0 so pure noise is never promoted.
    """
    if not raw_scores:
        return [], 0.0, 0.0
    mean_val = sum(raw_scores) / len(raw_scores)
    variance = sum((s - mean_val) ** 2 for s in raw_scores) / len(raw_scores)
    std_val = math.sqrt(variance)

    calibrated: list[float] = []
    if std_val < scale_floor:
        max_raw = max(raw_scores)
        for raw in raw_scores:
            if raw <= 0.0 or max_raw <= 0.0:
                calibrated.append(0.0)
            else:
                calibrated.append(1.0 / (1.0 + math.exp(-slope * (raw / max(max_raw, 1e-9)))))
        return calibrated, mean_val, std_val

    for raw in raw_scores:
        if raw <= 0.0:
            calibrated.append(0.0)
            continue
        z_val = (raw - mean_val) / std_val
        prob = 1.0 / (1.0 + math.exp(-slope * z_val))
        calibrated.append(prob)
    return calibrated, mean_val, std_val


def dense_rank_positions(scores: Sequence[float]) -> list[int]:
    """Assign 1-based ranks descending by score with deterministic tie-breaking by index."""
    order = sorted(range(len(scores)), key=lambda idx: (-scores[idx], idx))
    ranks = [0] * len(scores)
    for rank_idx, item_idx in enumerate(order, 1):
        ranks[item_idx] = rank_idx
    return ranks


def fuse_bm25_and_dense(
    query_text: str,
    clauses: Sequence[ClauseValidityWindow],
    *,
    bm25_k1: float = 1.4,
    bm25_b: float = 0.75,
    dense_dim: int = 96,
    rrf_k: int = 40,
    bm25_weight: float = 0.48,
    dense_weight: float = 0.52,
    calibration_slope: float = 1.35,
    top_k: int = 5,
    min_signal: float = 0.10,
) -> tuple[list[ScoredClauseHit], FusionCalibrationStats]:
    """Rank active clauses using calibrated BM25 + dense semantic cosine + RRF (TRAP-50)."""
    if not clauses:
        stats = FusionCalibrationStats(
            candidate_count=0,
            bm25_mean=0.0,
            bm25_std=0.0,
            dense_mean=0.0,
            dense_std=0.0,
            rrf_k=rrf_k,
            bm25_weight=bm25_weight,
            dense_weight=dense_weight,
        )
        return [], stats

    query_tokens = tokenize_compliance_text(query_text)
    doc_token_lists = [
        tokenize_compliance_text(f"{c.heading} {c.normalized_text}") for c in clauses
    ]
    raw_bm25_list = compute_bm25_scores(query_tokens, doc_token_lists, k1=bm25_k1, b=bm25_b)

    query_vec = project_dense_vector(query_text, dim=dense_dim)
    raw_dense_list = [
        cosine_similarity(
            query_vec,
            project_dense_vector(f"{c.heading} {c.normalized_text}", dim=dense_dim),
        )
        for c in clauses
    ]

    cal_bm25, bm25_mean, bm25_std = calibrate_channel_scores(
        raw_bm25_list, slope=calibration_slope
    )
    cal_dense, dense_mean, dense_std = calibrate_channel_scores(
        raw_dense_list, slope=calibration_slope
    )
    bm25_ranks = dense_rank_positions(raw_bm25_list)
    dense_ranks = dense_rank_positions(raw_dense_list)
    max_possible_rrf = (bm25_weight + dense_weight) / (rrf_k + 1.0)

    hits: list[ScoredClauseHit] = []
    for idx, clause in enumerate(clauses):
        raw_b = raw_bm25_list[idx]
        raw_d = raw_dense_list[idx]
        if raw_b <= 0.0 and raw_d < min_signal:
            continue
        rrf_val = (bm25_weight / (rrf_k + bm25_ranks[idx])) + (
            dense_weight / (rrf_k + dense_ranks[idx])
        )
        rrf_norm = rrf_val / max(max_possible_rrf, 1e-9)
        cal_blend = bm25_weight * cal_bm25[idx] + dense_weight * cal_dense[idx]
        signal_gate = min(1.0, max(raw_d, min(1.0, raw_b / 4.0)))
        fused = (0.55 * cal_blend + 0.45 * rrf_norm) * (0.35 + 0.65 * signal_gate)
        hits.append(
            ScoredClauseHit(
                clause_id=clause.clause_id,
                rule_id=clause.rule_id,
                rule_family=clause.rule_family,
                article_no=clause.article_no,
                heading=clause.heading,
                exact_text=clause.exact_text,
                normalized_text=clause.normalized_text,
                char_start=clause.char_start,
                char_end=clause.char_end,
                effective_from=clause.effective_from,
                repealed_at=clause.repealed_at,
                raw_bm25=raw_b,
                calibrated_bm25=cal_bm25[idx],
                raw_dense_cosine=raw_d,
                calibrated_dense=cal_dense[idx],
                rrf_score=rrf_val,
                fused_score=fused,
                bm25_rank=bm25_ranks[idx],
                dense_rank=dense_ranks[idx],
            )
        )

    hits.sort(key=lambda h: (-h.fused_score, -h.raw_dense_cosine, h.clause_id))
    stats = FusionCalibrationStats(
        candidate_count=len(clauses),
        bm25_mean=bm25_mean,
        bm25_std=bm25_std,
        dense_mean=dense_mean,
        dense_std=dense_std,
        rrf_k=rrf_k,
        bm25_weight=bm25_weight,
        dense_weight=dense_weight,
    )
    return hits[: max(1, int(top_k))], stats
