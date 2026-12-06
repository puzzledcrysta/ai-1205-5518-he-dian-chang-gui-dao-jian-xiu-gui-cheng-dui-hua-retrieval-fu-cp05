"""Tests for system-arbitrated answer scope, phase guard, and versioned alias replay."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from nuclear_maint_rag import AnswerScope, build_pipeline, is_phase_compatible
from nuclear_maint_rag.nuke_doc_versioner import PublishDelta


def _run(pipe, dialogue_id, turns, role="OUTAGE-SUPV", clearance=3, as_of="2026-08-10T09:00:00Z"):
    return pipe.answer_dialogue(
        dialogue_id=dialogue_id,
        turns=turns,
        role=role,
        clearance_level=clearance,
        as_of_utc=as_of,
    )


class TestAnswerScopeArbiter(unittest.TestCase):
    def test_full_power_query_never_surfaces_cold_shutdown_disassembly(self) -> None:
        """POWER_OPS query must not retrieve COLD_SHUTDOWN disassembly workpacks."""
        with tempfile.TemporaryDirectory() as tmpdir:
            pipe = build_pipeline(Path(tmpdir) / "phase.db")
            try:
                report, _ = _run(
                    pipe,
                    "PHASE-1",
                    ["满功率运行中主调节阀CV-104B解体检查步骤是什么？"],
                    as_of="2026-08-10T09:00:00Z",
                )
                self.assertTrue(report.abstained)
                self.assertEqual(report.verdict_code, "SCOPE_TARGET_UNAVAILABLE")
                self.assertEqual(report.answer_scope, AnswerScope.SYSTEM_SAFETY_ONLY)
                self.assertEqual(report.scope_reason, "TARGET_PHASE_INCOMPATIBLE")
                self.assertEqual(report.citations, ())
                self.assertIn("WP-CV104B-R3-01", report.phase_excluded)
                self.assertIn("WP-CV104B-R3-02", report.phase_excluded)
                self.assertIn("PHASE_GUARD", report.phase_excluded["WP-CV104B-R3-01"])
                self.assertEqual(report.effective_basis["plant_phase"], "POWER_OPS")
                self.assertNotIn("WP-CV104B-R3-01", report.effective_basis["retrieval_chunk_ids"])
            finally:
                pipe.close()

    def test_phase_compatibility_matrix(self) -> None:
        self.assertTrue(is_phase_compatible("REFUEL_OUTAGE", "COLD_SHUTDOWN"))
        self.assertTrue(is_phase_compatible("COLD_SHUTDOWN", "REFUEL_OUTAGE"))
        self.assertFalse(is_phase_compatible("POWER_OPS", "COLD_SHUTDOWN"))
        self.assertFalse(is_phase_compatible("COLD_SHUTDOWN", "POWER_OPS"))
        self.assertTrue(is_phase_compatible("POWER_OPS", "POWER_OPS"))

    def test_target_evidence_isolates_related_devices(self) -> None:
        """A resolvable target only retrieves its own workpacks, not related devices."""
        with tempfile.TemporaryDirectory() as tmpdir:
            pipe = build_pipeline(Path(tmpdir) / "scope-ok.db")
            try:
                report, _ = _run(
                    pipe,
                    "SCOPE-OK",
                    ["冷停堆检修期间主调节阀CV-104B需要解体检修。", "该阀阀杆密封间隙标准是多少？"],
                )
                self.assertFalse(report.abstained)
                self.assertEqual(report.answer_scope, AnswerScope.TARGET_DEVICE)
                self.assertEqual(report.scope_reason, "TARGET_EVIDENCE_AVAILABLE")
                cited = {c.chunk_id for c in report.citations}
                self.assertIn("WP-CV104B-R3-01", cited)
                self.assertTrue(all(cid.startswith("WP-CV104B") for cid in cited))
                suppressed = report.effective_basis["suppressed_related_chunk_ids"]
                self.assertIn("WP-MFP02-R2-01", suppressed)
            finally:
                pipe.close()

    def test_revoked_target_yields_isolated_same_system_safety_notice(self) -> None:
        """Revoked target: no cross-device work steps, but same-system safety notice survives."""
        workpacks = [
            {
                "chunk_id": "WP-RCV209-R4-01",
                "workpack_family": "WP-RCV209",
                "revision_num": 4,
                "status": "ACTIVE",
                "effective_from_utc": "2026-04-01T00:00:00Z",
                "effective_until_utc": "2027-04-01T00:00:00Z",
                "rad_zone": "RCA-RED",
                "equipment_code": "RCV-209",
                "phase": "REFUEL_OUTAGE",
                "title": "红区疏水阀RCV-209吊装规程",
                "body": "【红区受控】进入RCA-RED前须经RP-L3签批ALARA作业许可，单人单次停留≤12分钟。",
            },
            {
                "chunk_id": "WP-RCV210-R1-01",
                "workpack_family": "WP-RCV210",
                "revision_num": 1,
                "status": "ACTIVE",
                "effective_from_utc": "2026-01-01T00:00:00Z",
                "effective_until_utc": "2027-01-01T00:00:00Z",
                "rad_zone": "RCA-RED",
                "equipment_code": "RCV-210",
                "phase": "REFUEL_OUTAGE",
                "title": "RCV-210疏水隔离规程",
                "body": "① 进入红区前确认环境剂量率<50μSv/h并佩戴个人剂量计；② 完成隔离挂牌上锁。",
            },
            {
                "chunk_id": "WP-CV104B-R3-01",
                "workpack_family": "WP-CV104B",
                "revision_num": 3,
                "status": "ACTIVE",
                "effective_from_utc": "2026-06-01T00:00:00Z",
                "effective_until_utc": "2027-06-01T00:00:00Z",
                "rad_zone": "CONV-TURB",
                "equipment_code": "CV-104B",
                "phase": "COLD_SHUTDOWN",
                "title": "主调节阀CV-104B解体检修",
                "body": "① 确认隔离边界挂牌上锁；② 阀杆密封填料间隙±0.05mm。",
            },
        ]
        policy = json.loads(Path("configs/nuclear_rag_policy.json").read_text(encoding="utf-8"))
        policy["equipment_systems"].update(
            {"RCV-209": "MS-RADWASTE", "RCV-210": "MS-RADWASTE"}
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            wp_path = Path(tmpdir) / "workpacks.json"
            pol_path = Path(tmpdir) / "policy.json"
            wp_path.write_text(json.dumps(workpacks, ensure_ascii=False), encoding="utf-8")
            pol_path.write_text(json.dumps(policy, ensure_ascii=False), encoding="utf-8")
            pipe = build_pipeline(
                Path(tmpdir) / "scope-rev.db", policy_path=pol_path, workpacks_path=wp_path
            )
            try:
                pipe.publish_policy(
                    PublishDelta(
                        expected_version=1,
                        committed_by="rp-chief",
                        note="revoke RCV-209 pending bulletin",
                        workpack_overrides={"WP-RCV209-R4-01": {"status": "REVOKED"}},
                    )
                )
                report, _ = _run(
                    pipe,
                    "SCOPE-REV",
                    ["换料大修需核查一回路疏水阀RCV-209吊装。", "该阀吊装停留时间和剂量限值是多少？"],
                    role="OUTAGE-SUPV",
                    clearance=3,
                )
                self.assertTrue(report.abstained)
                self.assertEqual(report.answer_scope, AnswerScope.SYSTEM_SAFETY_ONLY)
                self.assertEqual(report.scope_reason, "TARGET_WORKPACK_REVOKED")
                self.assertEqual(report.citations, ())
                self.assertNotIn("WP-CV104B-R3-01", report.effective_basis["retrieval_chunk_ids"])
                self.assertEqual(len(report.safety_notices), 1)
                notice = report.safety_notices[0]
                self.assertEqual(notice.chunk_id, "WP-RCV210-R1-01")
                self.assertEqual(notice.relation, "SAME_EQUIPMENT_SYSTEM")
                self.assertIn("剂量率", notice.raw_excerpt)
                self.assertIn("同系统安全提示", report.answer_summary)
                self.assertEqual(report.citations, ())
                self.assertNotIn("WP-RCV210-R1-01", [c.chunk_id for c in report.citations])
            finally:
                pipe.close()

    def test_acl_blocked_target_never_leaks_restricted_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            pipe = build_pipeline(Path(tmpdir) / "scope-acl.db")
            try:
                report, _ = pipe.answer_dialogue(
                    dialogue_id="SCOPE-ACL",
                    turns=["红区高辐照疏水阀RCV-209停留时间上限？"],
                    role="CONTRACTOR",
                    clearance_level=1,
                    as_of_utc="2026-08-10T11:00:00Z",
                    extra_acl_rules=[
                        {"rule_id": "TMP-ALLOW", "effect": "ALLOW", "role": "CONTRACTOR", "zone": "RCA-RED"}
                    ],
                )
                self.assertEqual(report.answer_scope, AnswerScope.SYSTEM_SAFETY_ONLY)
                self.assertEqual(report.scope_reason, "TARGET_ACL_BLOCKED")
                self.assertEqual(report.safety_notices, ())
                self.assertEqual(report.citations, ())
                self.assertIn("WP-RCV209-R4-01", report.acl_blocked)
            finally:
                pipe.close()

    def test_hot_alias_publish_and_replay_idempotent(self) -> None:
        """Hot-published alias resolves immediately; replay yields identical report_id."""
        with tempfile.TemporaryDirectory() as tmpdir:
            pipe = build_pipeline(Path(tmpdir) / "alias.db")
            try:
                snap = pipe.publish_policy(
                    PublishDelta(
                        expected_version=1,
                        committed_by="rp-chief",
                        note="add alias for backup regulating valve",
                        equipment_aliases={"备用调阀": "CV-104B"},
                    )
                )
                self.assertEqual(pipe.query_resolver.invalidation_count, 1)
                self.assertEqual(snap.version_id, 2)

                r1, seq1 = _run(pipe, "ALIAS-1", ["备用调阀阀杆密封间隙标准是多少？"])
                self.assertEqual(r1.resolved_equipment, ("CV-104B",))
                self.assertEqual(r1.answer_scope, AnswerScope.TARGET_DEVICE)
                self.assertGreaterEqual(seq1, 1)
                self.assertEqual(r1.version_id, 2)
                self.assertEqual(r1.effective_basis["alias_count"], 12)

                r2, seq2 = _run(pipe, "ALIAS-1", ["备用调阀阀杆密封间隙标准是多少？"])
                self.assertNotEqual(seq1, seq2)
                self.assertEqual(r1.report_id, r2.report_id)
                self.assertEqual(r1.answer_summary, r2.answer_summary)
                self.assertEqual(r1.citations, r2.citations)
                self.assertTrue(r2.cache_flags["acl_cache_hit"])
                self.assertTrue(r2.cache_flags["rev_cache_hit"])
                self.assertTrue(r2.cache_flags["search_cache_hit"])
                # Effective basis is traceable per answer: version, config hash, alias fingerprint.
                self.assertEqual(r2.effective_basis["version_id"], 2)
                self.assertEqual(r2.effective_basis["config_hash"], snap.config_hash)
                self.assertEqual(
                    r2.effective_basis["alias_fingerprint"],
                    pipe.query_resolver.alias_fingerprint,
                )
            finally:
                pipe.close()

    def test_hot_alias_survives_pipeline_restart(self) -> None:
        """Persisted epoch aliases are reloaded when a new pipeline opens the DB."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "alias-restart.db"
            p1 = build_pipeline(db_path)
            p1.publish_policy(
                PublishDelta(
                    expected_version=1,
                    committed_by="rp-chief",
                    note="alias",
                    equipment_aliases={"备用调阀": "CV-104B"},
                )
            )
            p1.close()

            p2 = build_pipeline(db_path)
            try:
                r, _ = _run(p2, "ALIAS-RESTART", ["备用调阀阀杆密封间隙标准是多少？"])
                self.assertEqual(r.effective_basis["version_id"], 2)
                self.assertEqual(r.resolved_equipment, ("CV-104B",))
                self.assertEqual(r.effective_basis["alias_count"], 12)
            finally:
                p2.close()

    def test_rollback_restores_alias_behavior(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            pipe = build_pipeline(Path(tmpdir) / "alias-rb.db")
            try:
                pipe.publish_policy(
                    PublishDelta(
                        expected_version=1,
                        committed_by="rp-chief",
                        note="alias",
                        equipment_aliases={"备用调阀": "CV-104B"},
                    )
                )
                pipe.rollback_policy(expected_version=2, target_version=1, actor="rp-chief")
                r, _ = _run(pipe, "ALIAS-RB", ["备用调阀阀杆密封间隙标准是多少？"])
                self.assertNotIn("CV-104B", r.resolved_equipment)
                self.assertEqual(r.version_id, 1)
                self.assertEqual(r.effective_basis["alias_count"], 11)
            finally:
                pipe.close()


if __name__ == "__main__":
    unittest.main()
