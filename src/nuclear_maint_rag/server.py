"""Standard-library ThreadingHTTPServer JSON API for nuclear_maint_rag."""

from __future__ import annotations

import argparse
import json
import os
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

from . import NuclearRagPipeline, build_pipeline
from .core.vault_sqlite import NuclearDomainError, StaleRevisionError
from .maint_rag_audit import MaintRagAuditService
from .nuke_doc_versioner import PublishDelta
from .radzone_acl_pruner import EngineerAccessContext

ROUTE_CATALOG: list[dict[str, str]] = [
    {"method": "GET", "path": "/healthz", "summary": "Liveness and active policy hash"},
    {"method": "GET", "path": "/routes", "summary": "List registered HTTP JSON routes"},
    {"method": "GET", "path": "/api/v1/version/history", "summary": "List policy epochs in SQLite WAL"},
    {"method": "GET", "path": "/api/v1/audit/records", "summary": "Query persisted RAG audit records"},
    {"method": "POST", "path": "/api/v1/query/resolve", "summary": "Resolve multi-turn equipment coreference"},
    {"method": "POST", "path": "/api/v1/acl/check", "summary": "Evaluate radiation-zone ACL decision"},
    {"method": "POST", "path": "/api/v1/workpacks/status", "summary": "Filter active workpacks at UTC timestamp"},
    {"method": "POST", "path": "/api/v1/rag/ask", "summary": "Execute full pre-pruned conversational RAG"},
    {"method": "POST", "path": "/api/v1/version/publish", "summary": "Publish ACL/workpack update with optimistic lock"},
]


def _read_json_body(handler: BaseHTTPRequestHandler) -> dict[str, Any]:
    length = int(handler.headers.get("Content-Length", "0"))
    if length <= 0:
        return {}
    raw = handler.rfile.read(length)
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("JSON body must be an object")
    return data


def _write_json(handler: BaseHTTPRequestHandler, status: int, payload: Any) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def make_handler_class(pipeline: NuclearRagPipeline) -> type[BaseHTTPRequestHandler]:
    """Bind NuclearRagPipeline instance to a ThreadingHTTPServer handler class."""

    def handle_healthz(_query: dict[str, list[str]]) -> tuple[int, Any]:
        snap = pipeline.versioner.current_snapshot()
        return HTTPStatus.OK, {
            "status": "ok",
            "service": "nuclear_maint_rag",
            "version_id": snap.version_id,
            "config_hash": snap.config_hash,
            "alias_fingerprint": pipeline.query_resolver.alias_fingerprint,
            "alias_count": pipeline.query_resolver.alias_count,
        }

    def handle_routes(_query: dict[str, list[str]]) -> tuple[int, Any]:
        return HTTPStatus.OK, {"routes": ROUTE_CATALOG}

    def handle_version_history(_query: dict[str, list[str]]) -> tuple[int, Any]:
        epochs = pipeline.versioner.history()
        return HTTPStatus.OK, {
            "epochs": [
                {
                    "version_id": e.version_id,
                    "policy_id": e.policy_id,
                    "config_hash": e.config_hash,
                    "committed_by": e.committed_by,
                    "committed_at_utc": e.committed_at_utc,
                    "note": e.note,
                    "is_active": e.is_active,
                }
                for e in epochs
            ]
        }

    def handle_audit_records(query: dict[str, list[str]]) -> tuple[int, Any]:
        limit = int((query.get("limit") or ["20"])[0])
        config_hash = (query.get("config_hash") or [None])[0]
        records = pipeline.auditor.list_records(limit=limit, config_hash=config_hash)
        return HTTPStatus.OK, {"count": len(records), "records": records}

    def handle_query_resolve(body: dict[str, Any]) -> tuple[int, Any]:
        turns = body.get("turns", [])
        resolved = pipeline.query_resolver.resolve_raw(
            dialogue_id=str(body.get("dialogue_id", "HTTP-Q")),
            raw_turns=turns,
            explicit_hint=body.get("equipment_hint"),
        )
        return HTTPStatus.OK, {
            "dialogue_id": resolved.dialogue_id,
            "rewritten_query": resolved.rewritten_query,
            "resolved_equipment": list(resolved.resolved_equipment),
            "coref_links": resolved.coref_links,
            "plant_phase": resolved.plant_phase,
            "intent_category": resolved.intent_category,
            "search_terms": list(resolved.search_terms),
        }

    def handle_acl_check(body: dict[str, Any]) -> tuple[int, Any]:
        ctx = EngineerAccessContext(
            role=str(body.get("role", "CONTRACTOR")),
            clearance_level=int(body.get("clearance_level", 1)),
        )
        zone = str(body.get("zone", "RCA-RED"))
        decision = pipeline.acl_pruner.check_zone(zone, ctx)
        return HTTPStatus.OK, {
            "zone": decision.zone,
            "allowed": decision.allowed,
            "reason_code": decision.reason_code,
            "matched_deny_rules": list(decision.matched_deny_rules),
            "matched_allow_rules": list(decision.matched_allow_rules),
            "overridden_allow_rules": list(decision.overridden_allow_rules),
        }

    def handle_workpack_status(body: dict[str, Any]) -> tuple[int, Any]:
        as_of_utc = str(body.get("as_of_utc", "2026-08-10T09:00:00Z"))
        snap = pipeline.versioner.current_snapshot()
        batch = pipeline.rev_filter.filter_active(
            pipeline._workpacks,
            as_of_utc=as_of_utc,
            config_hash=snap.config_hash,
        )
        return HTTPStatus.OK, {
            "as_of_utc": batch.as_of_utc,
            "config_hash": batch.config_hash,
            "active_chunk_ids": list(batch.active_chunk_ids),
            "rejected_chunks": batch.rejected_chunks,
        }

    def handle_rag_ask(body: dict[str, Any]) -> tuple[int, Any]:
        report, seq = pipeline.answer_dialogue(
            dialogue_id=str(body.get("dialogue_id", "HTTP-RAG")),
            turns=body.get("turns", []),
            role=str(body.get("role", "MAINT-MECH")),
            clearance_level=int(body.get("clearance_level", 2)),
            as_of_utc=str(body.get("as_of_utc", "2026-08-10T09:00:00Z")),
            extra_acl_rules=body.get("extra_acl_rules", ()),
            top_k=int(body.get("top_k", 4)),
        )
        out = MaintRagAuditService.serialize(report)
        out["audit_seq"] = seq
        return HTTPStatus.OK, out

    def handle_version_publish(body: dict[str, Any]) -> tuple[int, Any]:
        delta = PublishDelta(
            expected_version=int(body["expected_version"]),
            committed_by=str(body.get("committed_by", "http-operator")),
            note=str(body.get("note", "http policy update")),
            acl_rules=body.get("acl_rules"),
            workpack_overrides=body.get("workpack_overrides"),
            hyperparams=body.get("hyperparams"),
            equipment_aliases=body.get("equipment_aliases"),
        )
        snap = pipeline.publish_policy(delta)
        return HTTPStatus.OK, {
            "version_id": snap.version_id,
            "config_hash": snap.config_hash,
            "committed_by": snap.committed_by,
            "committed_at_utc": snap.committed_at_utc,
        }

    get_routes: dict[str, Callable[[dict[str, list[str]]], tuple[int, Any]]] = {
        "/healthz": handle_healthz,
        "/routes": handle_routes,
        "/api/v1/version/history": handle_version_history,
        "/api/v1/audit/records": handle_audit_records,
    }
    post_routes: dict[str, Callable[[dict[str, Any]], tuple[int, Any]]] = {
        "/api/v1/query/resolve": handle_query_resolve,
        "/api/v1/acl/check": handle_acl_check,
        "/api/v1/workpacks/status": handle_workpack_status,
        "/api/v1/rag/ask": handle_rag_ask,
        "/api/v1/version/publish": handle_version_publish,
    }

    class NuclearRagRequestHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            handler_fn = get_routes.get(parsed.path)
            if handler_fn is None:
                _write_json(self, HTTPStatus.NOT_FOUND, {"error": "NOT_FOUND", "path": parsed.path})
                return
            try:
                status, payload = handler_fn(parse_qs(parsed.query))
                _write_json(self, status, payload)
            except (NuclearDomainError, ValueError, KeyError) as exc:
                _write_json(self, HTTPStatus.BAD_REQUEST, {"error": str(exc)})

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            handler_fn = post_routes.get(parsed.path)
            if handler_fn is None:
                _write_json(self, HTTPStatus.NOT_FOUND, {"error": "NOT_FOUND", "path": parsed.path})
                return
            try:
                body = _read_json_body(self)
                status, payload = handler_fn(body)
                _write_json(self, status, payload)
            except StaleRevisionError as exc:
                _write_json(
                    self,
                    HTTPStatus.CONFLICT,
                    {"error": exc.code, "expected": exc.expected_version, "actual": exc.actual_version},
                )
            except (NuclearDomainError, ValueError, KeyError, json.JSONDecodeError) as exc:
                _write_json(self, HTTPStatus.BAD_REQUEST, {"error": str(exc)})

    return NuclearRagRequestHandler


def create_http_server(
    host: str,
    port: int,
    pipeline: NuclearRagPipeline,
) -> ThreadingHTTPServer:
    """Instantiate ThreadingHTTPServer ready for serve_forever()."""
    return ThreadingHTTPServer((host, port), make_handler_class(pipeline))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Nuclear Maintenance RAG HTTP Server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=int(os.environ.get("NUCLEAR_RAG_PORT", "8000")))
    parser.add_argument("--db", default=os.environ.get("NUCLEAR_RAG_DB", "/tmp/nuclear_maint_rag.db"))
    parser.add_argument("--config", default=os.environ.get("NUCLEAR_RAG_CONFIG"))
    args = parser.parse_args(argv)

    pipeline = build_pipeline(db_path=args.db, policy_path=args.config)
    server = create_http_server(args.host, args.port, pipeline)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        pipeline.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
