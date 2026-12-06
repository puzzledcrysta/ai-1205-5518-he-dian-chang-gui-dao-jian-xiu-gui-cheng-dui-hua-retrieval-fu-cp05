"""Unit tests for workpack_rev_filter module."""

from __future__ import annotations

import unittest

from nuclear_maint_rag.core.vault_sqlite import IntervalOverlapError, NuclearDomainError
from nuclear_maint_rag.nuke_doc_versioner import DocPolicySnapshot
from nuclear_maint_rag.workpack_rev_filter import WorkpackRevFilterService


def _snap(cfg_hash: str, overrides: dict | None = None) -> DocPolicySnapshot:
    return DocPolicySnapshot(
        version_id=1,
        policy_id="NP-REV",
        config_hash=cfg_hash,
        committed_by="test",
        committed_at_utc="2026-08-10T00:00:00Z",
        note="rev test",
        acl_rules=(),
        workpack_overrides=overrides or {},
    )


class TestWorkpackRevFilter(unittest.TestCase):
    def test_half_open_utc_boundary_and_timezone_normalization(self) -> None:
        """[effective_from_utc, effective_until_utc) treats end instant as expired."""
        svc = WorkpackRevFilterService(_snap("h1"))
        chunks = [
            {
                "chunk_id": "WP-1",
                "workpack_family": "WP",
                "revision_num": 1,
                "status": "ACTIVE",
                # 2026-08-10T08:00:00+08:00 == 2026-08-10T00:00:00Z
                "effective_from_utc": "2026-08-10T08:00:00+08:00",
                "effective_until_utc": "2026-08-11T00:00:00Z",
            }
        ]
        # Exact start instant is included
        at_start = svc.filter_active(chunks, as_of_utc="2026-08-10T00:00:00Z")
        self.assertEqual(at_start.active_chunk_ids, ("WP-1",))

        # Exact end instant is excluded (half-open)
        at_end = svc.filter_active(chunks, as_of_utc="2026-08-11T00:00:00Z")
        self.assertEqual(at_end.active_chunk_ids, ())
        self.assertEqual(at_end.rejected_chunks["WP-1"], "WINDOW_EXPIRED")

    def test_overlapping_active_revisions_detected_and_resolved(self) -> None:
        """Overlapping active revisions in same family are flagged and highest rev wins."""
        svc = WorkpackRevFilterService(_snap("h2"))
        chunks = [
            {
                "chunk_id": "WP-R1",
                "workpack_family": "WP-MFP",
                "revision_num": 1,
                "status": "ACTIVE",
                "effective_from_utc": "2026-01-01T00:00:00Z",
                "effective_until_utc": "2026-12-01T00:00:00Z",
            },
            {
                "chunk_id": "WP-R2",
                "workpack_family": "WP-MFP",
                "revision_num": 2,
                "status": "ACTIVE",
                "effective_from_utc": "2026-06-01T00:00:00Z",
                "effective_until_utc": "2027-01-01T00:00:00Z",
            },
        ]
        batch = svc.filter_active(chunks, as_of_utc="2026-08-10T00:00:00Z", strict_overlap=False)
        self.assertEqual(len(batch.overlap_conflicts), 1)
        self.assertEqual(batch.active_chunk_ids, ("WP-R2",))
        self.assertEqual(batch.rejected_chunks["WP-R1"], "OVERLAP_YIELDED_TO_R2")

        with self.assertRaises(IntervalOverlapError):
            svc.filter_active(chunks, as_of_utc="2026-08-10T00:00:00Z", strict_overlap=True)

    def test_revoked_and_superseded_packs_always_rejected(self) -> None:
        svc = WorkpackRevFilterService(_snap("h3"))
        chunks = [
            {
                "chunk_id": "C-REV",
                "workpack_family": "F1",
                "revision_num": 1,
                "status": "REVOKED",
                "effective_from_utc": "2026-01-01T00:00:00Z",
                "effective_until_utc": "2027-01-01T00:00:00Z",
            },
            {
                "chunk_id": "C-SUP",
                "workpack_family": "F2",
                "revision_num": 1,
                "status": "SUPERSEDED",
                "effective_from_utc": "2026-01-01T00:00:00Z",
                "effective_until_utc": "2027-01-01T00:00:00Z",
            },
        ]
        res = svc.filter_active(chunks, as_of_utc="2026-06-01T00:00:00Z")
        self.assertEqual(res.active_chunk_ids, ())
        self.assertEqual(res.rejected_chunks["C-REV"], "STATUS_REVOKED")
        self.assertEqual(res.rejected_chunks["C-SUP"], "STATUS_SUPERSEDED")

    def test_not_yet_effective_rejected(self) -> None:
        svc = WorkpackRevFilterService(_snap("h4"))
        chunks = [
            {
                "chunk_id": "C-FUT",
                "workpack_family": "F3",
                "revision_num": 3,
                "status": "ACTIVE",
                "effective_from_utc": "2026-09-01T00:00:00Z",
                "effective_until_utc": "2027-09-01T00:00:00Z",
            }
        ]
        res = svc.filter_active(chunks, as_of_utc="2026-08-10T00:00:00Z")
        self.assertEqual(res.rejected_chunks["C-FUT"], "NOT_YET_EFFECTIVE")

    def test_cache_invalidation_when_override_revokes_pack(self) -> None:
        """Workpack override in new config_hash invalidates cached active status."""
        svc = WorkpackRevFilterService(_snap("h-v1"))
        chunks = [
            {
                "chunk_id": "C-10",
                "workpack_family": "F10",
                "revision_num": 1,
                "status": "ACTIVE",
                "effective_from_utc": "2026-01-01T00:00:00Z",
                "effective_until_utc": "2027-01-01T00:00:00Z",
            }
        ]
        r1 = svc.filter_active(chunks, as_of_utc="2026-08-10T00:00:00Z")
        r2 = svc.filter_active(chunks, as_of_utc="2026-08-10T00:00:00Z")
        self.assertFalse(r1.cache_hit)
        self.assertTrue(r2.cache_hit)
        self.assertEqual(r2.active_chunk_ids, ("C-10",))

        svc.on_policy_change(_snap("h-v2", overrides={"C-10": {"status": "REVOKED"}}))
        self.assertEqual(svc.invalidation_count, 1)
        r3 = svc.filter_active(chunks, as_of_utc="2026-08-10T00:00:00Z")
        self.assertFalse(r3.cache_hit)
        self.assertEqual(r3.active_chunk_ids, ())
        self.assertEqual(r3.rejected_chunks["C-10"], "STATUS_REVOKED")

    def test_naive_timestamp_without_timezone_rejected(self) -> None:
        svc = WorkpackRevFilterService(_snap("h5"))
        with self.assertRaises(NuclearDomainError):
            svc.filter_active([], as_of_utc="2026-08-10T00:00:00")


if __name__ == "__main__":
    unittest.main()
