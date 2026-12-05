"""Unit tests for M8 revisit_fatigue_guard.

Covers the four business rulings demanded by the spec:
  1. Recently visited *regular* exhibits receive recency fatigue decay.
  2. Imminent-closing blockbuster exhibits are fatigue-exempt and keep a front rank.
  3. Exhibits whose dwell+walk exceeds remaining open time never rank ahead of feasible ones.
  4. Deterministic, window-preserving, no-veto re-ranking with contiguous positions.
"""

from __future__ import annotations

import math
import unittest

from exhibit_feed_rank.booking_ctr_scorer.contracts import ScoredExhibit
from exhibit_feed_rank.closing_decay_boost.contracts import (
    ClosingScheduleResult,
    ScheduleRankedExhibit,
)
from exhibit_feed_rank.crowd_cap_arbiter.contracts import (
    ArbitratedExhibit,
    ArbitrationAction,
    ArbitrationDecision,
)
from exhibit_feed_rank.gallery_feature_pack.contracts import ExhibitCandidate, VisitorContext
from exhibit_feed_rank.revisit_fatigue_guard import (
    RevisitFatigueConfig,
    RevisitFatigueGuardService,
)
from exhibit_feed_rank.revisit_fatigue_guard.fatigue_guard import (
    compute_fatigue_penalty,
    is_closing_blockbuster,
    remaining_open_minutes,
)
from exhibit_feed_rank.theme_window_mixer.contracts import MixedExhibitItem


def _make_schedule_item(
    exhibit_id: str,
    theme: str,
    final_schedule_score: float,
    days_to_close: float,
    avg_dwell: float,
    walk_minutes: float,
    curator_tier: int = 0,
    policy_version: int = 1,
) -> ScheduleRankedExhibit:
    cand = ExhibitCandidate(
        exhibit_id=exhibit_id,
        title=f"Title {exhibit_id}",
        theme=theme,
        hall_id="hall_east_01",
        recall_channel="editorial",
        channel_raw_score=80.0,
        historical_ctr=0.20,
        booking_rate=0.35,
        avg_dwell_minutes=avg_dwell,
        walk_minutes_from_gate=walk_minutes,
        days_to_close=days_to_close,
        days_since_open=20.0,
        daily_impressions=4000,
        hall_live_visitors=50,
        hall_capacity=180,
        curator_priority_tier=curator_tier,
    )
    scored = ScoredExhibit(
        exhibit_id=exhibit_id,
        theme=theme,
        hall_id="hall_east_01",
        recall_channel="editorial",
        channel_raw_score=80.0,
        raw_logit=0.4,
        calibrated_logit=0.3,
        booking_prob=0.4,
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
        adjusted_score=final_schedule_score,
        effective_hall_cap=180,
        hall_live_visitors=50,
        hall_occupancy_ratio=50 / 180.0,
        policy_version=policy_version,
        reason="ok",
    )
    mixed = MixedExhibitItem(
        slot_index=1,
        exhibit_id=exhibit_id,
        theme=theme,
        hall_id="hall_east_01",
        recall_channel="editorial",
        raw_channel_score=80.0,
        calibrated_channel_score=0.5,
        arbitrated_ctr_score=final_schedule_score,
        blended_score=final_schedule_score,
        window_theme_count=1,
        quota_bucket_used=1,
        quota_bucket_limit=2,
        diversity_deferred=False,
        policy_version=policy_version,
        arbitrated=ArbitratedExhibit(scored=scored, decision=decision),
    )
    return ScheduleRankedExhibit(
        rank_position=0,
        exhibit_id=exhibit_id,
        title=f"Title {exhibit_id}",
        theme=theme,
        hall_id="hall_east_01",
        recall_channel="editorial",
        base_mixed_score=final_schedule_score,
        closing_boost=0.0,
        cold_start_boost=0.0,
        final_schedule_score=final_schedule_score,
        days_to_close=days_to_close,
        days_since_open=20.0,
        daily_impressions=4000,
        is_closing_soon=days_to_close <= 14.0,
        is_cold_start_protected=False,
        policy_version=policy_version,
        mixed_item=mixed,
    )


def _schedule(items: list[ScheduleRankedExhibit], window_size: int = 3) -> ClosingScheduleResult:
    positioned = tuple(
        ScheduleRankedExhibit(
            rank_position=idx,
            exhibit_id=it.exhibit_id,
            title=it.title,
            theme=it.theme,
            hall_id=it.hall_id,
            recall_channel=it.recall_channel,
            base_mixed_score=it.base_mixed_score,
            closing_boost=it.closing_boost,
            cold_start_boost=it.cold_start_boost,
            final_schedule_score=it.final_schedule_score,
            days_to_close=it.days_to_close,
            days_since_open=it.days_since_open,
            daily_impressions=it.daily_impressions,
            is_closing_soon=it.is_closing_soon,
            is_cold_start_protected=it.is_cold_start_protected,
            policy_version=it.policy_version,
            mixed_item=it.mixed_item,
        )
        for idx, it in enumerate(items, start=1)
    )
    return ClosingScheduleResult(
        policy_version=1,
        ranked_items=positioned,
        closing_soon_count=sum(1 for it in positioned if it.is_closing_soon),
        cold_start_protected_count=0,
        window_preserved=True,
        window_size=window_size,
        max_per_theme_in_window=1,
        total_slots=len(positioned),
        cold_start_promoted_ids=(),
    )


class TestFatiguePenaltyCurve(unittest.TestCase):
    def setUp(self) -> None:
        self.config = RevisitFatigueConfig(
            fatigue_half_life_positions=2.0,
            fatigue_max_penalty=0.4,
        )

    def test_penalty_strongest_for_most_recent_and_decays_geometrically(self) -> None:
        p0 = compute_fatigue_penalty(0, self.config)
        p1 = compute_fatigue_penalty(1, self.config)
        p2 = compute_fatigue_penalty(2, self.config)
        self.assertAlmostEqual(p0, 0.4)
        self.assertAlmostEqual(p1, 0.4 * (0.5 ** 0.5))
        self.assertAlmostEqual(p2, 0.2)
        self.assertGreater(p0, p1)
        self.assertGreater(p1, p2)

    def test_penalty_is_capped_and_non_negative(self) -> None:
        for position in range(-2, 12):
            penalty = compute_fatigue_penalty(position, self.config)
            self.assertGreaterEqual(penalty, 0.0)
            self.assertLessEqual(penalty, self.config.fatigue_max_penalty)
        self.assertEqual(compute_fatigue_penalty(-1, self.config), 0.0)

    def test_remaining_open_minutes_from_entry_and_close(self) -> None:
        visitor = VisitorContext(
            visitor_id="v1",
            gate_entry_hour=15.5,
            gallery_close_hour=17.0,
        )
        self.assertAlmostEqual(remaining_open_minutes(visitor, self.config), 90.0)

    def test_remaining_open_minutes_fallback_without_moments(self) -> None:
        visitor = VisitorContext(visitor_id="v1")
        self.assertEqual(
            remaining_open_minutes(visitor, self.config),
            self.config.default_remaining_open_minutes,
        )

    def test_remaining_open_minutes_non_positive_window_is_zero(self) -> None:
        visitor = VisitorContext(
            visitor_id="v1",
            gate_entry_hour=18.0,
            gallery_close_hour=17.0,
        )
        self.assertEqual(remaining_open_minutes(visitor, self.config), 0.0)


class TestBlockbusterClassification(unittest.TestCase):
    def setUp(self) -> None:
        self.config = RevisitFatigueConfig(
            blockbuster_urgent_days=7.0,
            blockbuster_tier_threshold=1,
        )

    def test_closing_horizon_and_tier_must_both_match(self) -> None:
        urgent_pin = _make_schedule_item("exh_a", "bronze", 0.9, days_to_close=3.0, avg_dwell=30, walk_minutes=5, curator_tier=2)
        urgent_regular = _make_schedule_item("exh_b", "bronze", 0.9, days_to_close=3.0, avg_dwell=30, walk_minutes=5, curator_tier=0)
        far_pin = _make_schedule_item("exh_c", "bronze", 0.9, days_to_close=30.0, avg_dwell=30, walk_minutes=5, curator_tier=2)
        self.assertTrue(is_closing_blockbuster(urgent_pin, self.config))
        self.assertFalse(is_closing_blockbuster(urgent_regular, self.config))
        self.assertFalse(is_closing_blockbuster(far_pin, self.config))

    def test_closed_exhibit_is_not_blockbuster(self) -> None:
        closed_pin = _make_schedule_item("exh_d", "bronze", 0.9, days_to_close=0.0, avg_dwell=30, walk_minutes=5, curator_tier=2)
        self.assertFalse(is_closing_blockbuster(closed_pin, self.config))


class TestRevisitFatigueGuardEngine(unittest.TestCase):
    def setUp(self) -> None:
        # 90 minutes remaining: dwell+walk <= 90 feasible, > 90 infeasible.
        self.config = RevisitFatigueConfig(
            fatigue_half_life_positions=1.5,
            fatigue_max_penalty=0.35,
            blockbuster_urgent_days=7.0,
            blockbuster_tier_threshold=1,
            default_remaining_open_minutes=240.0,
        )
        self.service = RevisitFatigueGuardService(self.config)
        self.visitor = VisitorContext(
            visitor_id="vis_fatigue",
            recent_exhibit_ids=("exh_seen_regular", "exh_seen_blockbuster"),
            gate_entry_hour=15.5,
            gallery_close_hour=17.0,  # 90 minutes
        )

    def test_regular_revisited_exhibit_gets_fatigue_and_demoted(self) -> None:
        # Both feasible; seen regular exhibit starts with the higher M5 score.
        seen_regular = _make_schedule_item(
            "exh_seen_regular", "ceramic", final_schedule_score=0.95,
            days_to_close=25.0, avg_dwell=30.0, walk_minutes=5.0, curator_tier=0,
        )
        fresh = _make_schedule_item(
            "exh_fresh", "digital_art", final_schedule_score=0.80,
            days_to_close=25.0, avg_dwell=30.0, walk_minutes=5.0, curator_tier=0,
        )
        result = self.service.guard_schedule(_schedule([seen_regular, fresh]), self.visitor)
        by_id = {it.exhibit_id: it for it in result.ranked_items}

        seen = by_id["exh_seen_regular"]
        self.assertTrue(seen.is_recently_visited)
        self.assertEqual(seen.revisit_recency_position, 1)
        self.assertGreater(seen.fatigue_penalty, 0.0)
        self.assertAlmostEqual(
            seen.final_guarded_score,
            0.95 - compute_fatigue_penalty(1, self.config),
        )
        self.assertIn("exh_seen_regular", result.fatigued_ids)
        # The fatigue penalty flips the ordering: fresh exhibit now ranks first.
        self.assertEqual(result.ranked_items[0].exhibit_id, "exh_fresh")
        self.assertEqual(seen.rank_position, 2)

    def test_most_recent_visit_receives_strongest_penalty(self) -> None:
        older = _make_schedule_item(
            "exh_seen_regular", "ceramic", 0.90, days_to_close=25.0, avg_dwell=20.0, walk_minutes=5.0,
        )
        newest = _make_schedule_item(
            "exh_seen_blockbuster", "digital_art", 0.90, days_to_close=25.0, avg_dwell=20.0, walk_minutes=5.0,
            curator_tier=0,
        )
        result = self.service.guard_schedule(_schedule([older, newest]), self.visitor)
        by_id = {it.exhibit_id: it for it in result.ranked_items}
        # newest is at recency position 0 (most recent), older at position 1.
        self.assertEqual(by_id["exh_seen_blockbuster"].revisit_recency_position, 0)
        self.assertEqual(by_id["exh_seen_regular"].revisit_recency_position, 1)
        self.assertGreater(
            by_id["exh_seen_blockbuster"].fatigue_penalty,
            by_id["exh_seen_regular"].fatigue_penalty,
        )

    def test_imminent_closing_blockbuster_is_exempt_and_keeps_front_rank(self) -> None:
        blockbuster = _make_schedule_item(
            "exh_seen_blockbuster", "bronze", final_schedule_score=0.93,
            days_to_close=3.0, avg_dwell=30.0, walk_minutes=5.0, curator_tier=2,
        )
        fresh = _make_schedule_item(
            "exh_fresh", "digital_art", final_schedule_score=0.85,
            days_to_close=25.0, avg_dwell=30.0, walk_minutes=5.0, curator_tier=0,
        )
        result = self.service.guard_schedule(_schedule([blockbuster, fresh]), self.visitor)
        by_id = {it.exhibit_id: it for it in result.ranked_items}

        guarded_blockbuster = by_id["exh_seen_blockbuster"]
        self.assertTrue(guarded_blockbuster.is_closing_blockbuster)
        self.assertTrue(guarded_blockbuster.fatigue_exempt)
        self.assertEqual(guarded_blockbuster.fatigue_penalty, 0.0)
        self.assertAlmostEqual(guarded_blockbuster.final_guarded_score, 0.93)
        self.assertIn("exh_seen_blockbuster", result.exempt_blockbuster_ids)
        self.assertNotIn("exh_seen_blockbuster", result.fatigued_ids)
        # Front rank preserved despite being a just-seen exhibit.
        self.assertEqual(result.ranked_items[0].exhibit_id, "exh_seen_blockbuster")

    def test_overtime_exhibit_never_ranks_ahead_of_feasible_one(self) -> None:
        # 30 + 70 = 100 > 90 remaining -> infeasible, even with the top M5 score.
        overtime = _make_schedule_item(
            "exh_overtime", "bronze", final_schedule_score=0.99,
            days_to_close=25.0, avg_dwell=30.0, walk_minutes=70.0, curator_tier=0,
        )
        feasible_a = _make_schedule_item(
            "exh_feasible_a", "ceramic", final_schedule_score=0.70,
            days_to_close=25.0, avg_dwell=30.0, walk_minutes=10.0, curator_tier=0,
        )
        feasible_b = _make_schedule_item(
            "exh_feasible_b", "digital_art", final_schedule_score=0.60,
            days_to_close=25.0, avg_dwell=40.0, walk_minutes=20.0, curator_tier=0,
        )
        result = self.service.guard_schedule(
            _schedule([overtime, feasible_a, feasible_b]), self.visitor
        )
        ordered_ids = [it.exhibit_id for it in result.ranked_items]
        self.assertEqual(result.feasible_count, 2)
        self.assertEqual(result.infeasible_count, 1)
        self.assertEqual(result.infeasible_ids, ("exh_overtime",))
        self.assertEqual(result.feasibility_boundary_index, 2)
        # The hard boundary: overtime exhibit is last, never ahead of any feasible one.
        self.assertEqual(ordered_ids[-1], "exh_overtime")
        self.assertEqual(set(ordered_ids[:2]), {"exh_feasible_a", "exh_feasible_b"})
        for item in result.ranked_items[:2]:
            self.assertTrue(item.is_time_feasible)
        self.assertFalse(result.ranked_items[-1].is_time_feasible)

    def test_overtime_blockbuster_is_demoted_behind_feasible_regulars(self) -> None:
        # A blockbuster cannot buy its way past the hard closing-time feasibility boundary.
        visitor = VisitorContext(
            visitor_id="vis_bb_overtime",
            recent_exhibit_ids=("exh_overtime_bb",),
            gate_entry_hour=15.5,
            gallery_close_hour=17.0,
        )
        overtime_blockbuster = _make_schedule_item(
            "exh_overtime_bb", "bronze", final_schedule_score=0.99,
            days_to_close=2.0, avg_dwell=60.0, walk_minutes=40.0, curator_tier=2,
        )
        feasible_regular = _make_schedule_item(
            "exh_feasible", "ceramic", final_schedule_score=0.55,
            days_to_close=30.0, avg_dwell=30.0, walk_minutes=10.0, curator_tier=0,
        )
        result = self.service.guard_schedule(
            _schedule([overtime_blockbuster, feasible_regular]), visitor
        )
        self.assertEqual(result.ranked_items[0].exhibit_id, "exh_feasible")
        self.assertEqual(result.ranked_items[-1].exhibit_id, "exh_overtime_bb")
        # Exempt from fatigue, but still infeasible and demoted behind feasible items.
        self.assertTrue(result.ranked_items[-1].fatigue_exempt)
        self.assertFalse(result.ranked_items[-1].is_time_feasible)

    def test_no_veto_and_contiguous_positions_with_finite_scores(self) -> None:
        items = [
            _make_schedule_item(f"exh_{i}", theme, 0.5 + i * 0.05, 20.0, 30.0, 10.0)
            for i, theme in enumerate(("bronze", "ceramic", "digital_art", "calligraphy"))
        ]
        result = self.service.guard_schedule(_schedule(items), self.visitor)
        self.assertEqual(len(result.ranked_items), len(items))
        self.assertEqual([it.rank_position for it in result.ranked_items], [1, 2, 3, 4])
        for item in result.ranked_items:
            self.assertTrue(math.isfinite(item.final_guarded_score))
            self.assertEqual(item.policy_version, 1)

    def test_window_diversity_is_preserved_after_guard(self) -> None:
        # Two bronze + two ceramic with window_size=2, max_per_theme=1 requires strict alternation.
        items = [
            _make_schedule_item("exh_b1", "bronze", 0.90, 20.0, 20.0, 5.0),
            _make_schedule_item("exh_b2", "bronze", 0.85, 20.0, 20.0, 5.0),
            _make_schedule_item("exh_c1", "ceramic", 0.80, 20.0, 20.0, 5.0),
            _make_schedule_item("exh_c2", "ceramic", 0.75, 20.0, 20.0, 5.0),
        ]
        result = self.service.guard_schedule(_schedule(items, window_size=2), self.visitor)
        self.assertTrue(result.window_preserved)
        themes = [it.theme for it in result.ranked_items]
        for start in range(len(themes) - 1):
            window = themes[start : start + 2]
            self.assertNotEqual(window[0], window[1])

    def test_empty_schedule_is_safe(self) -> None:
        empty_visitor = VisitorContext(visitor_id="vis_empty")
        result = self.service.guard_schedule(_schedule([]), empty_visitor)
        self.assertEqual(result.ranked_items, ())
        self.assertEqual(result.feasible_count, 0)
        self.assertEqual(result.infeasible_count, 0)
        self.assertTrue(result.window_preserved)
        self.assertIsNone(result.feasibility_boundary_index)
        # Default remaining open time applies when entry/close moments are absent.
        self.assertEqual(result.remaining_open_minutes, 240.0)

    def test_deterministic_ordering_across_repeated_runs(self) -> None:
        items = [
            _make_schedule_item(f"exh_{i}", "ceramic", 0.70, 20.0, 20.0, 5.0)
            for i in range(5)
        ]
        first = self.service.guard_schedule(_schedule(items), self.visitor)
        second = self.service.guard_schedule(_schedule(items), self.visitor)
        self.assertEqual(
            [it.exhibit_id for it in first.ranked_items],
            [it.exhibit_id for it in second.ranked_items],
        )

    def test_missing_time_fields_use_config_fallbacks(self) -> None:
        # Candidate with None dwell/walk falls back to config defaults (30 + 12 = 42 <= 90).
        item = _make_schedule_item("exh_missing", "bronze", 0.8, 20.0, 30.0, 10.0)
        candidate = item.mixed_item.arbitrated.scored.candidate
        object.__setattr__(candidate, "avg_dwell_minutes", None)
        object.__setattr__(candidate, "walk_minutes_from_gate", None)
        result = self.service.guard_schedule(_schedule([item]), self.visitor)
        guarded = result.ranked_items[0]
        self.assertEqual(guarded.dwell_minutes, self.config.default_dwell_minutes)
        self.assertEqual(guarded.walk_minutes, self.config.default_walk_minutes)
        self.assertTrue(guarded.is_time_feasible)


class TestFatigueGuardFromMapping(unittest.TestCase):
    def test_from_mapping_overrides_and_defaults(self) -> None:
        service = RevisitFatigueGuardService.from_mapping(
            {"fatigue_max_penalty": 0.22, "blockbuster_tier_threshold": 2}
        )
        self.assertEqual(service.config.fatigue_max_penalty, 0.22)
        self.assertEqual(service.config.blockbuster_tier_threshold, 2)
        self.assertEqual(service.config.fatigue_half_life_positions, 1.5)

    def test_from_empty_mapping_uses_defaults(self) -> None:
        service = RevisitFatigueGuardService.from_mapping(None)
        default = RevisitFatigueConfig()
        self.assertEqual(service.config, default)


if __name__ == "__main__":
    unittest.main()
