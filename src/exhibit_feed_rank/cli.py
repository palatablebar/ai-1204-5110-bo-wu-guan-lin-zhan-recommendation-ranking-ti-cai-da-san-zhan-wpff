"""Command-line interface orchestrating the 7-module museum exhibition ranking pipeline."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any, Sequence

from exhibit_feed_rank.booking_ctr_scorer.service import BookingCtrScorerService
from exhibit_feed_rank.closing_decay_boost.service import ClosingDecayBoostService
from exhibit_feed_rank.core.gallery_wal_db import (
    GalleryWalStore,
    load_policy_config,
)
from exhibit_feed_rank.crowd_cap_arbiter.service import CrowdCapArbiterService
from exhibit_feed_rank.curator_quota_book.contracts import (
    QuotaUpdateRequest,
    QuotaVersionConflictError,
)
from exhibit_feed_rank.curator_quota_book.service import CuratorQuotaBookService
from exhibit_feed_rank.gallery_feature_pack.service import GalleryFeaturePackService
from exhibit_feed_rank.revisit_fatigue_guard.service import RevisitFatigueGuardService
from exhibit_feed_rank.theme_window_mixer.service import ThemeWindowMixerService
from exhibit_feed_rank.visit_rank_recorder.service import VisitRankRecorderService


def _project_root() -> Path:
    # src/exhibit_feed_rank/cli.py -> project root
    return Path(__file__).resolve().parents[2]


def default_policy_config_path() -> Path:
    return _project_root() / "configs" / "museum_rerank_policy.json"


def default_sample_path(filename: str) -> Path:
    return _project_root() / "sample_data" / filename


class MuseumRankPipeline:
    """Coordinates M1 -> M2 -> M6 -> M3 -> M4 -> M5 -> M7 via public module services."""

    def __init__(self, db_path: str | Path, policy_config_path: str | Path) -> None:
        self.snapshot = load_policy_config(policy_config_path)
        self.store = GalleryWalStore(db_path)
        self.feature_service = GalleryFeaturePackService()
        self.ctr_service = BookingCtrScorerService.from_mapping(self.snapshot.ctr_model)
        self.quota_service = CuratorQuotaBookService(self.store, self.snapshot)
        self.arbiter_service = CrowdCapArbiterService()
        self.mixer_service = ThemeWindowMixerService()
        self.decay_service = ClosingDecayBoostService.from_mapping(self.snapshot.temporal_curve)
        self.fatigue_service = RevisitFatigueGuardService.from_mapping(self.snapshot.fatigue_guard)
        self.recorder_service = VisitRankRecorderService(self.store)

    def run_rerank(
        self,
        payload: dict[str, Any],
        export_path: str | Path | None = None,
    ) -> dict[str, Any]:
        visitor, pack_result = self.feature_service.pack_from_payload(payload)
        ctr_report = self.ctr_service.score_packed_features(pack_result)
        policy = self.quota_service.get_active_policy()
        allocation = self.quota_service.compute_slot_allocation(policy)
        arbitration = self.arbiter_service.arbitrate_report(
            score_report=ctr_report,
            policy=policy,
            party_size=visitor.party_size,
            max_walk_minutes=visitor.max_walk_minutes,
        )
        mix_report = self.mixer_service.mix_exhibits(
            arbitration_summary=arbitration,
            policy=policy,
            slot_allocation=allocation,
        )
        schedule = self.decay_service.apply_temporal_boost(mix_report)
        guard_result = self.fatigue_service.guard_schedule(schedule, visitor)
        ledger = self.recorder_service.record_and_reconcile(
            visitor_id=visitor.visitor_id,
            schedule_result=schedule,
            policy=policy,
            slot_allocation=allocation,
            export_path=export_path,
            guard_result=guard_result,
        )
        return {
            "batch_id": ledger.batch_id,
            "visitor_id": visitor.visitor_id,
            "journal_mode": self.store.journal_mode(),
            "policy_version": policy.version,
            "feature_pack": {
                "vector_count": len(pack_result.vectors),
                "dropped_invalid_ids": list(pack_result.dropped_invalid_ids),
                "empty_reason": pack_result.empty_reason,
                "padding_width": pack_result.padding_width,
            },
            "ctr_summary": {
                "scored_count": len(ctr_report.scored_items),
                "abstained_count": ctr_report.abstained_count,
                "mean_booking_prob": round(ctr_report.mean_booking_prob, 6),
                "temperature_used": ctr_report.temperature_used,
            },
            "crowd_arbitration": {
                "allowed_count": len(arbitration.allowed_items),
                "vetoed_count": len(arbitration.vetoed_items),
                "conflict_count": arbitration.conflict_count,
                "vetoed_exhibits": [
                    {
                        "exhibit_id": v.exhibit_id,
                        "hall_id": v.hall_id,
                        "winning_rule": v.decision.winning_rule,
                        "conflict_resolved": v.decision.conflict_resolved,
                        "reason": v.decision.reason,
                    }
                    for v in arbitration.vetoed_items
                ],
            },
            "theme_quota_allocation": allocation.to_dict(),
            "theme_mix": {
                "window_size": mix_report.window_size,
                "max_per_theme_in_window": mix_report.max_per_theme_in_window,
                "actual_theme_counts": mix_report.actual_theme_counts,
                "window_violations": mix_report.window_violations,
                "channel_stats": [s.to_dict() for s in mix_report.channel_stats],
            },
            "schedule": schedule.to_dict(),
            "fatigue_guard": guard_result.to_dict(),
            "reconciliation": ledger.reconciliation.to_dict(),
            "exported_path": ledger.exported_path,
        }


def _parse_kv_pairs(pairs: Sequence[str], value_type: type) -> dict[str, Any]:
    parsed: dict[str, Any] = {}
    for raw in pairs:
        if "=" not in raw:
            raise ValueError(f"expected KEY=VALUE format, got '{raw}'")
        key, val = raw.split("=", 1)
        parsed[key.strip()] = value_type(val.strip())
    return parsed


def _run_with_payload_file(
    input_path: Path,
    db_path: str | None,
    policy_config: Path,
    export_path: str | None,
) -> dict[str, Any]:
    payload = json.loads(input_path.read_text(encoding="utf-8"))
    if db_path:
        pipeline = MuseumRankPipeline(db_path=db_path, policy_config_path=policy_config)
        return pipeline.run_rerank(payload, export_path=export_path)
    with tempfile.TemporaryDirectory(prefix="exhibit_rank_cli_") as tmp_dir:
        tmp_db = Path(tmp_dir) / "ephemeral_rank.db"
        pipeline = MuseumRankPipeline(db_path=tmp_db, policy_config_path=policy_config)
        return pipeline.run_rerank(payload, export_path=export_path)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="exhibit-feed-rank",
        description="Museum temporary exhibition ranking, crowd cap arbitration, and temporal reranking CLI",
    )
    parser.add_argument(
        "--policy-config",
        default=str(default_policy_config_path()),
        help="Path to museum rerank policy JSON config",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="Optional SQLite WAL database path (uses ephemeral temp DB if omitted for demo/degraded/rerank)",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_demo = subparsers.add_parser("demo", help="Run full pipeline on normal museum exhibition dataset")
    p_demo.add_argument("--export", default=None, help="Optional atomic JSON export path")

    p_deg = subparsers.add_parser("degraded", help="Run full pipeline on degraded/dirty edge-case dataset")
    p_deg.add_argument("--export", default=None, help="Optional atomic JSON export path")

    p_rerank = subparsers.add_parser("rerank", help="Run full pipeline on a custom candidate JSON file")
    p_rerank.add_argument("--input", required=True, help="Input JSON file with visitor and candidates")
    p_rerank.add_argument("--export", default=None, help="Optional atomic JSON export path")

    p_quota = subparsers.add_parser("update-quota", help="Optimistically update hall caps or theme weights in WAL DB")
    p_quota.add_argument("--expected-version", type=int, required=True, help="Expected current policy version")
    p_quota.add_argument("--total-slots", type=int, default=None, help="Optional new total ranking slots")
    p_quota.add_argument("--window-size", type=int, default=None, help="Optional new diversity sliding window size")
    p_quota.add_argument("--max-per-theme", type=int, default=None, help="Optional max items per theme in window")
    p_quota.add_argument("--hall-cap", action="append", default=[], help="Hall crowd cap override HALL_ID=CAP")
    p_quota.add_argument("--theme-weight", action="append", default=[], help="Theme quota weight THEME=WEIGHT")
    p_quota.add_argument("--updated-by", default="curator_cli", help="Operator identifier")
    p_quota.add_argument("--reason", default="cli quota adjustment", help="Change justification")

    p_serve = subparsers.add_parser("serve", help="Start pure-stdlib HTTP ranking service")
    p_serve.add_argument("--host", default="0.0.0.0", help="Bind host")
    p_serve.add_argument("--port", type=int, default=8000, help="Bind port")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    policy_path = Path(args.policy_config)

    if args.command == "demo":
        result = _run_with_payload_file(
            input_path=default_sample_path("exhibit_candidates_normal.json"),
            db_path=args.db,
            policy_config=policy_path,
            export_path=args.export,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    if args.command == "degraded":
        result = _run_with_payload_file(
            input_path=default_sample_path("exhibit_candidates_degraded.json"),
            db_path=args.db,
            policy_config=policy_path,
            export_path=args.export,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    if args.command == "rerank":
        result = _run_with_payload_file(
            input_path=Path(args.input),
            db_path=args.db,
            policy_config=policy_path,
            export_path=args.export,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    if args.command == "update-quota":
        if not args.db:
            parser.error("update-quota requires --db <sqlite_path> to persist versioned changes")
        pipeline = MuseumRankPipeline(db_path=args.db, policy_config_path=policy_path)
        hall_caps = _parse_kv_pairs(args.hall_cap, int) if args.hall_cap else None
        theme_weights = _parse_kv_pairs(args.theme_weight, float) if args.theme_weight else None
        req = QuotaUpdateRequest(
            policy_id=pipeline.quota_service.policy_id,
            expected_version=args.expected_version,
            total_slots=args.total_slots,
            window_size=args.window_size,
            max_per_theme_in_window=args.max_per_theme,
            hall_caps=hall_caps,
            theme_weights=theme_weights,
            updated_by=args.updated_by,
            reason=args.reason,
        )
        try:
            updated = pipeline.quota_service.update_policy_optimistic(req)
        except QuotaVersionConflictError as exc:
            error_payload = {
                "error": "version_conflict",
                "policy_id": exc.policy_id,
                "expected_version": exc.expected_version,
                "actual_version": exc.actual_version,
                "message": str(exc),
            }
            print(json.dumps(error_payload, ensure_ascii=False, indent=2), file=sys.stderr)
            return 2
        print(json.dumps(updated.to_dict(), ensure_ascii=False, indent=2))
        return 0

    if args.command == "serve":
        from exhibit_feed_rank.server import run_server

        run_server(
            host=args.host,
            port=args.port,
            db_path=args.db,
            policy_config_path=str(policy_path),
        )
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
