"""Unit tests for nuke_doc_versioner module."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from nuclear_maint_rag.core.vault_sqlite import NuclearDomainError, StaleRevisionError
from nuclear_maint_rag.nuke_doc_versioner import NukeDocVersionService, PublishDelta


class TestNukeDocVersioner(unittest.TestCase):
    def _initial_policy(self) -> dict:
        return {
            "policy_id": "NP-VER-TEST",
            "rrf_k": 45,
            "acl_rules": [
                {"rule_id": "ACL-1", "effect": "ALLOW", "role": "MAINT-MECH", "zone": "CONV-TURB", "clearance_min": 1}
            ],
        }

    def test_optimistic_lock_rejects_stale_expected_version(self) -> None:
        """Stale writer with outdated expected_version must raise StaleRevisionError."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "ledger.db"
            snap_path = Path(tmpdir) / "snapshot.json"
            svc = NukeDocVersionService(db_path, self._initial_policy(), snapshot_path=snap_path)
            try:
                v2 = svc.publish_update(
                    PublishDelta(expected_version=1, committed_by="alice", note="v2 update", hyperparams={"rrf_k": 30})
                )
                self.assertEqual(v2.version_id, 2)
                with self.assertRaises(StaleRevisionError) as ctx:
                    svc.publish_update(
                        PublishDelta(expected_version=1, committed_by="bob-stale", note="stale overwrite")
                    )
                self.assertEqual(ctx.exception.expected_version, 1)
                self.assertEqual(ctx.exception.actual_version, 2)
                self.assertEqual(svc.current_snapshot().version_id, 2)
            finally:
                svc.close()

    def test_atomic_snapshot_written_and_wal_mode_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "wal.db"
            snap_path = Path(tmpdir) / "snap.json"
            svc = NukeDocVersionService(db_path, self._initial_policy(), snapshot_path=snap_path)
            try:
                mode = svc._conn.execute("PRAGMA journal_mode").fetchone()[0]
                self.assertEqual(mode.lower(), "wal")
                self.assertTrue(snap_path.is_file())
                data = json.loads(snap_path.read_text(encoding="utf-8"))
                self.assertEqual(data["version_id"], 1)
                self.assertEqual(data["config_hash"], svc.current_snapshot().config_hash)
            finally:
                svc.close()

    def test_invalidation_hook_broadcasts_new_config_hash(self) -> None:
        """Publishing new policy broadcasts distinct config_hash to downstream subscribers."""
        with tempfile.TemporaryDirectory() as tmpdir:
            svc = NukeDocVersionService(Path(tmpdir) / "hooks.db", self._initial_policy())
            try:
                seen_hashes: list[str] = []
                svc.register_invalidation_hook(lambda snap: seen_hashes.append(snap.config_hash))
                v1_hash = svc.current_snapshot().config_hash
                v2 = svc.publish_update(
                    PublishDelta(
                        expected_version=1,
                        committed_by="rp-lead",
                        note="revoke WP-X",
                        workpack_overrides={"WP-X": {"status": "REVOKED"}},
                    )
                )
                self.assertEqual(len(seen_hashes), 1)
                self.assertNotEqual(v1_hash, v2.config_hash)
                self.assertEqual(seen_hashes[0], v2.config_hash)
            finally:
                svc.close()

    def test_rollback_restores_prior_config_hash_and_notifies(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            svc = NukeDocVersionService(Path(tmpdir) / "rb.db", self._initial_policy())
            try:
                h1 = svc.current_snapshot().config_hash
                svc.publish_update(PublishDelta(expected_version=1, committed_by="op", note="bump", hyperparams={"rrf_k": 20}))
                self.assertEqual(svc.current_snapshot().version_id, 2)
                restored = svc.rollback(expected_version=2, target_version=1, actor="op")
                self.assertEqual(restored.version_id, 1)
                self.assertEqual(restored.config_hash, h1)
            finally:
                svc.close()

    def test_rollback_unknown_epoch_raises_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            svc = NukeDocVersionService(Path(tmpdir) / "err.db", self._initial_policy())
            try:
                with self.assertRaises(NuclearDomainError):
                    svc.rollback(expected_version=1, target_version=99, actor="op")
            finally:
                svc.close()

    def test_bootstrap_is_idempotent_across_reopen(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "reopen.db"
            s1 = NukeDocVersionService(db_path, self._initial_policy())
            s1.publish_update(PublishDelta(expected_version=1, committed_by="op", note="v2", hyperparams={"rrf_k": 15}))
            h2 = s1.current_snapshot().config_hash
            s1.close()

            s2 = NukeDocVersionService(db_path, self._initial_policy())
            try:
                self.assertEqual(s2.current_snapshot().version_id, 2)
                self.assertEqual(s2.current_snapshot().config_hash, h2)
                self.assertEqual(len(s2.history()), 2)
            finally:
                s2.close()


if __name__ == "__main__":
    unittest.main()
