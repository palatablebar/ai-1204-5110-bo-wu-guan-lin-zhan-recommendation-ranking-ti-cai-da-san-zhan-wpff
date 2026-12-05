"""Unit tests for M5 closing_decay_boost."""

from __future__ import annotations

import unittest

from exhibit_feed_rank.booking_ctr_scorer.contracts import ScoredExhibit
from exhibit_feed_rank.closing_decay_boost import (
    ClosingDecayBoostService,
    DecayCurveConfig,
)
from exhibit_feed_rank.crowd_cap_arbiter.contracts import (
    ArbitratedExhibit,
    ArbitrationAction,
    ArbitrationDecision,
)
from exhibit_feed_rank.gallery_feature_pack.contracts import ExhibitCandidate
from exhibit_feed_rank.theme_window_mixer.contracts import (
    MixedExhibitItem,
    ThemeMixReport,
)


def _make_mixed(
    exhibit_id: str,
    theme: str,
    blended_score: float,
    days_to_close: float,
    days_since_open: float,
    daily_impressions: int,
    slot_index: int = 1,
    policy_version: int = 1,
) -> MixedExhibitItem:
    cand = ExhibitCandidate(
        exhibit_id=exhibit_id,
        title=f"Title {exhibit_id}",
        theme=theme,
        hall_id="hall_east_01",
        recall_channel="editorial",
        channel_raw_score=80.0,
        historical_ctr=0.20,
        booking_rate=0.35,
        avg_dwell_minutes=35.0,
        walk_minutes_from_gate=6.0,
        days_to_close=days_to_close,
        days_since_open=days_since_open,
        daily_impressions=daily_impressions,
        hall_live_visitors=50,
        hall_capacity=180,
    )
    scored = ScoredExhibit(
        exhibit_id=exhibit_id,
        theme=theme,
        hall_id="hall_east_01",
        recall_channel="editorial",
        channel_raw_score=80.0,
        raw_logit=0.4,
        calibrated_logit=0.3,
        booking_prob=blended_score,
        ranking_attention_weight=0.2,
        uncertainty_entropy=0.8,
        abstained=False,
        abstention_reason=None,
        quality_flags=(),
        candidate=cand,
    )
    decision = ArbitrationDecision(
        exhibit_id=exhibit_id,
        hall_id="hall_east_01",
        action=ArbitrationAction.ALLOW,
        winning_rule="P9_DEFAULT_ALLOW",
        winning_priority=0,
        triggered_rules=(),
        conflict_resolved=False,
        adjusted_score=blended_score,
        effective_hall_cap=180,
        hall_live_visitors=50,
        hall_occupancy_ratio=50 / 180.0,
        policy_version=policy_version,
        reason="ok",
    )
    arb = ArbitratedExhibit(scored=scored, decision=decision)
    return MixedExhibitItem(
        slot_index=slot_index,
        exhibit_id=exhibit_id,
        theme=theme,
        hall_id="hall_east_01",
        recall_channel="editorial",
        raw_channel_score=80.0,
        calibrated_channel_score=0.5,
        arbitrated_ctr_score=blended_score,
        blended_score=blended_score,
        window_theme_count=1,
        quota_bucket_used=1,
        quota_bucket_limit=2,
        diversity_deferred=False,
        policy_version=policy_version,
        arbitrated=arb,
    )


class TestClosingDecayBoost(unittest.TestCase):
    def setUp(self) -> None:
        self.service = ClosingDecayBoostService(
            DecayCurveConfig(
                closing_half_life_days=5.0,
                closing_max_boost=0.28,
                urgent_horizon_days=14.0,
                cold_start_window_days=7.0,
                cold_start_impression_floor=1500,
                cold_start_max_boost=0.18,
                min_cold_start_slots=1,
            )
        )

    def test_closing_boost_half_life_monotonic_decay(self) -> None:
        b1 = self.service.preview_closing_boost(1.0)
        b6 = self.service.preview_closing_boost(6.0)
        b11 = self.service.preview_closing_boost(11.0)
        b30 = self.service.preview_closing_boost(30.0)
        self.assertAlmostEqual(b1, 0.28, places=6)
        self.assertAlmostEqual(b6, 0.14, places=6)
        self.assertAlmostEqual(b11, 0.07, places=6)
        self.assertGreater(b11, b30)
        self.assertEqual(self.service.preview_closing_boost(0.0), 0.0)

    def test_cold_start_boost_applies_only_to_new_low_exposure_exhibits(self) -> None:
        boost_new, protected_new = self.service.preview_cold_start_boost(2.0, 300)
        boost_mature, protected_mature = self.service.preview_cold_start_boost(15.0, 300)
        boost_popular, protected_popular = self.service.preview_cold_start_boost(2.0, 2500)
        self.assertTrue(protected_new)
        self.assertGreater(boost_new, 0.05)
        self.assertFalse(protected_mature)
        self.assertEqual(boost_mature, 0.0)
        self.assertFalse(protected_popular)
        self.assertEqual(boost_popular, 0.0)

    def test_closing_soon_exhibit_overtakes_long_running_exhibit(self) -> None:
        long_run = _make_mixed("exh_long", "calligraphy", 0.62, days_to_close=40.0, days_since_open=25.0, daily_impressions=4000, slot_index=1)
        urgent = _make_mixed("exh_urgent", "bronze", 0.56, days_to_close=2.0, days_since_open=50.0, daily_impressions=4000, slot_index=2)
        report = ThemeMixReport(
            policy_version=1,
            window_size=3,
            max_per_theme_in_window=1,
            total_slots=4,
            target_theme_quota={"calligraphy": 2, "bronze": 2},
            actual_theme_counts={"calligraphy": 1, "bronze": 1},
            items=(long_run, urgent),
            overflow_items=(),
            window_violations=0,
            channel_stats=(),
        )
        schedule = self.service.apply_temporal_boost(report)
        self.assertEqual(schedule.ranked_items[0].exhibit_id, "exh_urgent")
        self.assertTrue(schedule.ranked_items[0].is_closing_soon)
        self.assertEqual(schedule.closing_soon_count, 1)

    def test_temporal_reorder_preserves_sliding_window_theme_diversity(self) -> None:
        # Two calligraphy exhibits both close in 2 days, but window_size=3 max=1 forbids placing them adjacent
        c1 = _make_mixed("c1", "calligraphy", 0.65, days_to_close=1.5, days_since_open=40.0, daily_impressions=3000, slot_index=1)
        c2 = _make_mixed("c2", "calligraphy", 0.63, days_to_close=2.0, days_since_open=40.0, daily_impressions=3000, slot_index=2)
        b1 = _make_mixed("b1", "bronze", 0.55, days_to_close=25.0, days_since_open=20.0, daily_impressions=3000, slot_index=3)
        k1 = _make_mixed("k1", "ceramic", 0.52, days_to_close=25.0, days_since_open=20.0, daily_impressions=3000, slot_index=4)
        report = ThemeMixReport(
            policy_version=2,
            window_size=3,
            max_per_theme_in_window=1,
            total_slots=4,
            target_theme_quota={"calligraphy": 2, "bronze": 1, "ceramic": 1},
            actual_theme_counts={"calligraphy": 2, "bronze": 1, "ceramic": 1},
            items=(c1, b1, k1, c2),
            overflow_items=(),
            window_violations=0,
            channel_stats=(),
        )
        schedule = self.service.apply_temporal_boost(report)
        self.assertTrue(schedule.window_preserved)
        self.assertEqual([it.theme for it in schedule.ranked_items][:3], ["calligraphy", "bronze", "ceramic"])
        self.assertEqual(schedule.ranked_items[3].exhibit_id, "c2")

    def test_cold_start_floor_promotes_new_exhibit_from_overflow(self) -> None:
        selected = (
            _make_mixed("m1", "calligraphy", 0.70, days_to_close=30.0, days_since_open=25.0, daily_impressions=4000, slot_index=1),
            _make_mixed("m2", "bronze", 0.60, days_to_close=30.0, days_since_open=25.0, daily_impressions=4000, slot_index=2),
            _make_mixed("m3", "ceramic", 0.50, days_to_close=30.0, days_since_open=25.0, daily_impressions=4000, slot_index=3),
        )
        overflow = (
            _make_mixed("new_digital", "digital_art", 0.45, days_to_close=45.0, days_since_open=2.0, daily_impressions=250, slot_index=4),
        )
        report = ThemeMixReport(
            policy_version=1,
            window_size=3,
            max_per_theme_in_window=1,
            total_slots=3,
            target_theme_quota={"calligraphy": 1, "bronze": 1, "ceramic": 1},
            actual_theme_counts={"calligraphy": 1, "bronze": 1, "ceramic": 1},
            items=selected,
            overflow_items=overflow,
            window_violations=0,
            channel_stats=(),
        )
        schedule = self.service.apply_temporal_boost(report)
        ranked_ids = [it.exhibit_id for it in schedule.ranked_items]
        self.assertIn("new_digital", ranked_ids)
        self.assertIn("new_digital", schedule.cold_start_promoted_ids)
        self.assertEqual(schedule.cold_start_protected_count, 1)

    def test_empty_mix_report_returns_safe_empty_schedule(self) -> None:
        report = ThemeMixReport(
            policy_version=1,
            window_size=3,
            max_per_theme_in_window=1,
            total_slots=8,
            target_theme_quota={},
            actual_theme_counts={},
            items=(),
            overflow_items=(),
            window_violations=0,
            channel_stats=(),
        )
        schedule = self.service.apply_temporal_boost(report)
        self.assertEqual(schedule.ranked_items, ())
        self.assertTrue(schedule.window_preserved)

    def test_from_mapping_builds_configured_service(self) -> None:
        svc = ClosingDecayBoostService.from_mapping(
            {"closing_half_life_days": 3.0, "closing_max_boost": 0.35, "min_cold_start_slots": 2}
        )
        self.assertEqual(svc.config.closing_half_life_days, 3.0)
        self.assertEqual(svc.config.min_cold_start_slots, 2)


if __name__ == "__main__":
    unittest.main()
