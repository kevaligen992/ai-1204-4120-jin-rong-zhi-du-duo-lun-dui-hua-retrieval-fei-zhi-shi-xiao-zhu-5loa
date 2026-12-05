"""Half-open effective date evaluator (TRAP-23) and overlap detector (TRAP-25)."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from typing import Iterable, Sequence

from policy_rag_revoker.core.policy_wal_db import (
    EffectiveWindowOverlapError,
    normalize_iso_timestamp,
)

from .contracts import ClauseValidityWindow, OverlapConflict, WindowEvaluation


def parse_utc_epoch(iso_ts: str) -> datetime:
    """Parse canonical ISO-8601 UTC timestamp string into aware datetime."""
    canonical = normalize_iso_timestamp(iso_ts)
    return datetime.fromisoformat(canonical[:-1] + "+00:00").astimezone(timezone.utc)


def evaluate_half_open_window(
    clause: ClauseValidityWindow,
    inquiry_ts: str,
) -> WindowEvaluation:
    """Evaluate clause activity on half-open interval [effective_from, repealed_at) (TRAP-23).

    Exact boundary rules:
    - inquiry_ts < effective_from  -> NOT_YET_EFFECTIVE (inactive)
    - inquiry_ts == effective_from -> ACTIVE (inclusive left bound)
    - inquiry_ts == repealed_at    -> EXPIRED_AT_BOUNDARY (exclusive right bound)
    - inquiry_ts > repealed_at     -> REPEALED_BEFORE_INQUIRY (inactive)
    """
    canonical_inquiry = normalize_iso_timestamp(inquiry_ts)
    query_dt = parse_utc_epoch(canonical_inquiry)
    start_dt = parse_utc_epoch(clause.effective_from)
    end_dt = parse_utc_epoch(clause.repealed_at) if clause.repealed_at else None

    if end_dt is not None and end_dt <= start_dt:
        return WindowEvaluation(
            clause_id=clause.clause_id,
            rule_id=clause.rule_id,
            is_active=False,
            reason="EMPTY_OR_INVERTED_WINDOW",
            inquiry_ts=canonical_inquiry,
            effective_from=clause.effective_from,
            repealed_at=clause.repealed_at,
        )

    if query_dt < start_dt:
        return WindowEvaluation(
            clause_id=clause.clause_id,
            rule_id=clause.rule_id,
            is_active=False,
            reason="NOT_YET_EFFECTIVE",
            inquiry_ts=canonical_inquiry,
            effective_from=clause.effective_from,
            repealed_at=clause.repealed_at,
        )

    if end_dt is not None:
        if query_dt == end_dt:
            return WindowEvaluation(
                clause_id=clause.clause_id,
                rule_id=clause.rule_id,
                is_active=False,
                reason="EXPIRED_AT_BOUNDARY",
                inquiry_ts=canonical_inquiry,
                effective_from=clause.effective_from,
                repealed_at=clause.repealed_at,
            )
        if query_dt > end_dt:
            return WindowEvaluation(
                clause_id=clause.clause_id,
                rule_id=clause.rule_id,
                is_active=False,
                reason="REPEALED_BEFORE_INQUIRY",
                inquiry_ts=canonical_inquiry,
                effective_from=clause.effective_from,
                repealed_at=clause.repealed_at,
            )

    return WindowEvaluation(
        clause_id=clause.clause_id,
        rule_id=clause.rule_id,
        is_active=True,
        reason="ACTIVE_IN_WINDOW",
        inquiry_ts=canonical_inquiry,
        effective_from=clause.effective_from,
        repealed_at=clause.repealed_at,
    )


def intervals_overlap_half_open(
    left_start: str,
    left_end: str | None,
    right_start: str,
    right_end: str | None,
) -> tuple[bool, str | None, str | None]:
    """Check whether [left_start, left_end) and [right_start, right_end) intersect (TRAP-25).

    Touching boundaries where left_end == right_start do NOT overlap under half-open semantics.
    """
    l_s = parse_utc_epoch(left_start)
    l_e = parse_utc_epoch(left_end) if left_end else None
    r_s = parse_utc_epoch(right_start)
    r_e = parse_utc_epoch(right_end) if right_end else None

    if (l_e is not None and l_e <= l_s) or (r_e is not None and r_e <= r_s):
        return False, None, None

    max_start_dt = l_s if l_s >= r_s else r_s
    max_start_iso = normalize_iso_timestamp(left_start if l_s >= r_s else right_start)

    if l_e is None and r_e is None:
        return True, max_start_iso, None
    if l_e is None:
        assert r_e is not None
        if max_start_dt < r_e:
            return True, max_start_iso, normalize_iso_timestamp(right_end or "")
        return False, None, None
    if r_e is None:
        if max_start_dt < l_e:
            return True, max_start_iso, normalize_iso_timestamp(left_end or "")
        return False, None, None

    min_end_dt = l_e if l_e <= r_e else r_e
    min_end_iso = normalize_iso_timestamp(left_end if l_e <= r_e else right_end or "")
    if max_start_dt < min_end_dt:
        return True, max_start_iso, min_end_iso
    return False, None, None


def detect_amendment_window_overlaps(
    clauses: Iterable[ClauseValidityWindow],
) -> list[OverlapConflict]:
    """Detect overlapping effective windows across distinct rule versions of the same article (TRAP-25)."""
    grouped: dict[tuple[str, str, str, str], list[ClauseValidityWindow]] = defaultdict(list)
    for clause in clauses:
        key = (
            clause.rule_family,
            clause.article_no,
            clause.product_line,
            clause.jurisdiction,
        )
        grouped[key].append(clause)

    conflicts: list[OverlapConflict] = []
    for (family, article_no, product_line, jurisdiction), bucket in sorted(grouped.items()):
        # Collapse sub-clauses within the same rule_id to one representative window per rule version.
        by_rule: dict[str, ClauseValidityWindow] = {}
        for item in bucket:
            by_rule.setdefault(item.rule_id, item)
        ordered = sorted(
            by_rule.values(),
            key=lambda c: (parse_utc_epoch(c.effective_from), c.rule_id),
        )
        for i in range(len(ordered)):
            for j in range(i + 1, len(ordered)):
                left = ordered[i]
                right = ordered[j]
                overlaps, ov_start, ov_end = intervals_overlap_half_open(
                    left.effective_from,
                    left.repealed_at,
                    right.effective_from,
                    right.repealed_at,
                )
                if overlaps and ov_start is not None:
                    conflicts.append(
                        OverlapConflict(
                            rule_family=family,
                            article_no=article_no,
                            product_line=product_line,
                            jurisdiction=jurisdiction,
                            left_rule_id=left.rule_id,
                            left_clause_id=left.clause_id,
                            left_window=(left.effective_from, left.repealed_at),
                            right_rule_id=right.rule_id,
                            right_clause_id=right.clause_id,
                            right_window=(right.effective_from, right.repealed_at),
                            overlap_start=ov_start,
                            overlap_end=ov_end,
                        )
                    )
    return conflicts


def assert_no_window_overlaps(clauses: Sequence[ClauseValidityWindow]) -> None:
    """Raise EffectiveWindowOverlapError if any amendment window conflict exists (TRAP-25)."""
    conflicts = detect_amendment_window_overlaps(clauses)
    if conflicts:
        first = conflicts[0]
        raise EffectiveWindowOverlapError(
            f"Overlapping effective windows in {first.rule_family}/{first.article_no}: "
            f"{first.left_rule_id} conflicts with {first.right_rule_id} "
            f"starting {first.overlap_start}",
            details={"conflicts": [c.to_dict() for c in conflicts]},
        )
