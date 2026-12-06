"""Traceable maintenance report synthesizer and SQLite WAL audit persistence."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any

from ..core.vault_sqlite import canonical_sha256
from ..island_query_resolver.contracts import ResolvedMaintQuery
from ..nuke_doc_versioner.contracts import DocPolicySnapshot
from ..radzone_acl_pruner.contracts import PrunedCorpusResult
from ..reactor_hybrid_search.contracts import HybridSearchOutput
from ..step_ground_verify.contracts import GroundingVerdict
from ..workpack_rev_filter.contracts import FilteredRevisionBatch
from .contracts import CitationEntry, MaintRagReport

AUDIT_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS maint_rag_audit_log (
    audit_seq INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id TEXT NOT NULL,
    dialogue_id TEXT NOT NULL,
    role TEXT NOT NULL,
    as_of_utc TEXT NOT NULL,
    version_id INTEGER NOT NULL,
    config_hash TEXT NOT NULL,
    verdict_code TEXT NOT NULL,
    abstained INTEGER NOT NULL,
    calibrated_confidence REAL NOT NULL,
    report_json TEXT NOT NULL,
    created_at_utc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_config_hash ON maint_rag_audit_log(config_hash);
CREATE INDEX IF NOT EXISTS idx_audit_dialogue ON maint_rag_audit_log(dialogue_id);
"""


def ensure_audit_schema(conn: sqlite3.Connection) -> None:
    """Create audit log table and indexes in SQLite WAL database."""
    conn.executescript(AUDIT_SCHEMA_SQL)


def synthesize_answer_summary(
    resolved: ResolvedMaintQuery,
    acl_res: PrunedCorpusResult,
    rev_res: FilteredRevisionBatch,
    verdict: GroundingVerdict,
) -> str:
    """Compose factual, non-hallucinatory summary strictly from verified spans or refusal."""
    if not acl_res.permitted_chunk_ids:
        return (
            f"已拦截：角色在当前辐射区权限下无可访问作业包（被拦截 {len(acl_res.blocked_chunks)} 份）。"
        )
    if not rev_res.active_chunk_ids:
        return (
            f"无有效规程：权限内作业包均已作废/替代或不在UTC生效窗内（剔除 {len(rev_res.rejected_chunks)} 份）。"
        )
    if verdict.abstained or not verdict.citations:
        return (
            f"触发拒识保护（{verdict.decision_code}）：当前有效作业包证据不足或问题超出核电检修范围。"
        )
    eq_label = ",".join(resolved.resolved_equipment) if resolved.resolved_equipment else "未指明设备"
    snippets = [f"[{c.chunk_id}@{c.char_start}:{c.char_end}] {c.raw_excerpt}" for c in verdict.citations]
    return f"设备 {eq_label}（{resolved.plant_phase} / {resolved.intent_category}）现行生效规程：" + " | ".join(snippets)


def assemble_report(
    role: str,
    as_of_utc: str,
    snapshot: DocPolicySnapshot,
    resolved: ResolvedMaintQuery,
    acl_res: PrunedCorpusResult,
    rev_res: FilteredRevisionBatch,
    search_res: HybridSearchOutput,
    verdict: GroundingVerdict,
) -> MaintRagReport:
    """Assemble immutable MaintRagReport from all pipeline stage outputs."""
    citations = tuple(
        CitationEntry(
            chunk_id=c.chunk_id,
            char_start=c.char_start,
            char_end=c.char_end,
            raw_excerpt=c.raw_excerpt,
            calibrated_support=c.calibrated_support,
        )
        for c in verdict.citations
    )
    verdict_code = verdict.decision_code
    if not acl_res.permitted_chunk_ids:
        verdict_code = "ACL_ALL_BLOCKED"
    elif not rev_res.active_chunk_ids:
        verdict_code = "NO_ACTIVE_WORKPACK"

    summary = synthesize_answer_summary(resolved, acl_res, rev_res, verdict)
    report_seed = {
        "dialogue_id": resolved.dialogue_id,
        "role": role,
        "as_of_utc": rev_res.as_of_utc,
        "version_id": snapshot.version_id,
        "config_hash": snapshot.config_hash,
        "rewritten_query": resolved.rewritten_query,
        "verdict_code": verdict_code,
    }
    report_id = "RPT-" + canonical_sha256(report_seed)[:12].upper()

    return MaintRagReport(
        report_id=report_id,
        dialogue_id=resolved.dialogue_id,
        role=role,
        as_of_utc=rev_res.as_of_utc,
        version_id=snapshot.version_id,
        config_hash=snapshot.config_hash,
        rewritten_query=resolved.rewritten_query,
        resolved_equipment=resolved.resolved_equipment,
        plant_phase=resolved.plant_phase,
        intent_category=resolved.intent_category,
        acl_permitted_count=len(acl_res.permitted_chunk_ids),
        acl_blocked=dict(acl_res.blocked_chunks),
        acl_conflict_notes=acl_res.conflict_reports,
        rev_active_count=len(rev_res.active_chunk_ids),
        rev_rejected=dict(rev_res.rejected_chunks),
        verdict_code=verdict_code,
        abstained=verdict.abstained or (not acl_res.permitted_chunk_ids) or (not rev_res.active_chunk_ids),
        calibrated_confidence=verdict.calibrated_top_prob,
        answer_summary=summary,
        citations=citations,
        cache_flags={
            "acl_cache_hit": acl_res.cache_hit,
            "rev_cache_hit": rev_res.cache_hit,
            "search_cache_hit": search_res.cache_hit,
        },
    )


def report_to_dict(report: MaintRagReport) -> dict[str, Any]:
    """Convert MaintRagReport dataclass into JSON-serializable dict."""
    return {
        "report_id": report.report_id,
        "dialogue_id": report.dialogue_id,
        "role": report.role,
        "as_of_utc": report.as_of_utc,
        "version_id": report.version_id,
        "config_hash": report.config_hash,
        "rewritten_query": report.rewritten_query,
        "resolved_equipment": list(report.resolved_equipment),
        "plant_phase": report.plant_phase,
        "intent_category": report.intent_category,
        "acl_permitted_count": report.acl_permitted_count,
        "acl_blocked": report.acl_blocked,
        "acl_conflict_notes": list(report.acl_conflict_notes),
        "rev_active_count": report.rev_active_count,
        "rev_rejected": report.rev_rejected,
        "verdict_code": report.verdict_code,
        "abstained": report.abstained,
        "calibrated_confidence": report.calibrated_confidence,
        "answer_summary": report.answer_summary,
        "citations": [
            {
                "chunk_id": c.chunk_id,
                "char_start": c.char_start,
                "char_end": c.char_end,
                "raw_excerpt": c.raw_excerpt,
                "calibrated_support": c.calibrated_support,
            }
            for c in report.citations
        ],
        "cache_flags": report.cache_flags,
    }


def persist_audit_record(conn: sqlite3.Connection, report: MaintRagReport) -> int:
    """Persist report into SQLite WAL audit table and return audit_seq."""
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload_str = json.dumps(report_to_dict(report), ensure_ascii=False, sort_keys=True)
    conn.execute("BEGIN IMMEDIATE")
    try:
        cur = conn.execute(
            """
            INSERT INTO maint_rag_audit_log (
                report_id, dialogue_id, role, as_of_utc, version_id, config_hash,
                verdict_code, abstained, calibrated_confidence, report_json, created_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                report.report_id,
                report.dialogue_id,
                report.role,
                report.as_of_utc,
                report.version_id,
                report.config_hash,
                report.verdict_code,
                1 if report.abstained else 0,
                report.calibrated_confidence,
                payload_str,
                now_iso,
            ),
        )
        conn.execute("COMMIT")
        return int(cur.lastrowid or 0)
    except Exception:
        conn.execute("ROLLBACK")
        raise


def query_audit_records(
    conn: sqlite3.Connection,
    limit: int = 20,
    config_hash: str | None = None,
) -> list[dict[str, Any]]:
    """Query persisted audit records newest-first, optionally filtered by config_hash."""
    if config_hash:
        rows = conn.execute(
            "SELECT audit_seq, report_json, created_at_utc FROM maint_rag_audit_log WHERE config_hash = ? ORDER BY audit_seq DESC LIMIT ?",
            (config_hash, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT audit_seq, report_json, created_at_utc FROM maint_rag_audit_log ORDER BY audit_seq DESC LIMIT ?",
            (limit,),
        ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        item = json.loads(row["report_json"])
        item["audit_seq"] = int(row["audit_seq"])
        item["created_at_utc"] = str(row["created_at_utc"])
        out.append(item)
    return out
