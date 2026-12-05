"""Deterministic receipt hashing, repeal-impact tracking, and ledger lineage audit."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Sequence

from .contracts import LedgerEntryRecord, LineageAuditSummary


def build_receipt_id(session_id: str, turn_index: int, policy_hash: str) -> str:
    """Create a deterministic, collision-resistant compliance Q&A receipt identifier."""
    seed = f"{session_id}:{turn_index}:{policy_hash[:16]}"
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]
    return f"RCPT-{turn_index:03d}-{digest}"


def compute_receipt_sha256(
    *,
    receipt_id: str,
    session_id: str,
    turn_index: int,
    inquiry_date: str,
    policy_hash: str,
    abstained: bool,
    answer_text: str,
    cited_clause_ids: Sequence[str],
) -> str:
    """Compute canonical SHA-256 integrity digest for a compliance Q&A receipt."""
    payload = {
        "receipt_id": receipt_id,
        "session_id": session_id,
        "turn_index": turn_index,
        "inquiry_date": inquiry_date,
        "policy_hash": policy_hash,
        "abstained": bool(abstained),
        "answer_text": answer_text,
        "cited_clause_ids": sorted(set(cited_clause_ids)),
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def verify_receipt_digest(entry: LedgerEntryRecord) -> bool:
    """Recompute and verify the cryptographic integrity hash of a ledger receipt."""
    cited_ids = [str(c["clause_id"]) for c in entry.citations]
    recomputed = compute_receipt_sha256(
        receipt_id=entry.receipt_id,
        session_id=entry.session_id,
        turn_index=entry.turn_index,
        inquiry_date=entry.inquiry_date,
        policy_hash=entry.policy_hash,
        abstained=entry.abstained,
        answer_text=entry.answer_text,
        cited_clause_ids=cited_ids,
    )
    return recomputed == entry.receipt_sha256


def find_impacted_receipt_ids(
    entries: Sequence[LedgerEntryRecord],
    repealed_clause_ids: Sequence[str],
    effective_at: str,
) -> list[str]:
    """Identify historical receipts whose citations include newly repealed clauses."""
    repealed_set = set(repealed_clause_ids)
    if not repealed_set:
        return []
    impacted: list[str] = []
    for entry in entries:
        if entry.abstained:
            continue
        if entry.inquiry_date < effective_at:
            # Historical inquiry strictly before repeal date remains historically valid,
            # unless the receipt already cites a clause invalidated at or before inquiry_date.
            continue
        cited = {str(c["clause_id"]) for c in entry.citations}
        if cited & repealed_set:
            impacted.append(entry.receipt_id)
    return sorted(set(impacted))


def flatten_audit_citations(sentence_verifications: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Flatten sentence-level citation bindings into ledger citation rows."""
    flattened: list[dict[str, Any]] = []
    for sent in sentence_verifications:
        sent_idx = int(sent["sentence_index"])
        for binding in sent.get("bindings", []):
            flattened.append(
                {
                    "sentence_index": sent_idx,
                    "clause_id": str(binding["clause_id"]),
                    "rule_id": str(binding["rule_id"]),
                    "article_no": str(binding["article_no"]),
                    "char_start": int(binding["char_start"]),
                    "char_end": int(binding["char_end"]),
                    "support_score": float(binding["support_score"]),
                }
            )
    return flattened


def build_lineage_audit_summary(
    *,
    current_policy_hash: str,
    entries: Sequence[LedgerEntryRecord],
    invalidation_events_count: int,
) -> LineageAuditSummary:
    """Aggregate ledger verification, staleness counts, and invariant checks."""
    total = len(entries)
    abstained = sum(1 for e in entries if e.abstained)
    answered = total - abstained
    stale = sum(1 for e in entries if e.stale_after_repeal)
    hashes_ok = all(verify_receipt_digest(e) for e in entries)
    zero_repealed_ok = all(e.zero_repealed_verified for e in entries)
    return LineageAuditSummary(
        current_policy_hash=current_policy_hash,
        total_receipts=total,
        answered_receipts=answered,
        abstained_receipts=abstained,
        stale_after_repeal_count=stale,
        invalidation_events_count=invalidation_events_count,
        all_receipt_hashes_valid=hashes_ok,
        zero_repealed_invariant_holds=zero_repealed_ok,
    )
