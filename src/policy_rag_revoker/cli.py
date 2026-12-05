"""Command-line interface for policy_rag_revoker compliance RAG and repeal engine."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
from typing import Any

from policy_rag_revoker.compliance_qa_ledger.contracts import (
    ComplianceAskCommand,
    PublishRuleCommand,
    RepealRuleCommand,
)
from policy_rag_revoker.compliance_qa_ledger.service import ComplianceQALedgerService
from policy_rag_revoker.core.policy_wal_db import (
    EffectiveWindowOverlapError,
    RepealCycleError,
)


def _project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _default_db_path() -> Path:
    env = os.environ.get("POLICY_DB_PATH")
    if env:
        return Path(env)
    return _project_root() / "data" / "policy_rag_revoker.db"


def _default_config_path() -> Path | None:
    env = os.environ.get("POLICY_CONFIG_PATH")
    if env:
        return Path(env)
    candidate = _project_root() / "configs" / "compliance_rag.json"
    return candidate if candidate.is_file() else None


def run_demo_scenario(db_path: Path | None = None, config_path: Path | None = None) -> dict[str, Any]:
    """Execute end-to-end banking/brokerage multi-turn Q&A and repeal propagation demo."""
    sample_dir = _project_root() / "sample_data"
    rules_fixture = json.loads(
        (sample_dir / "banking_brokerage_rules.json").read_text(encoding="utf-8")
    )
    repeal_fixture = json.loads(
        (sample_dir / "repeal_amendment_chain.json").read_text(encoding="utf-8")
    )

    with tempfile.TemporaryDirectory(prefix="policy_demo_") as tmpdir:
        active_db = db_path or (Path(tmpdir) / "demo_policy.db")
        service = ComplianceQALedgerService(active_db, config_path=config_path)

        published = []
        for item in rules_fixture["regulations"]:
            published.append(
                service.publish_rule(
                    PublishRuleCommand(
                        rule_id=item["rule_id"],
                        rule_family=item["rule_family"],
                        title=item["title"],
                        issuer=item["issuer"],
                        product_line=item["product_line"],
                        jurisdiction=item["jurisdiction"],
                        effective_from=item["effective_from"],
                        raw_text=item["raw_text"],
                        repealed_at=item.get("repealed_at"),
                    )
                )
            )

        pre_repeal_turns = []
        for turn in rules_fixture["multiturn_queries"]:
            outcome = service.ask(
                ComplianceAskCommand(
                    session_id=turn["session_id"],
                    question=turn["question"],
                    product_line=turn.get("product_line"),
                    jurisdiction=turn.get("jurisdiction"),
                    inquiry_date=turn.get("inquiry_date"),
                )
            )
            pre_repeal_turns.append(outcome.to_dict())

        for item in repeal_fixture.get("replacement_regulations", []):
            service.publish_rule(
                PublishRuleCommand(
                    rule_id=item["rule_id"],
                    rule_family=item["rule_family"],
                    title=item["title"],
                    issuer=item["issuer"],
                    product_line=item["product_line"],
                    jurisdiction=item["jurisdiction"],
                    effective_from=item["effective_from"],
                    raw_text=item["raw_text"],
                )
            )

        repeal_reports = []
        for edge in repeal_fixture["repeal_edges"]:
            repeal_reports.append(
                service.repeal_rule(
                    RepealRuleCommand(
                        source_rule_id=edge["source_rule_id"],
                        target_rule_id=edge["target_rule_id"],
                        relation=edge["relation"],
                        effective_at=edge["effective_at"],
                        reason=edge["reason"],
                        target_article_no=edge.get("target_article_no"),
                    )
                )
            )

        post_repeal_turn = service.ask(
            ComplianceAskCommand(
                session_id="demo-margin-session",
                question="按2025年3月1日查询，融资融券维持担保比例和保证金要求是多少？",
                inquiry_date="2025-03-01",
            )
        )
        audit = service.audit_lineage()

        return {
            "mode": "demo",
            "published_count": len(published),
            "pre_repeal_turns": pre_repeal_turns,
            "repeal_reports": repeal_reports,
            "post_repeal_turn": post_repeal_turn.to_dict(),
            "lineage_audit": audit.to_dict(),
        }


def run_degraded_scenario(config_path: Path | None = None) -> dict[str, Any]:
    """Exercise all degraded & adversarial fixtures (TRAP-20/23/25/44/45/54)."""
    sample_dir = _project_root() / "sample_data"
    fixture = json.loads(
        (sample_dir / "degraded_compliance_cases.json").read_text(encoding="utf-8")
    )

    with tempfile.TemporaryDirectory(prefix="policy_degraded_") as tmpdir:
        service = ComplianceQALedgerService(
            Path(tmpdir) / "degraded_policy.db", config_path=config_path
        )

        # 1. Mixed full-width & Unicode symbol offset fidelity (TRAP-45)
        unicode_rule = fixture["unicode_fullwidth_rule"]
        unicode_pub = service.publish_rule(
            PublishRuleCommand(
                rule_id=unicode_rule["rule_id"],
                rule_family=unicode_rule["rule_family"],
                title=unicode_rule["title"],
                issuer=unicode_rule["issuer"],
                product_line=unicode_rule["product_line"],
                jurisdiction=unicode_rule["jurisdiction"],
                effective_from=unicode_rule["effective_from"],
                raw_text=unicode_rule["raw_text"],
            )
        )

        # 2. Cyclic repeal chain rejection (TRAP-20)
        for cyc_rule in fixture["cyclic_repeal_case"]["rules"]:
            service.publish_rule(
                PublishRuleCommand(
                    rule_id=cyc_rule["rule_id"],
                    rule_family=cyc_rule["rule_family"],
                    title=cyc_rule["title"],
                    issuer=cyc_rule["issuer"],
                    product_line=cyc_rule["product_line"],
                    jurisdiction=cyc_rule["jurisdiction"],
                    effective_from=cyc_rule["effective_from"],
                    raw_text=cyc_rule["raw_text"],
                )
            )
        edges = fixture["cyclic_repeal_case"]["edges"]
        service.repeal_rule(RepealRuleCommand(**edges[0]))
        cycle_rejected = False
        cycle_error = ""
        try:
            service.repeal_rule(RepealRuleCommand(**edges[1]))
        except RepealCycleError as exc:
            cycle_rejected = True
            cycle_error = exc.message

        # 3. Exact repeal-boundary timestamp exclusion (TRAP-23)
        boundary_case = fixture["exact_boundary_case"]
        boundary_rule = boundary_case["rule"]
        service.publish_rule(
            PublishRuleCommand(
                rule_id=boundary_rule["rule_id"],
                rule_family=boundary_rule["rule_family"],
                title=boundary_rule["title"],
                issuer=boundary_rule["issuer"],
                product_line=boundary_rule["product_line"],
                jurisdiction=boundary_rule["jurisdiction"],
                effective_from=boundary_rule["effective_from"],
                repealed_at=boundary_rule["repealed_at"],
                raw_text=boundary_rule["raw_text"],
            )
        )
        boundary_clauses = service.sectioner.get_clauses_for_rule(boundary_rule["rule_id"])
        boundary_verdict = service.effective_gate.evaluate_clause_by_id(
            boundary_clauses[0].clause_id,
            boundary_case["boundary_inquiry_ts"],
        )

        # 4. Overlapping amendment effective windows (TRAP-25)
        overlap_case = fixture["overlapping_window_case"]
        service.publish_rule(PublishRuleCommand(**overlap_case["first_rule"]))
        overlap_rejected = False
        overlap_error = ""
        try:
            service.publish_rule(
                PublishRuleCommand(**overlap_case["second_rule"], reject_overlaps=True)
            )
        except EffectiveWindowOverlapError as exc:
            overlap_rejected = True
            overlap_error = exc.message

        # 5. Calibrated ungrounded / OOD refusal gate (TRAP-44)
        ood_case = fixture["ood_query_case"]
        ood_outcome = service.ask(
            ComplianceAskCommand(
                session_id=ood_case["session_id"],
                question=ood_case["question"],
                inquiry_date=ood_case["inquiry_date"],
            )
        )

        return {
            "mode": "degraded",
            "unicode_offset_check": unicode_pub["unicode_diagnostic"],
            "cyclic_repeal_guard": {
                "rejected": cycle_rejected,
                "error": cycle_error,
            },
            "exact_boundary_guard": boundary_verdict.to_dict(),
            "overlap_window_guard": {
                "rejected": overlap_rejected,
                "error": overlap_error,
            },
            "ood_refusal_guard": {
                "abstained": ood_outcome.abstained,
                "refusal_reason": ood_outcome.refusal_reason,
                "calibrated_confidence": ood_outcome.calibrated_confidence,
                "zero_repealed_verified": ood_outcome.zero_repealed_verified,
            },
        }


def build_parser() -> argparse.ArgumentParser:
    """Create argparse CLI parser with all compliance workflow subcommands."""
    parser = argparse.ArgumentParser(
        prog="policy_rag_revoker",
        description="Financial compliance multi-turn RAG, repeal propagation & citation check CLI",
    )
    parser.add_argument("--db", default=None, help="Path to SQLite WAL database file")
    parser.add_argument("--config", default=None, help="Path to compliance_rag.json")

    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("demo", help="Run normal banking/brokerage multi-turn + repeal demo")
    sub.add_parser("degraded", help="Run degraded/adversarial guard diagnostics")

    pub = sub.add_parser("publish-rule", help="Publish a compliance regulation")
    pub.add_argument("--rule-id", required=True)
    pub.add_argument("--rule-family", required=True)
    pub.add_argument("--title", required=True)
    pub.add_argument("--issuer", default="NFRA")
    pub.add_argument("--product-line", required=True)
    pub.add_argument("--jurisdiction", default="CN-MAINLAND")
    pub.add_argument("--effective-from", required=True)
    pub.add_argument("--repealed-at", default=None)
    pub.add_argument("--text", required=True)
    pub.add_argument("--reject-overlaps", action="store_true")

    rep = sub.add_parser("repeal", help="Record a statute repeal or partial amendment")
    rep.add_argument("--source-rule-id", required=True)
    rep.add_argument("--target-rule-id", required=True)
    rep.add_argument("--relation", default="REPEALS")
    rep.add_argument("--effective-at", required=True)
    rep.add_argument("--reason", required=True)
    rep.add_argument("--target-article-no", default=None)

    ask_cmd = sub.add_parser("ask", help="Run a multi-turn compliance retrieval & check")
    ask_cmd.add_argument("--session-id", required=True)
    ask_cmd.add_argument("--question", required=True)
    ask_cmd.add_argument("--product-line", default=None)
    ask_cmd.add_argument("--jurisdiction", default=None)
    ask_cmd.add_argument("--inquiry-date", default=None)
    ask_cmd.add_argument("--top-k", type=int, default=5)

    led = sub.add_parser("ledger", help="Inspect persisted compliance Q&A audit ledger")
    led.add_argument("--session-id", default=None)
    led.add_argument("--limit", type=int, default=20)
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint printing deterministic JSON responses."""
    parser = build_parser()
    args = parser.parse_args(argv)
    config_path = Path(args.config) if args.config else _default_config_path()

    if args.command == "demo":
        db_override = Path(args.db) if args.db else None
        payload = run_demo_scenario(db_path=db_override, config_path=config_path)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    if args.command == "degraded":
        payload = run_degraded_scenario(config_path=config_path)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    db_path = Path(args.db) if args.db else _default_db_path()
    service = ComplianceQALedgerService(db_path, config_path=config_path)

    if args.command == "publish-rule":
        payload = service.publish_rule(
            PublishRuleCommand(
                rule_id=args.rule_id,
                rule_family=args.rule_family,
                title=args.title,
                issuer=args.issuer,
                product_line=args.product_line,
                jurisdiction=args.jurisdiction,
                effective_from=args.effective_from,
                raw_text=args.text,
                repealed_at=args.repealed_at,
                reject_overlaps=args.reject_overlaps,
            )
        )
    elif args.command == "repeal":
        payload = service.repeal_rule(
            RepealRuleCommand(
                source_rule_id=args.source_rule_id,
                target_rule_id=args.target_rule_id,
                relation=args.relation,
                effective_at=args.effective_at,
                reason=args.reason,
                target_article_no=args.target_article_no,
            )
        )
    elif args.command == "ask":
        outcome = service.ask(
            ComplianceAskCommand(
                session_id=args.session_id,
                question=args.question,
                product_line=args.product_line,
                jurisdiction=args.jurisdiction,
                inquiry_date=args.inquiry_date,
                top_k=args.top_k,
            )
        )
        payload = outcome.to_dict()
    elif args.command == "ledger":
        entries = service.query_ledger(session_id=args.session_id, limit=args.limit)
        audit = service.audit_lineage()
        payload = {
            "audit": audit.to_dict(),
            "entries": [entry.to_dict() for entry in entries],
        }
    else:
        parser.error(f"Unknown command: {args.command}")
        return 2

    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
