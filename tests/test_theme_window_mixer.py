"""Unit tests for M4 theme_window_mixer."""

from __future__ import annotations

import unittest

from exhibit_feed_rank.booking_ctr_scorer.contracts import ScoredExhibit
from exhibit_feed_rank.crowd_cap_arbiter.contracts import (
    ArbitratedExhibit,
    ArbitrationAction,
    ArbitrationDecision,
    CrowdArbitrationSummary,
)
from exhibit_feed_rank.curator_quota_book.contracts import (
    GalleryQuotaPolicy,
    ThemeSlotAllocation,
)
from exhibit_feed_rank.theme_window_mixer import ThemeWindowMixerService


def _make_arbitrated(
    exhibit_id: str,
    theme: str,
    channel: str,
    raw_channel_score: float,
    ctr_score: float,
    policy_version: int = 1,
) -> ArbitratedExhibit:
    scored = ScoredExhibit(
        exhibit_id=exhibit_id,
        theme=theme,
        hall_id="hall_east_01",
        recall_channel=channel,
        channel_raw_score=raw_channel_score,
        raw_logit=0.5,
        calibrated_logit=0.4,
        booking_prob=ctr_score,
        ranking_attention_weight=0.1,
        uncertainty_entropy=0.7,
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
        adjusted_score=ctr_score,
        effective_hall_cap=180,
        hall_live_visitors=50,
        hall_occupancy_ratio=50 / 180.0,
        policy_version=policy_version,
        reason="ok",
    )
    return ArbitratedExhibit(scored=scored, decision=decision)


def _make_policy(
    total_slots: int = 6,
    window_size: int = 3,
    max_per_theme: int = 1,
    version: int = 1,
) -> tuple[GalleryQuotaPolicy, ThemeSlotAllocation]:
    pol = GalleryQuotaPolicy(
        policy_id="museum-mix-test",
        version=version,
        total_slots=total_slots,
        window_size=window_size,
        max_per_theme_in_window=max_per_theme,
        hall_caps={"hall_east_01": 180},
        theme_weights={
            "calligraphy": 0.25,
            "bronze": 0.25,
            "ceramic": 0.25,
            "digital_art": 0.25,
        },
        updated_by="test",
        updated_at="2026-01-01T00:00:00+00:00",
        reason="test",
    )
    alloc = ThemeSlotAllocation(
        policy_version=version,
        total_slots=total_slots,
        allocations={"calligraphy": 2, "bronze": 2, "ceramic": 1, "digital_art": 1},
        exact_shares={"calligraphy": 1.5, "bronze": 1.5, "ceramic": 1.5, "digital_art": 1.5},
        remainders={"calligraphy": 0.5, "bronze": 0.5, "ceramic": 0.5, "digital_art": 0.5},
        conservation_delta=0,
    )
    return pol, alloc


class TestThemeWindowMixer(unittest.TestCase):
    def setUp(self) -> None:
        self.mixer = ThemeWindowMixerService(ctr_weight=0.65, channel_weight=0.35)

    def test_heterogeneous_channel_scale_calibration_prevents_hijack(self) -> None:
        """0..1000 closing_alert scores cannot overwhelm superior 0..1 collaborative exhibits."""
        items = [
            # closing_alert channel: raw scores 500..1000, low CTR
            _make_arbitrated("exh_alert_low", "bronze", "closing_alert", 500.0, 0.22),
            _make_arbitrated("exh_alert_mid", "ceramic", "closing_alert", 750.0, 0.25),
            # collaborative channel: raw scores 0.2..0.95, strong CTR on top item
            _make_arbitrated("exh_collab_low", "digital_art", "collaborative", 0.20, 0.20),
            _make_arbitrated("exh_collab_top", "calligraphy", "collaborative", 0.95, 0.72),
        ]
        calibrated, stats = self.mixer.calibrate_channels(items)
        self.assertEqual(len(stats), 2)
        self.assertTrue(all(0.0 <= v <= 1.0 for v in calibrated.values()))
        # Top collaborative item (0.95 in its channel) calibrates equally high to top closing_alert (750)
        self.assertAlmostEqual(calibrated["exh_collab_top"], calibrated["exh_alert_mid"], places=6)

        policy, alloc = _make_policy(total_slots=4, window_size=3, max_per_theme=1)
        summary = CrowdArbitrationSummary(
            policy_version=1,
            allowed_items=tuple(items),
            vetoed_items=(),
            conflict_count=0,
            hall_cap_snapshot={},
        )
        report = self.mixer.mix_exhibits(summary, policy, alloc)
        self.assertEqual(report.items[0].exhibit_id, "exh_collab_top")

    def test_sliding_window_prevents_consecutive_same_theme_clusters(self) -> None:
        items = [
            _make_arbitrated("c1", "calligraphy", "editorial", 95.0, 0.85),
            _make_arbitrated("c2", "calligraphy", "editorial", 93.0, 0.83),
            _make_arbitrated("c3", "calligraphy", "editorial", 91.0, 0.80),
            _make_arbitrated("b1", "bronze", "editorial", 80.0, 0.65),
            _make_arbitrated("b2", "bronze", "editorial", 76.0, 0.60),
            _make_arbitrated("k1", "ceramic", "editorial", 72.0, 0.58),
            _make_arbitrated("d1", "digital_art", "editorial", 70.0, 0.55),
        ]
        policy, alloc = _make_policy(total_slots=6, window_size=3, max_per_theme=1)
        summary = CrowdArbitrationSummary(1, tuple(items), (), 0, {})
        report = self.mixer.mix_exhibits(summary, policy, alloc)

        self.assertEqual(len(report.items), 6)
        self.assertEqual(report.window_violations, 0)
        themes = [it.theme for it in report.items]
        self.assertEqual(self.mixer.evaluate_window_violations(themes, 3, 1), 0)
        self.assertTrue(any(it.diversity_deferred for it in report.items))

    def test_respects_hamilton_theme_quota_buckets_when_pool_sufficient(self) -> None:
        items = [
            _make_arbitrated("c1", "calligraphy", "editorial", 90.0, 0.80),
            _make_arbitrated("c2", "calligraphy", "editorial", 88.0, 0.78),
            _make_arbitrated("c3", "calligraphy", "editorial", 86.0, 0.76),
            _make_arbitrated("b1", "bronze", "editorial", 85.0, 0.75),
            _make_arbitrated("b2", "bronze", "editorial", 82.0, 0.70),
            _make_arbitrated("k1", "ceramic", "editorial", 75.0, 0.60),
            _make_arbitrated("d1", "digital_art", "editorial", 72.0, 0.58),
        ]
        policy, alloc = _make_policy(total_slots=6, window_size=3, max_per_theme=1)
        summary = CrowdArbitrationSummary(1, tuple(items), (), 0, {})
        report = self.mixer.mix_exhibits(summary, policy, alloc)
        self.assertEqual(report.actual_theme_counts, alloc.allocations)
        self.assertEqual(len(report.overflow_items), 1)

    def test_single_item_channel_calibration_is_neutral_and_bounded(self) -> None:
        item = _make_arbitrated("solo_spatial", "bronze", "spatial_nearby", 3.5, 0.50)
        calibrated, stats = self.mixer.calibrate_channels([item])
        self.assertEqual(len(stats), 1)
        self.assertGreaterEqual(calibrated["solo_spatial"], 0.35)
        self.assertLessEqual(calibrated["solo_spatial"], 0.65)

    def test_single_theme_scarcity_degrades_gracefully_and_counts_violations(self) -> None:
        items = [
            _make_arbitrated("b1", "bronze", "editorial", 90.0, 0.7),
            _make_arbitrated("b2", "bronze", "editorial", 80.0, 0.6),
            _make_arbitrated("b3", "bronze", "editorial", 70.0, 0.5),
        ]
        policy, alloc = _make_policy(total_slots=3, window_size=3, max_per_theme=1)
        summary = CrowdArbitrationSummary(1, tuple(items), (), 0, {})
        report = self.mixer.mix_exhibits(summary, policy, alloc)
        self.assertEqual(len(report.items), 3)
        self.assertGreater(report.window_violations, 0)

    def test_empty_arbitration_summary_returns_empty_mix_report(self) -> None:
        policy, alloc = _make_policy(total_slots=6)
        summary = CrowdArbitrationSummary(1, (), (), 0, {})
        report = self.mixer.mix_exhibits(summary, policy, alloc)
        self.assertEqual(report.items, ())
        self.assertEqual(report.window_violations, 0)

    def test_tied_raw_scores_receive_identical_calibrated_score(self) -> None:
        items = [
            _make_arbitrated("t1", "bronze", "editorial", 80.0, 0.5),
            _make_arbitrated("t2", "ceramic", "editorial", 80.0, 0.5),
            _make_arbitrated("t3", "calligraphy", "editorial", 80.0, 0.5),
        ]
        calibrated, _ = self.mixer.calibrate_channels(items)
        self.assertAlmostEqual(calibrated["t1"], calibrated["t2"], places=9)
        self.assertAlmostEqual(calibrated["t2"], calibrated["t3"], places=9)


if __name__ == "__main__":
    unittest.main()
