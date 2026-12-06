"""Command-line interface for nuclear_maint_rag."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Sequence

from . import build_pipeline, default_project_root
from .core.vault_sqlite import NuclearDomainError, load_json_payload
from .maint_rag_audit import MaintRagAuditService
from .nuke_doc_versioner import PublishDelta


def _run_demo(args: argparse.Namespace) -> int:
    root = default_project_root()
    dialogues = load_json_payload(root / "sample_data" / "engineer_dialogues.json")
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = args.db or str(Path(tmpdir) / "nuclear_demo.db")
        snap_path = str(Path(tmpdir) / "policy_snapshot.json")
        pipe = build_pipeline(db_path=db_path, policy_path=args.config, snapshot_path=snap_path)
        try:
            reports = []
            for item in dialogues:
                report, seq = pipe.answer_dialogue(
                    dialogue_id=str(item["dialogue_id"]),
                    turns=item["turns"],
                    role=str(item["role"]),
                    clearance_level=int(item["clearance_level"]),
                    as_of_utc=str(item["as_of_utc"]),
                )
                serialized = MaintRagAuditService.serialize(report)
                serialized["audit_seq"] = seq
                reports.append(serialized)
            snap = pipe.versioner.current_snapshot()
            payload = {
                "mode": "demo",
                "version_id": snap.version_id,
                "config_hash": snap.config_hash,
                "dialogue_count": len(reports),
                "reports": reports,
            }
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        finally:
            pipe.close()
    return 0


def _run_degraded(args: argparse.Namespace) -> int:
    root = default_project_root()
    cases = load_json_payload(root / "sample_data" / "degraded_rad_queries.json")
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = args.db or str(Path(tmpdir) / "nuclear_degraded.db")
        pipe = build_pipeline(db_path=db_path, policy_path=args.config)
        try:
            outcomes = []
            for case in cases:
                report, seq = pipe.answer_dialogue(
                    dialogue_id=str(case["case_id"]),
                    turns=case["turns"],
                    role=str(case["role"]),
                    clearance_level=int(case["clearance_level"]),
                    as_of_utc=str(case["as_of_utc"]),
                    extra_acl_rules=case.get("extra_acl_rules", ()),
                )
                row = MaintRagAuditService.serialize(report)
                row["audit_seq"] = seq
                row["expected_outcome"] = case.get("expected_outcome", "")
                outcomes.append(row)
            print(json.dumps({"mode": "degraded", "case_count": len(outcomes), "cases": outcomes}, ensure_ascii=False, indent=2))
        finally:
            pipe.close()
    return 0


def _run_ask(args: argparse.Namespace) -> int:
    turns = [{"speaker": "engineer", "text": t} for t in args.turn]
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = args.db or str(Path(tmpdir) / "nuclear_ask.db")
        pipe = build_pipeline(db_path=db_path, policy_path=args.config)
        try:
            report, seq = pipe.answer_dialogue(
                dialogue_id=args.dialogue_id,
                turns=turns,
                role=args.role,
                clearance_level=args.clearance,
                as_of_utc=args.as_of_utc,
            )
            data = MaintRagAuditService.serialize(report)
            data["audit_seq"] = seq
            print(json.dumps(data, ensure_ascii=False, indent=2))
        finally:
            pipe.close()
    return 0


def _run_publish(args: argparse.Namespace) -> int:
    db_path = args.db or os.environ.get("NUCLEAR_RAG_DB", "/tmp/nuclear_maint_rag.db")
    pipe = build_pipeline(db_path=db_path, policy_path=args.config)
    try:
        overrides = json.loads(args.overrides_json) if args.overrides_json else None
        snap = pipe.publish_policy(
            PublishDelta(
                expected_version=args.expected_version,
                committed_by=args.actor,
                note=args.note,
                workpack_overrides=overrides,
            )
        )
        print(
            json.dumps(
                {
                    "status": "PUBLISHED",
                    "version_id": snap.version_id,
                    "config_hash": snap.config_hash,
                    "committed_by": snap.committed_by,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    except NuclearDomainError as exc:
        print(json.dumps({"status": "ERROR", "code": exc.code, "detail": exc.detail}, ensure_ascii=False, indent=2))
        return 2
    finally:
        pipe.close()


def _run_verify_audit(args: argparse.Namespace) -> int:
    db_path = args.db or os.environ.get("NUCLEAR_RAG_DB", "/tmp/nuclear_maint_rag.db")
    auditor = MaintRagAuditService(db_path=db_path)
    try:
        rows = auditor.list_records(limit=args.limit, config_hash=args.config_hash)
        print(json.dumps({"count": len(rows), "records": rows}, ensure_ascii=False, indent=2))
    finally:
        auditor.close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="nuclear-maint-rag", description="Nuclear island maintenance RAG CLI")
    parser.add_argument("--db", default=None, help="SQLite WAL database path")
    parser.add_argument("--config", default=None, help="Policy JSON path")
    sub = parser.add_subparsers(dest="command", required=True)

    p_demo = sub.add_parser("demo", help="Run baseline multi-turn maintenance dialogues")
    p_demo.set_defaults(handler=_run_demo)

    p_deg = sub.add_parser("degraded", help="Run degraded ACL/revoked/OOD adversarial scenarios")
    p_deg.set_defaults(handler=_run_degraded)

    p_ask = sub.add_parser("ask", help="Run single multi-turn maintenance query")
    p_ask.add_argument("--dialogue-id", default="CLI-Q1")
    p_ask.add_argument("--role", default="MAINT-MECH")
    p_ask.add_argument("--clearance", type=int, default=2)
    p_ask.add_argument("--as-of-utc", default="2026-08-10T09:00:00Z")
    p_ask.add_argument("--turn", action="append", required=True, help="Turn text (repeatable)")
    p_ask.set_defaults(handler=_run_ask)

    p_pub = sub.add_parser("publish-rev", help="Publish new ACL/workpack policy revision")
    p_pub.add_argument("--expected-version", type=int, required=True)
    p_pub.add_argument("--actor", default="rp-chief")
    p_pub.add_argument("--note", default="cli policy update")
    p_pub.add_argument("--overrides-json", default=None)
    p_pub.set_defaults(handler=_run_publish)

    p_aud = sub.add_parser("verify-audit", help="Inspect persisted SQLite WAL audit records")
    p_aud.add_argument("--limit", type=int, default=10)
    p_aud.add_argument("--config-hash", default=None)
    p_aud.set_defaults(handler=_run_verify_audit)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.handler(args))


if __name__ == "__main__":
    raise SystemExit(main())
