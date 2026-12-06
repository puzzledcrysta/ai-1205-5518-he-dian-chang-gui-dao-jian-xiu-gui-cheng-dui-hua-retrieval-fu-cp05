"""SQLite WAL policy revision ledger with optimistic locking and atomic snapshots."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..core.vault_sqlite import (
    NuclearDomainError,
    StaleRevisionError,
    atomic_write_json,
    canonical_sha256,
)
from .contracts import DocPolicySnapshot, VersionRecord

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS nuke_policy_epochs (
    version_id INTEGER PRIMARY KEY,
    policy_id TEXT NOT NULL,
    config_hash TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    committed_by TEXT NOT NULL,
    committed_at_utc TEXT NOT NULL,
    note TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS nuke_epoch_pointer (
    singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
    active_version_id INTEGER NOT NULL,
    active_config_hash TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL
);
"""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ensure_ledger_schema(conn: sqlite3.Connection) -> None:
    """Create policy epoch and pointer tables if absent."""
    conn.executescript(SCHEMA_SQL)


def _decode_snapshot(row: sqlite3.Row) -> DocPolicySnapshot:
    payload = json.loads(row["payload_json"])
    return DocPolicySnapshot(
        version_id=int(row["version_id"]),
        policy_id=str(row["policy_id"]),
        config_hash=str(row["config_hash"]),
        committed_by=str(row["committed_by"]),
        committed_at_utc=str(row["committed_at_utc"]),
        note=str(row["note"]),
        acl_rules=tuple(payload.get("acl_rules", ())),
        workpack_overrides=dict(payload.get("workpack_overrides", {})),
        hyperparams=dict(payload.get("hyperparams", {})),
        equipment_aliases=dict(payload.get("equipment_aliases", {})),
    )


def bootstrap_initial_epoch(
    conn: sqlite3.Connection,
    initial_payload: dict[str, Any],
    snapshot_path: Path | None = None,
) -> DocPolicySnapshot:
    """Idempotently initialize version 1 if the ledger has no epochs yet."""
    ensure_ledger_schema(conn)
    conn.execute("BEGIN IMMEDIATE")
    try:
        ptr = conn.execute(
            "SELECT active_version_id FROM nuke_epoch_pointer WHERE singleton_id = 1"
        ).fetchone()
        if ptr is not None:
            active_ver = int(ptr["active_version_id"])
            row = conn.execute(
                "SELECT * FROM nuke_policy_epochs WHERE version_id = ?",
                (active_ver,),
            ).fetchone()
            conn.execute("COMMIT")
            if row is None:
                raise NuclearDomainError("CORRUPT_POINTER", f"missing epoch {active_ver}")
            return _decode_snapshot(row)

        policy_id = str(initial_payload.get("policy_id", "NP-INIT"))
        canonical_body = {
            "policy_id": policy_id,
            "acl_rules": initial_payload.get("acl_rules", []),
            "workpack_overrides": initial_payload.get("workpack_overrides", {}),
            "equipment_aliases": initial_payload.get("equipment_aliases", {}),
            "hyperparams": {
                k: v
                for k, v in initial_payload.items()
                if k not in {"policy_id", "acl_rules", "workpack_overrides", "equipment_aliases"}
            },
        }
        digest = canonical_sha256(canonical_body)
        now_iso = _utc_now_iso()
        conn.execute(
            """
            INSERT INTO nuke_policy_epochs
                (version_id, policy_id, config_hash, payload_json, committed_by, committed_at_utc, note)
            VALUES (1, ?, ?, ?, 'system-bootstrap', ?, 'initial policy epoch')
            """,
            (policy_id, digest, json.dumps(canonical_body, ensure_ascii=False, sort_keys=True), now_iso),
        )
        conn.execute(
            """
            INSERT INTO nuke_epoch_pointer (singleton_id, active_version_id, active_config_hash, updated_at_utc)
            VALUES (1, 1, ?, ?)
            """,
            (digest, now_iso),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise

    snap = get_active_epoch(conn)
    if snapshot_path is not None:
        atomic_write_json(snapshot_path, _snapshot_to_dict(snap))
    return snap


def _snapshot_to_dict(snap: DocPolicySnapshot) -> dict[str, Any]:
    return {
        "version_id": snap.version_id,
        "policy_id": snap.policy_id,
        "config_hash": snap.config_hash,
        "committed_by": snap.committed_by,
        "committed_at_utc": snap.committed_at_utc,
        "note": snap.note,
        "acl_rules": list(snap.acl_rules),
        "workpack_overrides": snap.workpack_overrides,
        "hyperparams": snap.hyperparams,
        "equipment_aliases": snap.equipment_aliases,
    }


def get_active_epoch(conn: sqlite3.Connection) -> DocPolicySnapshot:
    """Load currently active policy epoch from SQLite WAL."""
    row = conn.execute(
        """
        SELECT e.*
        FROM nuke_epoch_pointer p
        JOIN nuke_policy_epochs e ON e.version_id = p.active_version_id
        WHERE p.singleton_id = 1
        """
    ).fetchone()
    if row is None:
        raise NuclearDomainError("LEDGER_UNINITIALIZED", "policy ledger has no active epoch")
    return _decode_snapshot(row)


def commit_new_epoch(
    conn: sqlite3.Connection,
    expected_version: int,
    new_body: dict[str, Any],
    committed_by: str,
    note: str,
    snapshot_path: Path | None = None,
) -> DocPolicySnapshot:
    """Commit a new policy revision using BEGIN IMMEDIATE optimistic lock."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        ptr = conn.execute(
            "SELECT active_version_id FROM nuke_epoch_pointer WHERE singleton_id = 1"
        ).fetchone()
        if ptr is None:
            raise NuclearDomainError("LEDGER_UNINITIALIZED", "cannot publish before bootstrap")
        current_ver = int(ptr["active_version_id"])
        if current_ver != expected_version:
            raise StaleRevisionError(expected_version=expected_version, actual_version=current_ver)

        max_row = conn.execute("SELECT COALESCE(MAX(version_id), 0) AS m FROM nuke_policy_epochs").fetchone()
        next_ver = int(max_row["m"]) + 1
        policy_id = str(new_body.get("policy_id", f"NP-R{next_ver}"))
        digest = canonical_sha256(new_body)
        now_iso = _utc_now_iso()

        conn.execute(
            """
            INSERT INTO nuke_policy_epochs
                (version_id, policy_id, config_hash, payload_json, committed_by, committed_at_utc, note)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (next_ver, policy_id, digest, json.dumps(new_body, ensure_ascii=False, sort_keys=True), committed_by, now_iso, note),
        )
        conn.execute(
            """
            UPDATE nuke_epoch_pointer
            SET active_version_id = ?, active_config_hash = ?, updated_at_utc = ?
            WHERE singleton_id = 1
            """,
            (next_ver, digest, now_iso),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise

    snap = get_active_epoch(conn)
    if snapshot_path is not None:
        atomic_write_json(snapshot_path, _snapshot_to_dict(snap))
    return snap


def rollback_epoch(
    conn: sqlite3.Connection,
    expected_version: int,
    target_version: int,
    actor: str,
    snapshot_path: Path | None = None,
) -> DocPolicySnapshot:
    """Switch active pointer back to an earlier committed epoch with optimistic lock."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        ptr = conn.execute(
            "SELECT active_version_id FROM nuke_epoch_pointer WHERE singleton_id = 1"
        ).fetchone()
        if ptr is None:
            raise NuclearDomainError("LEDGER_UNINITIALIZED", "ledger uninitialized")
        current_ver = int(ptr["active_version_id"])
        if current_ver != expected_version:
            raise StaleRevisionError(expected_version=expected_version, actual_version=current_ver)

        target_row = conn.execute(
            "SELECT * FROM nuke_policy_epochs WHERE version_id = ?",
            (target_version,),
        ).fetchone()
        if target_row is None:
            raise NuclearDomainError("EPOCH_NOT_FOUND", f"target version {target_version} does not exist")

        now_iso = _utc_now_iso()
        conn.execute(
            """
            UPDATE nuke_epoch_pointer
            SET active_version_id = ?, active_config_hash = ?, updated_at_utc = ?
            WHERE singleton_id = 1
            """,
            (target_version, str(target_row["config_hash"]), now_iso),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise

    snap = get_active_epoch(conn)
    if snapshot_path is not None:
        atomic_write_json(snapshot_path, _snapshot_to_dict(snap))
    return snap


def fetch_epoch_history(conn: sqlite3.Connection) -> list[VersionRecord]:
    """List all policy epochs ordered newest first with active indicator."""
    ptr = conn.execute(
        "SELECT active_version_id FROM nuke_epoch_pointer WHERE singleton_id = 1"
    ).fetchone()
    active_ver = int(ptr["active_version_id"]) if ptr else -1
    rows = conn.execute(
        "SELECT version_id, policy_id, config_hash, committed_by, committed_at_utc, note FROM nuke_policy_epochs ORDER BY version_id DESC"
    ).fetchall()
    return [
        VersionRecord(
            version_id=int(r["version_id"]),
            policy_id=str(r["policy_id"]),
            config_hash=str(r["config_hash"]),
            committed_by=str(r["committed_by"]),
            committed_at_utc=str(r["committed_at_utc"]),
            note=str(r["note"]),
            is_active=(int(r["version_id"]) == active_ver),
        )
        for r in rows
    ]
