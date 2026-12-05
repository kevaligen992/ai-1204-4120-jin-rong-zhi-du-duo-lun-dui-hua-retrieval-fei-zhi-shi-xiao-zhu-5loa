"""Unicode-exact financial statute/article/clause parser (TRAP-45)."""

from __future__ import annotations

import hashlib
import re
import unicodedata

from .contracts import (
    ClauseSpan,
    ParsedRegulation,
    RegulationDocument,
    UnicodeOffsetDiagnostic,
)

ARTICLE_HEADER_RE = re.compile(
    r"(?m)^[ \t\u3000]*(?:"
    r"(?P<cn>第[零一二三四五六七八九十百千万0-9０-９]+条(?:之[一二三四五六七八九十0-9]+)?)"
    r"|(?P<en>(?:Article|Section)\s+\d+(?:\.\d+)?)"
    r")(?P<rest>[^\n]*)"
)

SUBCLAUSE_MARKER_RE = re.compile(
    r"(?m)^[ \t\u3000]*(?:[（(][一二三四五六七八九十0-9０-９]+[）)]|第[一二三四五六七八九十0-9]+款)"
)

CN_DIGIT_MAP = {
    "零": 0,
    "一": 1,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
CN_UNIT_MAP = {"十": 10, "百": 100, "千": 1000, "万": 10000}


def normalize_for_matching(raw_segment: str) -> str:
    """Produce NFKC-normalized searchable text without mutating source offsets."""
    nfkc = unicodedata.normalize("NFKC", raw_segment)
    compact = re.sub(r"[\t\r\n\u3000]+", " ", nfkc)
    compact = re.sub(r" {2,}", " ", compact).strip()
    return compact


def parse_chinese_or_arabic_number(token: str) -> str:
    """Convert Chinese or full-width article number into canonical numeric string."""
    ascii_token = unicodedata.normalize("NFKC", token)
    digits = re.findall(r"\d+(?:\.\d+)?", ascii_token)
    if digits:
        return digits[0]
    cleaned = re.sub(r"[^零一二三四五六七八九十百千万]", "", ascii_token)
    if not cleaned:
        return ascii_token
    total = 0
    current = 0
    for ch in cleaned:
        if ch in CN_DIGIT_MAP:
            current = CN_DIGIT_MAP[ch]
        elif ch in CN_UNIT_MAP:
            unit = CN_UNIT_MAP[ch]
            if current == 0:
                current = 1
            if unit == 10000:
                total = (total + current) * unit
            else:
                total += current * unit
            current = 0
    total += current
    return str(total) if total > 0 else ascii_token


def canonical_article_no(raw_label: str) -> str:
    """Canonicalize an article heading label such as '第十二条' or 'Article 5'."""
    nfkc = unicodedata.normalize("NFKC", raw_label).strip()
    if nfkc.startswith("第") and "条" in nfkc:
        head, _, tail = nfkc.partition("条")
        num = parse_chinese_or_arabic_number(head[1:])
        if tail.startswith("之") and len(tail) > 1:
            sub = parse_chinese_or_arabic_number(tail[1:])
            return f"ART-{num}-{sub}"
        return f"ART-{num}"
    num = parse_chinese_or_arabic_number(nfkc)
    return f"ART-{num}"


def trim_raw_bounds(raw_text: str, start: int, end: int) -> tuple[int, int]:
    """Tighten [start, end) to exclude leading/trailing whitespace on raw Unicode text."""
    left = start
    right = end
    while left < right and raw_text[left].isspace():
        left += 1
    while right > left and raw_text[right - 1].isspace():
        right -= 1
    return left, right


def map_normalized_index_to_raw(raw_segment: str, norm_index: int) -> int:
    """Map an index in NFKC-normalized text back to its exact raw code-point offset."""
    if norm_index <= 0:
        return 0
    accumulated = 0
    for raw_idx, ch in enumerate(raw_segment):
        expanded = unicodedata.normalize("NFKC", ch)
        next_acc = accumulated + len(expanded)
        if next_acc >= norm_index:
            return raw_idx
        accumulated = next_acc
    return len(raw_segment)


def split_article_into_raw_subspans(
    raw_text: str,
    block_start: int,
    block_end: int,
    min_clause_chars: int,
) -> list[tuple[int, int]]:
    """Split an article block into sub-clause spans using exact indices into raw_text."""
    segment = raw_text[block_start:block_end]
    markers = list(SUBCLAUSE_MARKER_RE.finditer(segment))
    if len(markers) <= 1:
        trimmed = trim_raw_bounds(raw_text, block_start, block_end)
        return [trimmed] if trimmed[1] - trimmed[0] >= min_clause_chars else []

    spans: list[tuple[int, int]] = []
    preamble_end = block_start + markers[0].start()
    p_start, p_end = trim_raw_bounds(raw_text, block_start, preamble_end)
    if p_end - p_start >= min_clause_chars:
        spans.append((p_start, p_end))

    for idx, match in enumerate(markers):
        sub_start = block_start + match.start()
        sub_end = (
            block_start + markers[idx + 1].start()
            if idx + 1 < len(markers)
            else block_end
        )
        t_start, t_end = trim_raw_bounds(raw_text, sub_start, sub_end)
        if t_end - t_start >= min_clause_chars:
            spans.append((t_start, t_end))
    return spans


def parse_regulation_clauses(
    document: RegulationDocument,
    min_clause_chars: int = 8,
) -> ParsedRegulation:
    """Parse statute text into clauses while preserving exact Unicode offsets (TRAP-45)."""
    raw_text = document.raw_text
    if not raw_text or not raw_text.strip():
        raise ValueError(f"Regulation {document.rule_id} has empty raw_text")

    content_sha256 = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
    matches = list(ARTICLE_HEADER_RE.finditer(raw_text))
    clauses: list[ClauseSpan] = []

    if not matches:
        t_start, t_end = trim_raw_bounds(raw_text, 0, len(raw_text))
        exact = raw_text[t_start:t_end]
        clauses.append(
            ClauseSpan(
                clause_id=f"{document.rule_id}:ART-0:1",
                rule_id=document.rule_id,
                rule_family=document.rule_family,
                article_no="ART-0",
                clause_index=1,
                heading=document.title,
                exact_text=exact,
                normalized_text=normalize_for_matching(exact),
                char_start=t_start,
                char_end=t_end,
                product_line=document.product_line,
                jurisdiction=document.jurisdiction,
                effective_from=document.effective_from,
                repealed_at=document.repealed_at,
                status=document.status,
            )
        )
    else:
        seen_article_counts: dict[str, int] = {}
        for idx, match in enumerate(matches):
            raw_label = match.group("cn") or match.group("en") or f"ART-{idx + 1}"
            article_no = canonical_article_no(raw_label)
            block_start = match.start()
            block_end = matches[idx + 1].start() if idx + 1 < len(matches) else len(raw_text)
            heading_line = raw_text[match.start() : match.end()].strip()
            heading = normalize_for_matching(heading_line)[:80]

            subspans = split_article_into_raw_subspans(
                raw_text, block_start, block_end, min_clause_chars
            )
            if not subspans:
                t_start, t_end = trim_raw_bounds(raw_text, block_start, block_end)
                if t_end > t_start:
                    subspans = [(t_start, t_end)]

            for span_start, span_end in subspans:
                seen_article_counts[article_no] = seen_article_counts.get(article_no, 0) + 1
                clause_idx = seen_article_counts[article_no]
                exact_slice = raw_text[span_start:span_end]
                norm_text = normalize_for_matching(exact_slice)
                clause_id = f"{document.rule_id}:{article_no}:{clause_idx}"
                clauses.append(
                    ClauseSpan(
                        clause_id=clause_id,
                        rule_id=document.rule_id,
                        rule_family=document.rule_family,
                        article_no=article_no,
                        clause_index=clause_idx,
                        heading=heading,
                        exact_text=exact_slice,
                        normalized_text=norm_text,
                        char_start=span_start,
                        char_end=span_end,
                        product_line=document.product_line,
                        jurisdiction=document.jurisdiction,
                        effective_from=document.effective_from,
                        repealed_at=document.repealed_at,
                        status=document.status,
                    )
                )

    diagnostic = verify_unicode_offsets(raw_text, clauses)
    return ParsedRegulation(
        document=document,
        content_sha256=content_sha256,
        clauses=clauses,
        diagnostic=diagnostic,
    )


def verify_unicode_offsets(
    raw_text: str,
    clauses: list[ClauseSpan],
) -> UnicodeOffsetDiagnostic:
    """Verify every clause slice matches raw_text[char_start:char_end] verbatim."""
    verified = 0
    shifted = 0
    max_delta = 0
    for clause in clauses:
        sliced = raw_text[clause.char_start : clause.char_end]
        if sliced == clause.exact_text:
            verified += 1
        delta = abs(len(clause.exact_text) - len(clause.normalized_text))
        if delta > 0 or clause.exact_text != unicodedata.normalize("NFKC", clause.exact_text):
            shifted += 1
        if delta > max_delta:
            max_delta = delta
    return UnicodeOffsetDiagnostic(
        total_clauses=len(clauses),
        verified_exact_slices=verified,
        fullwidth_or_nfkc_shifted_clauses=shifted,
        max_length_delta_after_nfkc=max_delta,
        all_offsets_valid=(verified == len(clauses) and len(clauses) > 0),
    )
