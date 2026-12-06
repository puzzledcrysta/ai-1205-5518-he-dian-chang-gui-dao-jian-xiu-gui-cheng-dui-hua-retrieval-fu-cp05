"""Service facade for nuclear maintenance RAG report synthesis and audit persistence."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Any

from ..core.vault_sqlite import open_wal_db
from ..answer_scope_arbiter.contracts import ScopeDecision
from ..island_query_resolver.contracts import ResolvedMaintQuery
from ..nuke_doc_versioner.contracts import DocPolicySnapshot
from ..radzone_acl_pruner.contracts import PrunedCorpusResult
from ..reactor_hybrid_search.contracts import HybridSearchOutput
from ..step_ground_verify.contracts import GroundingVerdict
from ..workpack_rev_filter.contracts import FilteredRevisionBatch
from .contracts import MaintRagReport
from .report_builder import (
    assemble_report,
    ensure_audit_schema,
    persist_audit_record,
    query_audit_records,
    report_to_dict,
)


class MaintRagAuditService:
    """Builds and archives traceable nuclear maintenance RAG reports in SQLite WAL."""

    def __init__(self, db_path: str | Path) -> None:
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection = open_wal_db(db_path)
        ensure_audit_schema(self._conn)

    def record_execution(
        self,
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
    ) -> tuple[MaintRagReport, int]:
        """Assemble and persist a full RAG report into the audit ledger."""
        report = assemble_report(
            role=role,
            as_of_utc=as_of_utc,
            snapshot=snapshot,
            resolved=resolved,
            acl_res=acl_res,
            rev_res=rev_res,
            search_res=search_res,
            verdict=verdict,
            scope=scope,
            phase_excluded=phase_excluded,
            alias_fingerprint=alias_fingerprint,
            alias_count=alias_count,
        )
        with self._lock:
            seq = persist_audit_record(self._conn, report)
        return report, seq

    def list_records(self, limit: int = 20, config_hash: str | None = None) -> list[dict[str, Any]]:
        """Retrieve historical audit records ordered newest-first."""
        with self._lock:
            return query_audit_records(self._conn, limit=limit, config_hash=config_hash)

    @staticmethod
    def serialize(report: MaintRagReport) -> dict[str, Any]:
        """Serialize a MaintRagReport dataclass into JSON-ready dictionary."""
        return report_to_dict(report)

    def close(self) -> None:
        """Close underlying SQLite connection."""
        self._conn.close()
