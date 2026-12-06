"""Public service for nuclear document ACL/workpack versioning and cache propagation."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Any, Callable

from ..core.vault_sqlite import open_wal_db
from .contracts import DocPolicySnapshot, PublishDelta, VersionRecord
from .revision_ledger import (
    bootstrap_initial_epoch,
    commit_new_epoch,
    fetch_epoch_history,
    get_active_epoch,
    rollback_epoch,
)


class NukeDocVersionService:
    """Manages SQLite WAL versioned epochs and notifies downstream caches."""

    def __init__(
        self,
        db_path: str | Path,
        initial_policy: dict[str, Any],
        snapshot_path: str | Path | None = None,
    ) -> None:
        self._db_path = Path(db_path)
        self._snapshot_path = Path(snapshot_path) if snapshot_path else None
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection = open_wal_db(self._db_path)
        self._listeners: list[Callable[[DocPolicySnapshot], None]] = []
        bootstrap_initial_epoch(self._conn, initial_policy, self._snapshot_path)

    def register_invalidation_hook(self, hook: Callable[[DocPolicySnapshot], None]) -> None:
        """Register downstream module cache invalidation callback."""
        with self._lock:
            self._listeners.append(hook)

    def current_snapshot(self) -> DocPolicySnapshot:
        """Return currently active DocPolicySnapshot from SQLite WAL."""
        with self._lock:
            return get_active_epoch(self._conn)

    def publish_update(self, delta: PublishDelta) -> DocPolicySnapshot:
        """Merge delta over current active policy and commit with optimistic lock."""
        with self._lock:
            base = self.current_snapshot()
            merged_overrides = dict(base.workpack_overrides)
            if delta.workpack_overrides:
                for wp_id, patch in delta.workpack_overrides.items():
                    existing = dict(merged_overrides.get(wp_id, {}))
                    existing.update(patch)
                    merged_overrides[wp_id] = existing

            merged_hyper = dict(base.hyperparams)
            if delta.hyperparams:
                merged_hyper.update(delta.hyperparams)

            merged_aliases = dict(base.equipment_aliases)
            if delta.equipment_aliases:
                merged_aliases.update(delta.equipment_aliases)

            new_body = {
                "policy_id": base.policy_id,
                "acl_rules": delta.acl_rules if delta.acl_rules is not None else list(base.acl_rules),
                "workpack_overrides": merged_overrides,
                "equipment_aliases": merged_aliases,
                "hyperparams": merged_hyper,
            }
            updated = commit_new_epoch(
                self._conn,
                expected_version=delta.expected_version,
                new_body=new_body,
                committed_by=delta.committed_by,
                note=delta.note,
                snapshot_path=self._snapshot_path,
            )
            self._broadcast(updated)
            return updated

    def rollback(self, expected_version: int, target_version: int, actor: str) -> DocPolicySnapshot:
        """Roll back active policy pointer to target_version and notify subscribers."""
        with self._lock:
            restored = rollback_epoch(
                self._conn,
                expected_version=expected_version,
                target_version=target_version,
                actor=actor,
                snapshot_path=self._snapshot_path,
            )
            self._broadcast(restored)
            return restored

    def history(self) -> list[VersionRecord]:
        """Return version history ordered from newest to oldest."""
        with self._lock:
            return fetch_epoch_history(self._conn)

    def _broadcast(self, snapshot: DocPolicySnapshot) -> None:
        for hook in self._listeners:
            hook(snapshot)

    def close(self) -> None:
        """Close underlying SQLite connection."""
        self._conn.close()
