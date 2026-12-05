"""End-to-end integration tests: CLI, HTTP server, WAL propagation, degraded data, and anti-naive proofs."""

from __future__ import annotations

import io
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from pathlib import Path

from exhibit_feed_rank.cli import (
    MuseumRankPipeline,
    default_policy_config_path,
    default_sample_path,
    main as cli_main,
)
from exhibit_feed_rank.curator_quota_book import (
    QuotaUpdateRequest,
    QuotaVersionConflictError,
)
from exhibit_feed_rank.server import create_server


def _http_json(url: str, method: str = "GET", payload: dict | None = None) -> tuple[int, dict]:
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


class TestEndToEndPipeline(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="e2e_exhibit_rank_")
        self.tmp_dir = Path(self._tmp.name)
        self.db_path = self.tmp_dir / "museum_e2e.db"
        self.policy_path = default_policy_config_path()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_cli_demo_outputs_valid_reconciled_json(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli_main(["demo"])
        self.assertEqual(code, 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["journal_mode"], "wal")
        self.assertEqual(data["policy_version"], 1)
        self.assertTrue(data["reconciliation"]["all_passed"])
        self.assertGreaterEqual(data["schedule"]["ranked_count"], 6)
        self.assertTrue(data["schedule"]["window_preserved"])
        # Emergency closed and over-capacity pinned exhibits must be vetoed
        vetoed_ids = {v["exhibit_id"] for v in data["crowd_arbitration"]["vetoed_exhibits"]}
        self.assertIn("exh_qing_archive_12", vetoed_ids)
        self.assertIn("exh_blue_white_11", vetoed_ids)

    def test_cli_degraded_handles_dirty_and_empty_inputs_safely(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli_main(["degraded"])
        self.assertEqual(code, 0)
        data = json.loads(buf.getvalue())
        self.assertTrue(data["reconciliation"]["all_passed"])
        self.assertGreaterEqual(data["ctr_summary"]["abstained_count"], 1)
        self.assertGreaterEqual(data["crowd_arbitration"]["vetoed_count"], 2)
        self.assertIn("<missing_exhibit_id>", data["feature_pack"]["dropped_invalid_ids"])

    def test_wal_quota_version_propagates_across_m6_m3_m4_m5_m7(self) -> None:
        """Updating hall_east_01 cap in M6 WAL propagates version v2 through M3, M4, M5, and M7 ledger."""
        pipeline = MuseumRankPipeline(db_path=self.db_path, policy_config_path=self.policy_path)
        normal_payload = json.loads(default_sample_path("exhibit_candidates_normal.json").read_text(encoding="utf-8"))

        run_v1 = pipeline.run_rerank(normal_payload)
        self.assertEqual(run_v1["policy_version"], 1)
        ranked_v1_ids = [it["exhibit_id"] for it in run_v1["schedule"]["ranked_items"]]
        self.assertIn("exh_song_ink_01", ranked_v1_ids)

        # Tighten hall_east_01 cap below exh_song_ink_01 live visitors (112) and shift theme weights
        update_res = pipeline.quota_service.update_policy_optimistic(
            QuotaUpdateRequest(
                policy_id=pipeline.quota_service.policy_id,
                expected_version=1,
                total_slots=7,
                hall_caps={"hall_east_01": 100},
                theme_weights={"calligraphy": 0.15, "bronze": 0.35, "ceramic": 0.30, "digital_art": 0.20},
                updated_by="chief_curator",
                reason="east hall crowd control",
            )
        )
        self.assertEqual(update_res.policy.version, 2)
        self.assertEqual(sum(update_res.allocation.allocations.values()), 7)

        export_file = self.tmp_dir / "v2_export.json"
        run_v2 = pipeline.run_rerank(normal_payload, export_path=export_file)
        self.assertEqual(run_v2["policy_version"], 2)
        self.assertEqual(run_v2["reconciliation"]["policy_version"], 2)
        self.assertTrue(run_v2["reconciliation"]["all_passed"])
        vetoed_v2 = {v["exhibit_id"] for v in run_v2["crowd_arbitration"]["vetoed_exhibits"]}
        self.assertIn("exh_song_ink_01", vetoed_v2)
        self.assertTrue(export_file.is_file())

        # Stale v1 update must be rejected
        with self.assertRaises(QuotaVersionConflictError):
            pipeline.quota_service.update_policy_optimistic(
                QuotaUpdateRequest(
                    policy_id=pipeline.quota_service.policy_id,
                    expected_version=1,
                    hall_caps={"hall_east_01": 190},
                )
            )

    def test_http_server_routes_rerank_and_optimistic_conflict(self) -> None:
        server = create_server(
            host="127.0.0.1",
            port=0,
            db_path=self.db_path,
            policy_config_path=self.policy_path,
        )
        port = server.server_address[1]
        base_url = f"http://127.0.0.1:{port}"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            st, health = _http_json(f"{base_url}/healthz")
            self.assertEqual(st, 200)
            self.assertEqual(health["status"], "ok")
            self.assertEqual(health["journal_mode"], "wal")
            self.assertEqual(health["policy_version"], 1)

            st, routes = _http_json(f"{base_url}/routes")
            self.assertEqual(st, 200)
            self.assertGreaterEqual(len(routes["routes"]), 8)

            normal_payload = json.loads(
                default_sample_path("exhibit_candidates_normal.json").read_text(encoding="utf-8")
            )
            st, reranked = _http_json(f"{base_url}/api/rerank", method="POST", payload=normal_payload)
            self.assertEqual(st, 200)
            self.assertTrue(reranked["reconciliation"]["all_passed"])
            batch_id = reranked["batch_id"]

            st, ledger = _http_json(f"{base_url}/api/ledgers/{batch_id}")
            self.assertEqual(st, 200)
            self.assertEqual(ledger["batch_id"], batch_id)

            # Optimistic lock update v1 -> v2 succeeds
            st, upd = _http_json(
                f"{base_url}/api/quota/update",
                method="POST",
                payload={
                    "expected_version": 1,
                    "hall_caps": {"hall_west_01": 100},
                    "reason": "west hall tour group",
                },
            )
            self.assertEqual(st, 200)
            self.assertEqual(upd["policy"]["version"], 2)

            # Re-submitting v1 returns HTTP 409 Conflict
            st, conflict = _http_json(
                f"{base_url}/api/quota/update",
                method="POST",
                payload={"expected_version": 1, "hall_caps": {"hall_west_01": 200}},
            )
            self.assertEqual(st, 409)
            self.assertEqual(conflict["error"], "version_conflict")
            self.assertEqual(conflict["actual_version"], 2)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)

    def test_anti_naive_counterexample_raw_scale_vs_calibrated_mixer(self) -> None:
        """Anti-naive check: naive raw-score sort picks closing_alert (score=900, low CTR) first;
        calibrated pipeline ranks strong collaborative exhibit first and enforces theme diversity."""
        pipeline = MuseumRankPipeline(db_path=self.db_path, policy_config_path=self.policy_path)
        payload = {
            "visitor": {
                "visitor_id": "vis_counterexample",
                "preferred_themes": ["calligraphy"],
                "recent_theme_history": ["calligraphy", "calligraphy"],
                "recent_dwell_minutes": [45.0, 42.0],
                "max_walk_minutes": 20.0,
                "is_member": True,
                "party_size": 1,
            },
            "candidates": [
                {
                    "exhibit_id": "exh_naive_trap_low_ctr",
                    "title": "低转化高分渠道青铜展",
                    "theme": "bronze",
                    "hall_id": "hall_west_01",
                    "recall_channel": "closing_alert",
                    "channel_raw_score": 900.0,
                    "historical_ctr": 0.05,
                    "booking_rate": 0.08,
                    "avg_dwell_minutes": 20.0,
                    "walk_minutes_from_gate": 10.0,
                    "days_to_close": 25.0,
                    "days_since_open": 30.0,
                    "daily_impressions": 4000,
                    "hall_live_visitors": 50,
                    "hall_capacity": 160,
                },
                {
                    "exhibit_id": "exh_naive_trap_alert_2",
                    "title": "高分渠道常规陶瓷展",
                    "theme": "ceramic",
                    "hall_id": "hall_east_02",
                    "recall_channel": "closing_alert",
                    "channel_raw_score": 950.0,
                    "historical_ctr": 0.06,
                    "booking_rate": 0.09,
                    "avg_dwell_minutes": 22.0,
                    "walk_minutes_from_gate": 10.0,
                    "days_to_close": 25.0,
                    "days_since_open": 30.0,
                    "daily_impressions": 4000,
                    "hall_live_visitors": 50,
                    "hall_capacity": 140,
                },
                {
                    "exhibit_id": "exh_true_top_calligraphy",
                    "title": "高预约率书画精品特展",
                    "theme": "calligraphy",
                    "hall_id": "hall_east_01",
                    "recall_channel": "collaborative",
                    "channel_raw_score": 0.96,
                    "historical_ctr": 0.34,
                    "booking_rate": 0.56,
                    "avg_dwell_minutes": 44.0,
                    "walk_minutes_from_gate": 5.0,
                    "days_to_close": 4.0,
                    "days_since_open": 25.0,
                    "daily_impressions": 3000,
                    "hall_live_visitors": 60,
                    "hall_capacity": 180,
                },
                {
                    "exhibit_id": "exh_collab_low",
                    "title": "一般协同召回数字展",
                    "theme": "digital_art",
                    "hall_id": "hall_south_digital",
                    "recall_channel": "collaborative",
                    "channel_raw_score": 0.20,
                    "historical_ctr": 0.12,
                    "booking_rate": 0.18,
                    "avg_dwell_minutes": 28.0,
                    "walk_minutes_from_gate": 9.0,
                    "days_to_close": 30.0,
                    "days_since_open": 20.0,
                    "daily_impressions": 3000,
                    "hall_live_visitors": 60,
                    "hall_capacity": 220,
                },
            ],
        }
        result = pipeline.run_rerank(payload)
        top_exhibit = result["schedule"]["ranked_items"][0]["exhibit_id"]
        self.assertEqual(top_exhibit, "exh_true_top_calligraphy")

    def test_empty_candidates_e2e_completes_without_exception(self) -> None:
        pipeline = MuseumRankPipeline(db_path=self.db_path, policy_config_path=self.policy_path)
        result = pipeline.run_rerank({"visitor": {"visitor_id": "vis_zero"}, "candidates": []})
        self.assertEqual(result["schedule"]["ranked_count"], 0)
        self.assertEqual(result["feature_pack"]["empty_reason"], "no_candidates_supplied")
        self.assertTrue(result["reconciliation"]["all_passed"])

    def test_cli_update_quota_subcommand_and_conflict_exit_code(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(
                [
                    "--db",
                    str(self.db_path),
                    "update-quota",
                    "--expected-version",
                    "1",
                    "--hall-cap",
                    "hall_east_01=135",
                    "--reason",
                    "holiday control",
                ]
            )
        self.assertEqual(rc, 0)
        parsed = json.loads(buf.getvalue())
        self.assertEqual(parsed["policy"]["version"], 2)
        self.assertEqual(parsed["policy"]["hall_caps"]["hall_east_01"], 135)

        # Second call with stale version 1 exits with code 2
        err_buf = io.StringIO()
        with redirect_stdout(io.StringIO()):
            import contextlib

            with contextlib.redirect_stderr(err_buf):
                rc_stale = cli_main(
                    [
                        "--db",
                        str(self.db_path),
                        "update-quota",
                        "--expected-version",
                        "1",
                        "--hall-cap",
                        "hall_east_01=199",
                    ]
                )
        self.assertEqual(rc_stale, 2)
        err_json = json.loads(err_buf.getvalue())
        self.assertEqual(err_json["error"], "version_conflict")


if __name__ == "__main__":
    unittest.main()
