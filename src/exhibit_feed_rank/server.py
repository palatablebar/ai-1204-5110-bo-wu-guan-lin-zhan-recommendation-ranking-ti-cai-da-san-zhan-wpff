"""Pure-stdlib ThreadingHTTPServer exposing museum exhibition ranking and quota APIs."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from exhibit_feed_rank.cli import MuseumRankPipeline, default_policy_config_path
from exhibit_feed_rank.curator_quota_book.contracts import (
    QuotaUpdateRequest,
    QuotaVersionConflictError,
)


ROUTE_CATALOG: list[dict[str, str]] = [
    {"method": "GET", "path": "/healthz", "module": "core", "summary": "Liveness, WAL mode, and active quota version"},
    {"method": "GET", "path": "/routes", "module": "core", "summary": "Machine-readable API route catalog"},
    {"method": "GET", "path": "/api/quota", "module": "M6", "summary": "Active curator quota policy and Hamilton slot allocation"},
    {"method": "GET", "path": "/api/quota/revisions", "module": "M6", "summary": "Versioned curator quota revision audit log"},
    {"method": "POST", "path": "/api/quota/update", "module": "M6", "summary": "Optimistic-lock quota and hall cap update (CAS)"},
    {"method": "POST", "path": "/api/features/pack", "module": "M1", "summary": "Pack visitor and exhibit features with empty safety"},
    {"method": "POST", "path": "/api/ctr/score", "module": "M2", "summary": "Score booking CTR with temperature scaling and abstention"},
    {"method": "POST", "path": "/api/crowd/arbitrate", "module": "M3", "summary": "Run live hall crowd cap and multi-rule priority arbitration"},
    {"method": "POST", "path": "/api/rerank", "module": "M1-M8", "summary": "Execute full ranking pipeline with fatigue/closing-time guard and persist WAL ledger"},
    {"method": "GET", "path": "/api/ledgers", "module": "M7", "summary": "List recent reconciled exhibition ranking ledgers"},
    {"method": "GET", "path": "/api/ledgers/<batch_id>", "module": "M7", "summary": "Fetch a single persisted schedule ledger by batch_id"},
]


class ExhibitRankHttpServer(ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        pipeline: MuseumRankPipeline,
    ) -> None:
        self.pipeline = pipeline
        super().__init__(server_address, ExhibitRankRequestHandler)


class ExhibitRankRequestHandler(BaseHTTPRequestHandler):
    server: ExhibitRankHttpServer

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _read_json_body(self) -> dict[str, Any]:
        length_header = self.headers.get("Content-Length")
        if not length_header:
            return {}
        content_len = int(length_header)
        if content_len <= 0:
            return {}
        raw = self.rfile.read(content_len)
        parsed = json.loads(raw.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError("JSON request body must be an object")
        return parsed

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)
        pipeline = self.server.pipeline

        try:
            if path == "/healthz":
                policy = pipeline.quota_service.get_active_policy()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "status": "ok",
                        "service": "exhibit_feed_rank",
                        "journal_mode": pipeline.store.journal_mode(),
                        "policy_id": policy.policy_id,
                        "policy_version": policy.version,
                    },
                )
                return

            if path == "/routes":
                self._send_json(HTTPStatus.OK, {"routes": ROUTE_CATALOG})
                return

            if path == "/api/quota":
                policy = pipeline.quota_service.get_active_policy()
                allocation = pipeline.quota_service.compute_slot_allocation(policy)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "policy": policy.to_dict(),
                        "allocation": allocation.to_dict(),
                    },
                )
                return

            if path == "/api/quota/revisions":
                limit = int(query.get("limit", ["20"])[0])
                revisions = pipeline.quota_service.list_revisions(limit=limit)
                self._send_json(
                    HTTPStatus.OK,
                    {"revisions": [r.to_dict() for r in revisions]},
                )
                return

            if path == "/api/ledgers":
                limit = int(query.get("limit", ["20"])[0])
                ledgers = pipeline.recorder_service.list_recent_ledgers(limit=limit)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "count": len(ledgers),
                        "ledgers": [entry.to_dict() for entry in ledgers],
                    },
                )
                return

            if path.startswith("/api/ledgers/"):
                batch_id = path[len("/api/ledgers/") :]
                ledger = pipeline.recorder_service.fetch_ledger(batch_id)
                if ledger is None:
                    self._send_json(
                        HTTPStatus.NOT_FOUND,
                        {"error": "ledger_not_found", "batch_id": batch_id},
                    )
                    return
                self._send_json(HTTPStatus.OK, ledger.to_dict())
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "route_not_found", "path": path})
        except Exception as exc:
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"error": "internal_error", "message": str(exc)},
            )

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        pipeline = self.server.pipeline

        try:
            body = self._read_json_body()
        except (ValueError, json.JSONDecodeError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_json", "message": str(exc)})
            return

        try:
            if path == "/api/features/pack":
                _, pack_result = pipeline.feature_service.pack_from_payload(body)
                self._send_json(HTTPStatus.OK, pack_result.to_dict())
                return

            if path == "/api/ctr/score":
                _, pack_result = pipeline.feature_service.pack_from_payload(body)
                score_report = pipeline.ctr_service.score_packed_features(pack_result)
                self._send_json(HTTPStatus.OK, score_report.to_dict())
                return

            if path == "/api/crowd/arbitrate":
                visitor, pack_result = pipeline.feature_service.pack_from_payload(body)
                score_report = pipeline.ctr_service.score_packed_features(pack_result)
                policy = pipeline.quota_service.get_active_policy()
                summary = pipeline.arbiter_service.arbitrate_report(
                    score_report=score_report,
                    policy=policy,
                    party_size=visitor.party_size,
                    max_walk_minutes=visitor.max_walk_minutes,
                )
                self._send_json(HTTPStatus.OK, summary.to_dict())
                return

            if path == "/api/quota/update":
                if "expected_version" not in body:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "missing_field", "message": "expected_version is required"},
                    )
                    return
                req = QuotaUpdateRequest(
                    policy_id=str(body.get("policy_id") or pipeline.quota_service.policy_id),
                    expected_version=int(body["expected_version"]),
                    total_slots=body.get("total_slots"),
                    window_size=body.get("window_size"),
                    max_per_theme_in_window=body.get("max_per_theme_in_window"),
                    hall_caps=body.get("hall_caps"),
                    theme_weights=body.get("theme_weights"),
                    updated_by=str(body.get("updated_by") or "http_curator"),
                    reason=str(body.get("reason") or "api policy update"),
                )
                updated = pipeline.quota_service.update_policy_optimistic(req)
                self._send_json(HTTPStatus.OK, updated.to_dict())
                return

            if path == "/api/rerank":
                export_path = body.get("export_path")
                result = pipeline.run_rerank(body, export_path=export_path)
                self._send_json(HTTPStatus.OK, result)
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "route_not_found", "path": path})
        except QuotaVersionConflictError as exc:
            self._send_json(
                HTTPStatus.CONFLICT,
                {
                    "error": "version_conflict",
                    "policy_id": exc.policy_id,
                    "expected_version": exc.expected_version,
                    "actual_version": exc.actual_version,
                    "message": str(exc),
                },
            )
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "validation_error", "message": str(exc)})
        except Exception as exc:
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"error": "internal_error", "message": str(exc)},
            )


def create_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    db_path: str | Path | None = None,
    policy_config_path: str | Path | None = None,
) -> ExhibitRankHttpServer:
    resolved_policy = Path(policy_config_path or os.environ.get("EXHIBIT_RANK_POLICY_CONFIG") or default_policy_config_path())
    resolved_db = db_path or os.environ.get("EXHIBIT_RANK_DB_PATH")
    if not resolved_db:
        resolved_db = Path(tempfile.gettempdir()) / "exhibit_feed_rank_service.db"
    pipeline = MuseumRankPipeline(db_path=resolved_db, policy_config_path=resolved_policy)
    return ExhibitRankHttpServer((host, port), pipeline=pipeline)


def run_server(
    host: str = "0.0.0.0",
    port: int = 8000,
    db_path: str | Path | None = None,
    policy_config_path: str | Path | None = None,
) -> None:
    httpd = create_server(
        host=host,
        port=port,
        db_path=db_path,
        policy_config_path=policy_config_path,
    )
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Museum exhibition ranking HTTP server")
    parser.add_argument("--host", default=os.environ.get("EXHIBIT_RANK_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("EXHIBIT_RANK_PORT", "8000")))
    parser.add_argument("--db", default=os.environ.get("EXHIBIT_RANK_DB_PATH"))
    parser.add_argument(
        "--policy-config",
        default=os.environ.get("EXHIBIT_RANK_POLICY_CONFIG", str(default_policy_config_path())),
    )
    args = parser.parse_args()
    run_server(
        host=args.host,
        port=args.port,
        db_path=args.db,
        policy_config_path=args.policy_config,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
