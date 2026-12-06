"""Traceable maintenance report synthesizer and SQLite WAL audit persistence."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any

from ..core.vault_sqlite import canonical_sha256
from ..answer_scope_arbiter.contracts import AnswerScope, SafetyNotice, ScopeDecision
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
    scope: ScopeDecision | None = None,
) -> str:
    """Compose factual, non-hallucinatory summary strictly from verified spans or refusal."""
    if scope is not None and scope.answer_scope == AnswerScope.SYSTEM_SAFETY_ONLY and scope.safety_notices:
        notice_text = " | ".join(
            f"【同系统安全提示·非作业步骤】[{n.chunk_id}@{n.char_start}:{n.char_end}] "
            f"{n.equipment_code}({n.rad_zone}) {n.raw_excerpt}"
            for n in scope.safety_notices
        )
        return (
            f"目标设备 {scope.key_equipment} 无可用现行作业包（{scope.reason_code}），"
            f"本单不以其他设备作业包替代作答；仅提供同系统安全提示：" + notice_text
        )
    if scope is not None and scope.answer_scope == AnswerScope.SYSTEM_SAFETY_ONLY:
        return (
            f"目标设备 {scope.key_equipment} 无可用现行作业包（{scope.reason_code}），"
            f"本单不以其他设备作业包替代作答，且当前无可用同系统安全提示。"
        )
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


def _scope_reason_code(scope: ScopeDecision | None) -> str:
    return scope.reason_code if scope is not None else "UNSCOPED"


def _build_effective_basis(
    as_of_utc: str,
    snapshot: DocPolicySnapshot,
    resolved: ResolvedMaintQuery,
    acl_res: PrunedCorpusResult,
    rev_res: FilteredRevisionBatch,
    scope: ScopeDecision | None,
    phase_excluded: dict[str, str],
    alias_fingerprint: str,
    alias_count: int,
) -> dict[str, Any]:
    """Record the effective evidence actually applied for this single answer."""
    return {
        "as_of_utc": rev_res.as_of_utc,
        "version_id": snapshot.version_id,
        "policy_id": snapshot.policy_id,
        "config_hash": snapshot.config_hash,
        "committed_by": snapshot.committed_by,
        "committed_at_utc": snapshot.committed_at_utc,
        "policy_note": snapshot.note,
        "alias_fingerprint": alias_fingerprint,
        "alias_count": alias_count,
        "plant_phase": resolved.plant_phase,
        "phase_guard_excluded": dict(phase_excluded),
        "answer_scope": scope.answer_scope if scope is not None else AnswerScope.UNSCOPED,
        "scope_reason": _scope_reason_code(scope),
        "scope_rationale": scope.rationale if scope is not None else "",
        "retrieval_chunk_ids": list(scope.retrieval_chunk_ids) if scope is not None else [],
        "suppressed_related_chunk_ids": list(scope.suppressed_related_chunk_ids) if scope is not None else [],
        "safety_notice_chunk_ids": [n.chunk_id for n in scope.safety_notices] if scope is not None else [],
        "acl_permitted_chunk_ids": list(acl_res.permitted_chunk_ids),
        "acl_blocked_chunks": dict(acl_res.blocked_chunks),
        "acl_conflict_reports": list(acl_res.conflict_reports),
        "rev_active_chunk_ids": list(rev_res.active_chunk_ids),
        "rev_rejected_chunks": dict(rev_res.rejected_chunks),
        "overlap_conflicts": [
            f"{o.workpack_family}:R{o.rev_low}~R{o.rev_high}[{o.overlap_start_utc},{o.overlap_end_utc})"
            for o in rev_res.overlap_conflicts
        ],
    }


def assemble_report(
    role: str,
    as_of_utc: str,
    snapshot: DocPolicySnapshot,
    resolved: ResolvedMaintQuery,
    acl_res: PrunedCorpusResult,
    rev_res: FilteredRevisionBatch,
    search_res: HybridSearchOutput,
    verdict: GroundingVerdict,
    scope: ScopeDecision | None = None,
    phase_excluded: dict[str, str] | None = None,
    alias_fingerprint: str = "",
    alias_count: int = 0,
) -> MaintRagReport:
    """Assemble immutable MaintRagReport from all pipeline stage outputs."""
    phase_excluded = dict(phase_excluded or {})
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
    elif scope is not None and scope.answer_scope == AnswerScope.SYSTEM_SAFETY_ONLY:
        verdict_code = "SCOPE_TARGET_UNAVAILABLE"

    summary = synthesize_answer_summary(resolved, acl_res, rev_res, verdict, scope=scope)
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

    effective_basis = _build_effective_basis(
        as_of_utc=as_of_utc,
        snapshot=snapshot,
        resolved=resolved,
        acl_res=acl_res,
        rev_res=rev_res,
        scope=scope,
        phase_excluded=phase_excluded,
        alias_fingerprint=alias_fingerprint,
        alias_count=alias_count,
    )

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
        answer_scope=scope.answer_scope if scope is not None else AnswerScope.UNSCOPED,
        scope_reason=_scope_reason_code(scope),
        scope_rationale=scope.rationale if scope is not None else "",
        phase_excluded=phase_excluded,
        safety_notices=scope.safety_notices if scope is not None else (),
        effective_basis=effective_basis,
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
        "answer_scope": report.answer_scope,
        "scope_reason": report.scope_reason,
        "scope_rationale": report.scope_rationale,
        "phase_excluded": report.phase_excluded,
        "safety_notices": [
            {
                "chunk_id": n.chunk_id,
                "equipment_code": n.equipment_code,
                "rad_zone": n.rad_zone,
                "relation": n.relation,
                "char_start": n.char_start,
                "char_end": n.char_end,
                "raw_excerpt": n.raw_excerpt,
                "matched_terms": list(n.matched_terms),
            }
            for n in report.safety_notices
        ],
        "effective_basis": report.effective_basis,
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
