"""Unit tests for M7 visit_rank_recorder."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from exhibit_feed_rank.booking_ctr_scorer.contracts import ScoredExhibit
from exhibit_feed_rank.closing_decay_boost.contracts import (
    ClosingScheduleResult,
    ScheduleRankedExhibit,
)
from exhibit_feed_rank.core.gallery_wal_db import GalleryWalStore
from exhibit_feed_rank.crowd_cap_arbiter.contracts import (
    ArbitratedExhibit,
    ArbitrationAction,
    ArbitrationDecision,
)
from exhibit_feed_rank.curator_quota_book.contracts import (
    GalleryQuotaPolicy,
    ThemeSlotAllocation,
)
from exhibit_feed_rank.theme_window_mixer.contracts import MixedExhibitItem
from exhibit_feed_rank.visit_rank_recorder import VisitRankRecorderService


def _schedule_item(
    pos: int,
    exhibit_id: str,
    theme: str,
    score: float,
    policy_version: int = 2,
) -> ScheduleRankedExhibit:
    scored = ScoredExhibit(
        exhibit_id=exhibit_id,
        theme=theme,
        hall_id="hall_east_01",
        recall_channel="editorial",
        channel_raw_score=85.0,
        raw_logit=0.5,
        calibrated_logit=0.35,
        booking_prob=0.58,
        ranking_attention_weight=0.25,
        uncertainty_entropy=0.8,
        abstained=False,
        abstention_reason=None,
        quality_flags=(),
        candidate=None,
    )
    decision = ArbitrationDecision(
        exhibit_id=exhibit_id,
        hall_id="hall_east_01",
        action=ArbitrationAction.ALLOW,
        winning_rule="P9_DEFAULT_ALLOW",
        winning_priority=0,
        triggered_rules=(),
        conflict_resolved=False,
        adjusted_score=0.58,
        effective_hall_cap=180,
        hall_live_visitors=60,
        hall_occupancy_ratio=60 / 180.0,
        policy_version=policy_version,
        reason="ok",
    )
    mixed = MixedExhibitItem(
        slot_index=pos,
        exhibit_id=exhibit_id,
        theme=theme,
        hall_id="hall_east_01",
        recall_channel="editorial",
        raw_channel_score=85.0,
        calibrated_channel_score=0.6,
        arbitrated_ctr_score=0.58,
        blended_score=0.59,
        window_theme_count=1,
        quota_bucket_used=1,
        quota_bucket_limit=2,
        diversity_deferred=False,
        policy_version=policy_version,
        arbitrated=ArbitratedExhibit(scored=scored, decision=decision),
    )
    return ScheduleRankedExhibit(
        rank_position=pos,
        exhibit_id=exhibit_id,
        title=f"Exhibit {exhibit_id}",
        theme=theme,
        hall_id="hall_east_01",
        recall_channel="editorial",
        base_mixed_score=0.59,
        closing_boost=0.12,
        cold_start_boost=0.0,
        final_schedule_score=score,
        days_to_close=5.0,
        days_since_open=20.0,
        daily_impressions=3000,
        is_closing_soon=True,
        is_cold_start_protected=False,
        policy_version=policy_version,
        mixed_item=mixed,
    )


def _policy_and_alloc(version: int = 2, total_slots: int = 4) -> tuple[GalleryQuotaPolicy, ThemeSlotAllocation]:
    pol = GalleryQuotaPolicy(
        policy_id="museum-rec-test",
        version=version,
        total_slots=total_slots,
        window_size=3,
        max_per_theme_in_window=1,
        hall_caps={"hall_east_01": 180},
        theme_weights={"calligraphy": 0.25, "bronze": 0.25, "ceramic": 0.25, "digital_art": 0.25},
        updated_by="test",
        updated_at="2026-01-01T00:00:00+00:00",
        reason="test",
    )
    alloc = ThemeSlotAllocation(
        policy_version=version,
        total_slots=total_slots,
        allocations={"calligraphy": 1, "bronze": 1, "ceramic": 1, "digital_art": 1},
        exact_shares={"calligraphy": 1.0, "bronze": 1.0, "ceramic": 1.0, "digital_art": 1.0},
        remainders={"calligraphy": 0.0, "bronze": 0.0, "ceramic": 0.0, "digital_art": 0.0},
        conservation_delta=0,
    )
    return pol, alloc


class TestVisitRankRecorder(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="recorder_test_")
        self.db_path = Path(self._tmp.name) / "recorder.db"
        self.store = GalleryWalStore(self.db_path)
        self.recorder = VisitRankRecorderService(self.store)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_record_persists_wal_ledger_and_passes_all_invariants(self) -> None:
        pol, alloc = _policy_and_alloc(version=2, total_slots=4)
        schedule = ClosingScheduleResult(
            policy_version=2,
            ranked_items=(
                _schedule_item(1, "e1", "calligraphy", 0.88, 2),
                _schedule_item(2, "e2", "bronze", 0.82, 2),
                _schedule_item(3, "e3", "ceramic", 0.77, 2),
                _schedule_item(4, "e4", "digital_art", 0.72, 2),
            ),
            closing_soon_count=4,
            cold_start_protected_count=0,
            window_preserved=True,
            window_size=3,
            max_per_theme_in_window=1,
            total_slots=4,
            cold_start_promoted_ids=(),
        )
        ledger = self.recorder.record_and_reconcile(
            visitor_id="vis_rec_01",
            schedule_result=schedule,
            policy=pol,
            slot_allocation=alloc,
            batch_id="batch_fixed_001",
        )
        self.assertTrue(ledger.reconciliation.all_passed)
        self.assertEqual(ledger.policy_version, 2)

        fetched = self.recorder.fetch_ledger("batch_fixed_001")
        self.assertIsNotNone(fetched)
        assert fetched is not None
        self.assertEqual(fetched.visitor_id, "vis_rec_01")
        self.assertEqual(len(fetched.ranked_items), 4)

    def test_atomic_json_export_writes_complete_valid_file(self) -> None:
        pol, alloc = _policy_and_alloc(version=2, total_slots=4)
        schedule = ClosingScheduleResult(
            policy_version=2,
            ranked_items=(_schedule_item(1, "e1", "calligraphy", 0.85, 2),),
            closing_soon_count=1,
            cold_start_protected_count=0,
            window_preserved=True,
            window_size=3,
            max_per_theme_in_window=1,
            total_slots=4,
            cold_start_promoted_ids=(),
        )
        export_file = Path(self._tmp.name) / "exports" / "schedule_out.json"
        ledger = self.recorder.record_and_reconcile(
            visitor_id="vis_export",
            schedule_result=schedule,
            policy=pol,
            slot_allocation=alloc,
            export_path=export_file,
        )
        self.assertTrue(export_file.is_file())
        parsed = json.loads(export_file.read_text(encoding="utf-8"))
        self.assertEqual(parsed["batch_id"], ledger.batch_id)
        self.assertEqual(parsed["policy_version"], 2)
        self.assertTrue(parsed["reconciliation"]["all_passed"])
        # Ensure no leftover .tmp files in exports dir
        leftovers = list(export_file.parent.glob("*.tmp"))
        self.assertEqual(leftovers, [])

    def test_reconciliation_catches_policy_version_lineage_mismatch(self) -> None:
        pol, alloc = _policy_and_alloc(version=3, total_slots=4)
        schedule = ClosingScheduleResult(
            policy_version=2,  # stale version!
            ranked_items=(_schedule_item(1, "e1", "calligraphy", 0.85, policy_version=2),),
            closing_soon_count=1,
            cold_start_protected_count=0,
            window_preserved=True,
            window_size=3,
            max_per_theme_in_window=1,
            total_slots=4,
            cold_start_promoted_ids=(),
        )
        report = self.recorder.preview_reconciliation("b_stale", "vis_1", schedule, pol, alloc)
        self.assertFalse(report.all_passed)
        by_name = {c.name: c for c in report.checks}
        self.assertFalse(by_name["policy_version_lineage"].passed)

    def test_reconciliation_catches_duplicate_exhibit_ids(self) -> None:
        pol, alloc = _policy_and_alloc(version=2, total_slots=4)
        schedule = ClosingScheduleResult(
            policy_version=2,
            ranked_items=(
                _schedule_item(1, "dup_exh", "calligraphy", 0.85, 2),
                _schedule_item(2, "dup_exh", "bronze", 0.80, 2),
            ),
            closing_soon_count=2,
            cold_start_protected_count=0,
            window_preserved=True,
            window_size=3,
            max_per_theme_in_window=1,
            total_slots=4,
            cold_start_promoted_ids=(),
        )
        report = self.recorder.preview_reconciliation("b_dup", "vis_1", schedule, pol, alloc)
        self.assertFalse(report.all_passed)
        by_name = {c.name: c for c in report.checks}
        self.assertFalse(by_name["unique_exhibits"].passed)

    def test_reconciliation_catches_broken_quota_conservation(self) -> None:
        pol, _ = _policy_and_alloc(version=2, total_slots=4)
        bad_alloc = ThemeSlotAllocation(
            policy_version=2,
            total_slots=4,
            allocations={"calligraphy": 1, "bronze": 1, "ceramic": 1},  # sums to 3 != 4
            exact_shares={},
            remainders={},
            conservation_delta=1,
        )
        schedule = ClosingScheduleResult(
            policy_version=2,
            ranked_items=(_schedule_item(1, "e1", "calligraphy", 0.85, 2),),
            closing_soon_count=1,
            cold_start_protected_count=0,
            window_preserved=True,
            window_size=3,
            max_per_theme_in_window=1,
            total_slots=4,
            cold_start_promoted_ids=(),
        )
        report = self.recorder.preview_reconciliation("b_quota", "vis_1", schedule, pol, bad_alloc)
        self.assertFalse(report.all_passed)
        by_name = {c.name: c for c in report.checks}
        self.assertFalse(by_name["quota_conservation_sum"].passed)

    def test_list_recent_ledgers_returns_newest_first(self) -> None:
        pol, alloc = _policy_and_alloc(version=2, total_slots=4)
        schedule = ClosingScheduleResult(
            policy_version=2,
            ranked_items=(_schedule_item(1, "e1", "calligraphy", 0.85, 2),),
            closing_soon_count=1,
            cold_start_protected_count=0,
            window_preserved=True,
            window_size=3,
            max_per_theme_in_window=1,
            total_slots=4,
            cold_start_promoted_ids=(),
        )
        self.recorder.record_and_reconcile("v1", schedule, pol, alloc, batch_id="b_one")
        self.recorder.record_and_reconcile("v2", schedule, pol, alloc, batch_id="b_two")
        recent = self.recorder.list_recent_ledgers(limit=5)
        self.assertEqual([r.batch_id for r in recent], ["b_two", "b_one"])

    def test_fetch_missing_ledger_returns_none(self) -> None:
        self.assertIsNone(self.recorder.fetch_ledger("nonexistent_batch"))


if __name__ == "__main__":
    unittest.main()
