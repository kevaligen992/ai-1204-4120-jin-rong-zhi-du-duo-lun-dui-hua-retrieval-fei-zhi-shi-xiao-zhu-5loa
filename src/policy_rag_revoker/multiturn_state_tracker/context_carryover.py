"""Multi-turn financial compliance context carryover and elliptical query rewriter."""

from __future__ import annotations

import re
import unicodedata

from policy_rag_revoker.core.policy_wal_db import normalize_iso_timestamp

from .contracts import (
    ComplianceTurnInput,
    RegulatoryContextState,
    ResolvedFollowUpQuery,
)

PRODUCT_LINE_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("brokerage_margin", ("融资融券", "两融", "担保比例", "保证金", "平仓线", "券商信用")),
    ("wealth_management", ("银行理财", "理财产品", "代销理财", "净值型理财", "双录", "冷静期")),
    ("private_fund", ("私募基金", "私募证券", "合格投资者", "风险准备金", "私募杠杆")),
    ("investor_suitability", ("适当性管理", "适当性匹配", "风险承受能力", "风险匹配")),
    ("retail_lending", ("消费贷", "个人贷款", "授信额度", "贷款用途", "贷后管理")),
)

JURISDICTION_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("CN-SH", ("上海", "上交所", "沪市", "CN-SH")),
    ("CN-SZ", ("深圳", "深交所", "深市", "CN-SZ")),
    ("HK", ("香港", "港股通", "SFC", "HK")),
    ("CROSS-BORDER", ("跨境", "离岸", "QDII", "CROSS-BORDER")),
    ("CN-MAINLAND", ("全国", "中国大陆", "境内", "证监会", "金融监管总局", "CN-MAINLAND")),
)

FOLLOWUP_CUES: tuple[str, ...] = (
    "那如果",
    "如果改",
    "如果是",
    "那它",
    "它的",
    "该业务",
    "此类",
    "这种情况下",
    "上述",
    "前面说的",
    "改按",
    "换成",
    "呢？",
    "呢?",
    "还有呢",
    "比例呢",
    "上限呢",
    "期限呢",
    "what about",
    "how about",
    "for that",
)

TOPIC_LEXICON: tuple[str, ...] = (
    "融资融券",
    "保证金比例",
    "维持担保比例",
    "强制平仓",
    "理财产品",
    "适当性匹配",
    "风险承受能力",
    "专业投资者",
    "普通投资者",
    "合格投资者",
    "双录留痕",
    "私募基金",
    "杠杆上限",
    "风险准备金",
    "信息披露",
    "冷静期",
)

ISO_DATE_RE = re.compile(r"\b(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})\b")
CN_DATE_RE = re.compile(r"(20\d{2})年(\d{1,2})月(?:(\d{1,2})日)?")


def extract_product_line(question: str) -> str | None:
    """Detect financial compliance product line mentioned in raw question."""
    text = unicodedata.normalize("NFKC", question)
    best_line: str | None = None
    best_hits = 0
    for line, keywords in PRODUCT_LINE_KEYWORDS:
        hits = sum(1 for kw in keywords if kw in text)
        if hits > best_hits:
            best_hits = hits
            best_line = line
    return best_line


def extract_jurisdiction(question: str) -> str | None:
    """Detect jurisdiction override mentioned in raw question."""
    text = unicodedata.normalize("NFKC", question)
    for jurisdiction, keywords in JURISDICTION_KEYWORDS:
        if any(kw in text for kw in keywords):
            return jurisdiction
    return None


def extract_inquiry_date(question: str) -> str | None:
    """Parse explicit YYYY-MM-DD or Chinese year-month-day date from question text."""
    text = unicodedata.normalize("NFKC", question)
    iso_match = ISO_DATE_RE.search(text)
    if iso_match:
        year, month, day = (int(iso_match.group(i)) for i in (1, 2, 3))
        if 1 <= month <= 12 and 1 <= day <= 31:
            return normalize_iso_timestamp(f"{year:04d}-{month:02d}-{day:02d}")
    cn_match = CN_DATE_RE.search(text)
    if cn_match:
        year = int(cn_match.group(1))
        month = int(cn_match.group(2))
        day = int(cn_match.group(3)) if cn_match.group(3) else 1
        if 1 <= month <= 12 and 1 <= day <= 31:
            return normalize_iso_timestamp(f"{year:04d}-{month:02d}-{day:02d}")
    return None


def extract_topic_anchors(question: str, max_topics: int = 5) -> list[str]:
    """Extract regulatory domain anchor phrases from the current user turn."""
    text = unicodedata.normalize("NFKC", question)
    found = [term for term in TOPIC_LEXICON if term in text]
    return found[:max_topics]


def is_elliptical_followup(question: str, prior_state: RegulatoryContextState | None) -> bool:
    """Identify whether the current question relies on prior turn context."""
    if prior_state is None or prior_state.turn_count == 0:
        return False
    normalized = unicodedata.normalize("NFKC", question).strip()
    lowered = normalized.lower()
    if any(cue in normalized or cue in lowered for cue in FOLLOWUP_CUES):
        return True
    if len(normalized) <= 18 and extract_product_line(normalized) is None:
        return True
    return False


def resolve_turn_context(
    turn_input: ComplianceTurnInput,
    prior_state: RegulatoryContextState | None,
    *,
    default_product_line: str = "general_compliance",
    default_jurisdiction: str = "CN-MAINLAND",
    default_inquiry_date: str = "2025-01-15T00:00:00Z",
    max_carried_topics: int = 5,
) -> tuple[ResolvedFollowUpQuery, RegulatoryContextState]:
    """Resolve current turn slots via carryover/override and construct expanded query."""
    question = turn_input.question.strip()
    if not question:
        raise ValueError("Compliance question must not be empty")

    explicit_product = turn_input.product_line or extract_product_line(question)
    explicit_jurisdiction = turn_input.jurisdiction or extract_jurisdiction(question)
    raw_date = turn_input.inquiry_date or extract_inquiry_date(question)
    explicit_date = normalize_iso_timestamp(raw_date) if raw_date else None

    carried_slots: list[str] = []
    overridden_slots: list[str] = []

    if explicit_product:
        product_line = explicit_product
        if prior_state and prior_state.product_line != explicit_product:
            overridden_slots.append("product_line")
    elif prior_state:
        product_line = prior_state.product_line
        carried_slots.append("product_line")
    else:
        product_line = default_product_line

    if explicit_jurisdiction:
        jurisdiction = explicit_jurisdiction
        if prior_state and prior_state.jurisdiction != explicit_jurisdiction:
            overridden_slots.append("jurisdiction")
    elif prior_state:
        jurisdiction = prior_state.jurisdiction
        carried_slots.append("jurisdiction")
    else:
        jurisdiction = default_jurisdiction

    if explicit_date:
        inquiry_date = explicit_date
        if prior_state and prior_state.inquiry_date != explicit_date:
            overridden_slots.append("inquiry_date")
    elif prior_state:
        inquiry_date = prior_state.inquiry_date
        carried_slots.append("inquiry_date")
    else:
        inquiry_date = normalize_iso_timestamp(default_inquiry_date)

    followup = is_elliptical_followup(question, prior_state)
    current_topics = extract_topic_anchors(question, max_topics=max_carried_topics)
    if "product_line" in overridden_slots:
        merged_topics = current_topics[:max_carried_topics]
    else:
        prior_topics = list(prior_state.topic_anchors) if prior_state else []
        seen: set[str] = set()
        merged_topics = []
        for term in current_topics + prior_topics:
            if term not in seen:
                seen.add(term)
                merged_topics.append(term)
            if len(merged_topics) >= max_carried_topics:
                break

    query_parts = [question]
    if followup and prior_state and prior_state.topic_anchors:
        missing_anchors = [
            anchor for anchor in prior_state.topic_anchors if anchor not in question
        ]
        if missing_anchors:
            query_parts.append(" ".join(missing_anchors[:3]))
            carried_slots.append("topic_anchors")

    resolved_query = " ".join(part for part in query_parts if part).strip()
    next_turn_index = (prior_state.turn_count if prior_state else 0) + 1

    new_state = RegulatoryContextState(
        session_id=turn_input.session_id,
        product_line=product_line,
        jurisdiction=jurisdiction,
        inquiry_date=inquiry_date,
        topic_anchors=tuple(merged_topics),
        turn_count=next_turn_index,
    )
    resolved = ResolvedFollowUpQuery(
        session_id=turn_input.session_id,
        turn_index=next_turn_index,
        raw_question=question,
        resolved_query=resolved_query,
        product_line=product_line,
        jurisdiction=jurisdiction,
        inquiry_date=inquiry_date,
        is_followup=followup,
        carried_slots=tuple(carried_slots),
        overridden_slots=tuple(overridden_slots),
        topic_anchors=tuple(merged_topics),
    )
    return resolved, new_state
