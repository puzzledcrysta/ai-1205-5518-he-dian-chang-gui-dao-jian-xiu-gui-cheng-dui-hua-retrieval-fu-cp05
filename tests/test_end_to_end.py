"""End-to-end tests covering full pipeline, cross-module WAL state propagation, CLI, and HTTP server."""

from __future__ import annotations

import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from nuclear_maint_rag import build_pipeline
from nuclear_maint_rag.cli import main as cli_main
from nuclear_maint_rag.nuke_doc_versioner import PublishDelta
from nuclear_maint_rag.server import create_http_server


class TestEndToEndNuclearRag(unittest.TestCase):
    def test_full_pipeline_excludes_revoked_and_grounds_active_citation(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            pipe = build_pipeline(Path(tmpdir) / "e2e.db")
            try:
                report, seq = pipe.answer_dialogue(
                    dialogue_id="E2E-1",
                    turns=[
                        "换料大修需要核查主给水泵MFP-02的推力瓦。",
                        "它现行版本的轴向窜动公差和剂量率要求是多少？",
                    ],
                    role="OUTAGE-SUPV",
                    clearance_level=3,
                    as_of_utc="2026-08-10T10:00:00Z",
                )
                self.assertGreaterEqual(seq, 1)
                self.assertFalse(report.abstained)
                self.assertIn("WP-MFP02-R1-01", report.rev_rejected)
                self.assertEqual(report.rev_rejected["WP-MFP02-R1-01"], "STATUS_REVOKED")
                cited_ids = [c.chunk_id for c in report.citations]
                self.assertIn("WP-MFP02-R2-01", cited_ids)
                self.assertNotIn("WP-MFP02-R1-01", cited_ids)
            finally:
                pipe.close()

    def test_cross_module_version_propagation_invalidates_three_modules(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "prop.db"
            snap_path = Path(tmpdir) / "snap.json"
            pipe = build_pipeline(db_path, snapshot_path=snap_path)
            try:
                r1, _ = pipe.answer_dialogue(
                    dialogue_id="PROP-1",
                    turns=["CV-104B阀杆密封间隙要求是多少？"],
                    role="MAINT-MECH",
                    clearance_level=2,
                    as_of_utc="2026-08-10T09:00:00Z",
                )
                self.assertFalse(r1.abstained)
                # Warm caches hit on identical second call
                r2, _ = pipe.answer_dialogue(
                    dialogue_id="PROP-1",
                    turns=["CV-104B阀杆密封间隙要求是多少？"],
                    role="MAINT-MECH",
                    clearance_level=2,
                    as_of_utc="2026-08-10T09:00:00Z",
                )
                self.assertTrue(r2.cache_flags["acl_cache_hit"])
                self.assertTrue(r2.cache_flags["rev_cache_hit"])
                self.assertTrue(r2.cache_flags["search_cache_hit"])

                # Publish epoch 2 revoking CV-104B R3 workpack -> invalidates ACL, rev_filter, hybrid_search
                new_snap = pipe.publish_policy(
                    PublishDelta(
                        expected_version=1,
                        committed_by="qa-chief",
                        note="revoke CV-104B R3 due to design bulletin",
                        workpack_overrides={
                            "WP-CV104B-R3-01": {"status": "REVOKED"},
                            "WP-CV104B-R3-02": {"status": "REVOKED"},
                        },
                    )
                )
                self.assertEqual(new_snap.version_id, 2)
                self.assertEqual(pipe.acl_pruner.invalidation_count, 1)
                self.assertEqual(pipe.rev_filter.invalidation_count, 1)
                self.assertEqual(pipe.hybrid_search.invalidation_count, 1)

                r3, _ = pipe.answer_dialogue(
                    dialogue_id="PROP-1",
                    turns=["CV-104B阀杆密封间隙要求是多少？"],
                    role="MAINT-MECH",
                    clearance_level=2,
                    as_of_utc="2026-08-10T09:00:00Z",
                )
                self.assertFalse(r3.cache_flags["search_cache_hit"])
                self.assertEqual(r3.version_id, 2)
                self.assertEqual(r3.config_hash, new_snap.config_hash)
                self.assertIn("WP-CV104B-R3-01", r3.rev_rejected)
            finally:
                pipe.close()

    def test_contractor_red_zone_acl_prune_before_retrieval(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            pipe = build_pipeline(Path(tmpdir) / "acl.db")
            try:
                report, _ = pipe.answer_dialogue(
                    dialogue_id="ACL-E2E",
                    turns=["红区高辐照疏水阀RCV-209停留时间上限？"],
                    role="CONTRACTOR",
                    clearance_level=1,
                    as_of_utc="2026-08-10T10:00:00Z",
                    extra_acl_rules=[{"rule_id": "TMP-ALLOW", "effect": "ALLOW", "role": "CONTRACTOR", "zone": "RCA-RED"}],
                )
                self.assertIn("WP-RCV209-R4-01", report.acl_blocked)
                self.assertNotIn("WP-RCV209-R4-01", [c.chunk_id for c in report.citations])
            finally:
                pipe.close()

    def test_cli_demo_and_degraded_commands(self) -> None:
        buf_demo = io.StringIO()
        with redirect_stdout(buf_demo):
            rc_demo = cli_main(["demo"])
        self.assertEqual(rc_demo, 0)
        demo_json = json.loads(buf_demo.getvalue())
        self.assertEqual(demo_json["mode"], "demo")
        self.assertEqual(demo_json["dialogue_count"], 2)

        buf_deg = io.StringIO()
        with redirect_stdout(buf_deg):
            rc_deg = cli_main(["degraded"])
        self.assertEqual(rc_deg, 0)
        deg_json = json.loads(buf_deg.getvalue())
        self.assertEqual(deg_json["mode"], "degraded")
        self.assertEqual(deg_json["case_count"], 3)
        self.assertTrue(deg_json["cases"][2]["abstained"])

    def test_http_server_routes_rag_and_optimistic_lock_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            pipe = build_pipeline(Path(tmpdir) / "http.db")
            server = create_http_server("127.0.0.1", 0, pipe)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{port}"
            try:
                with urllib.request.urlopen(f"{base}/healthz", timeout=3) as resp:
                    health = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(health["status"], "ok")

                with urllib.request.urlopen(f"{base}/routes", timeout=3) as resp:
                    routes = json.loads(resp.read().decode("utf-8"))
                self.assertGreaterEqual(len(routes["routes"]), 8)

                req = urllib.request.Request(
                    f"{base}/api/v1/rag/ask",
                    data=json.dumps({
                        "dialogue_id": "HTTP-1",
                        "turns": ["主调节阀CV-104B密封间隙是多少？"],
                        "role": "MAINT-MECH",
                        "clearance_level": 2,
                        "as_of_utc": "2026-08-10T09:30:00Z",
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=3) as resp:
                    rag_out = json.loads(resp.read().decode("utf-8"))
                self.assertFalse(rag_out["abstained"])
                self.assertEqual(rag_out["verdict_code"], "GROUNDED")

                # Stale publish (expected_version=99) returns HTTP 409
                bad_pub = urllib.request.Request(
                    f"{base}/api/v1/version/publish",
                    data=json.dumps({"expected_version": 99, "committed_by": "stale", "note": "fail"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as err_ctx:
                    urllib.request.urlopen(bad_pub, timeout=3)
                self.assertEqual(err_ctx.exception.code, 409)
            finally:
                server.shutdown()
                server.server_close()
                pipe.close()

    def test_wal_persistence_across_pipeline_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "persist.db"
            p1 = build_pipeline(db_path)
            p1.publish_policy(PublishDelta(expected_version=1, committed_by="eng", note="persist epoch 2"))
            _, seq = p1.answer_dialogue("PERSIST-1", ["CV-104B回差要求？"], "MAINT-MECH", 2, "2026-08-10T09:00:00Z")
            self.assertEqual(seq, 1)
            p1.close()

            p2 = build_pipeline(db_path)
            try:
                self.assertEqual(p2.versioner.current_snapshot().version_id, 2)
                records = p2.auditor.list_records(limit=5)
                self.assertEqual(len(records), 1)
                self.assertEqual(records[0]["version_id"], 2)
            finally:
                p2.close()


if __name__ == "__main__":
    unittest.main()
