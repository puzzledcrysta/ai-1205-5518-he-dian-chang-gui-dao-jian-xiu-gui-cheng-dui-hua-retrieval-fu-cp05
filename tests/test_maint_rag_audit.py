"""Unit tests for maint_rag_audit module."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from nuclear_maint_rag.island_query_resolver.contracts import ResolvedMaintQuery
from nuclear_maint_rag.maint_rag_audit import MaintRagAuditService
from nuclear_maint_rag.nuke_doc_versioner.contracts import DocPolicySnapshot
from nuclear_maint_rag.radzone_acl_pruner.contracts import PrunedCorpusResult
from nuclear_maint_rag.reactor_hybrid_search.contracts import HybridSearchOutput
from nuclear_maint_rag.step_ground_verify.contracts import GroundedSpanCitation, GroundingVerdict
from nuclear_maint_rag.workpack_rev_filter.contracts import FilteredRevisionBatch


class TestMaintRagAudit(unittest.TestCase):
    def _dummy_snapshot(self, ver: int = 1, cfg_hash: str = "h-1") -> DocPolicySnapshot:
        return DocPolicySnapshot(
            version_id=ver,
            policy_id="NP-AUD",
            config_hash=cfg_hash,
            committed_by="test",
            committed_at_utc="2026-08-10T00:00:00Z",
            note="audit",
            acl_rules=(),
        )

    def _dummy_query(self) -> ResolvedMaintQuery:
        return ResolvedMaintQuery(
            dialogue_id="AUD-1",
            raw_last_turn="该阀间隙标准？",
            rewritten_query="CV-104B 该阀间隙标准？",
            resolved_equipment=("CV-104B",),
            coref_links={"该阀": "CV-104B"},
            plant_phase="COLD_SHUTDOWN",
            intent_category="TOLERANCE_CHECK",
            search_terms=("CV-104B", "间隙"),
        )

    def test_grounded_report_persisted_and_queried(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            svc = MaintRagAuditService(Path(tmpdir) / "audit.db")
            try:
                snap = self._dummy_snapshot(ver=2, cfg_hash="cfg-abc")
                acl = PrunedCorpusResult("cfg-abc", False, ("WP-1",), {"WP-2": "ACL_EXPLICIT_DENY:RCA-RED"}, {}, ())
                rev = FilteredRevisionBatch("cfg-abc", "2026-08-10T00:00:00Z", False, ("WP-1",), {"WP-OLD": "STATUS_REVOKED"}, ())
                srch = HybridSearchOutput("cfg-abc", False, (), 0.4)
                grd = GroundingVerdict(
                    False,
                    "GROUNDED",
                    0.82,
                    0.4,
                    citations=(GroundedSpanCitation("WP-1", 0, 12, "阀杆间隙±0.05mm", ("间隙",), 0.82),),
                )
                report, seq = svc.record_execution("MAINT-MECH", "2026-08-10T00:00:00Z", snap, self._dummy_query(), acl, rev, srch, grd)
                self.assertEqual(seq, 1)
                self.assertFalse(report.abstained)
                self.assertEqual(report.verdict_code, "GROUNDED")
                self.assertIn("WP-1@0:12", report.answer_summary)

                rows = svc.list_records(limit=10, config_hash="cfg-abc")
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["report_id"], report.report_id)
            finally:
                svc.close()

    def test_acl_all_blocked_sets_blocked_verdict(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            svc = MaintRagAuditService(Path(tmpdir) / "audit2.db")
            try:
                acl = PrunedCorpusResult("h-1", False, (), {"WP-R": "ACL_DENY_OVERRIDES_ALLOW:RCA-RED"}, {}, ("deny>allow",))
                rev = FilteredRevisionBatch("h-1", "2026-08-10T00:00:00Z", False, (), {}, ())
                srch = HybridSearchOutput("h-1", False, (), 1.0)
                grd = GroundingVerdict(True, "ABSTAIN_NO_CANDIDATES", 0.0, 1.0)
                report, _ = svc.record_execution("CONTRACTOR", "2026-08-10T00:00:00Z", self._dummy_snapshot(), self._dummy_query(), acl, rev, srch, grd)
                self.assertTrue(report.abstained)
                self.assertEqual(report.verdict_code, "ACL_ALL_BLOCKED")
                self.assertIn("已拦截", report.answer_summary)
            finally:
                svc.close()

    def test_no_active_workpack_sets_no_active_verdict(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            svc = MaintRagAuditService(Path(tmpdir) / "audit3.db")
            try:
                acl = PrunedCorpusResult("h-1", False, ("WP-OLD",), {}, {}, ())
                rev = FilteredRevisionBatch("h-1", "2026-08-10T00:00:00Z", False, (), {"WP-OLD": "STATUS_REVOKED"}, ())
                srch = HybridSearchOutput("h-1", False, (), 1.0)
                grd = GroundingVerdict(True, "ABSTAIN_NO_CANDIDATES", 0.0, 1.0)
                report, _ = svc.record_execution("MAINT-MECH", "2026-08-10T00:00:00Z", self._dummy_snapshot(), self._dummy_query(), acl, rev, srch, grd)
                self.assertTrue(report.abstained)
                self.assertEqual(report.verdict_code, "NO_ACTIVE_WORKPACK")
            finally:
                svc.close()

    def test_ood_abstention_verdict_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            svc = MaintRagAuditService(Path(tmpdir) / "audit4.db")
            try:
                acl = PrunedCorpusResult("h-1", False, ("WP-1",), {}, {}, ())
                rev = FilteredRevisionBatch("h-1", "2026-08-10T00:00:00Z", False, ("WP-1",), {}, ())
                srch = HybridSearchOutput("h-1", False, (), 0.99)
                grd = GroundingVerdict(True, "ABSTAIN_OOD", 0.12, 0.99)
                report, _ = svc.record_execution("MAINT-MECH", "2026-08-10T00:00:00Z", self._dummy_snapshot(), self._dummy_query(), acl, rev, srch, grd)
                self.assertTrue(report.abstained)
                self.assertEqual(report.verdict_code, "ABSTAIN_OOD")
                self.assertIn("拒识保护", report.answer_summary)
            finally:
                svc.close()

    def test_config_hash_filter_separates_epochs(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            svc = MaintRagAuditService(Path(tmpdir) / "audit5.db")
            try:
                acl = PrunedCorpusResult("h-a", False, (), {}, {}, ())
                rev = FilteredRevisionBatch("h-a", "2026-08-10T00:00:00Z", False, (), {}, ())
                srch = HybridSearchOutput("h-a", False, (), 1.0)
                grd = GroundingVerdict(True, "ABSTAIN_NO_CANDIDATES", 0.0, 1.0)
                svc.record_execution("MAINT-MECH", "2026-08-10T00:00:00Z", self._dummy_snapshot(1, "h-a"), self._dummy_query(), acl, rev, srch, grd)
                svc.record_execution("MAINT-MECH", "2026-08-10T00:00:00Z", self._dummy_snapshot(2, "h-b"), self._dummy_query(), acl, rev, srch, grd)
                self.assertEqual(len(svc.list_records(10, config_hash="h-a")), 1)
                self.assertEqual(len(svc.list_records(10, config_hash="h-b")), 1)
                self.assertEqual(len(svc.list_records(10)), 2)
            finally:
                svc.close()

    def test_serialization_roundtrip_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            svc = MaintRagAuditService(Path(tmpdir) / "audit6.db")
            try:
                acl = PrunedCorpusResult("h-1", True, ("WP-1",), {}, {}, ())
                rev = FilteredRevisionBatch("h-1", "2026-08-10T00:00:00Z", True, ("WP-1",), {}, ())
                srch = HybridSearchOutput("h-1", True, (), 0.5)
                grd = GroundingVerdict(True, "ABSTAIN_LOW_EVIDENCE", 0.15, 0.5)
                report, _ = svc.record_execution("MAINT-MECH", "2026-08-10T00:00:00Z", self._dummy_snapshot(), self._dummy_query(), acl, rev, srch, grd)
                d = MaintRagAuditService.serialize(report)
                self.assertTrue(d["cache_flags"]["acl_cache_hit"])
                self.assertEqual(d["resolved_equipment"], ["CV-104B"])
            finally:
                svc.close()


if __name__ == "__main__":
    unittest.main()
