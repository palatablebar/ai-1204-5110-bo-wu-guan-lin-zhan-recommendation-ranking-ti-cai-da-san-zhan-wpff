"""Unit tests for M3 crowd_cap_arbiter."""

from __future__ import annotations

import unittest

from exhibit_feed_rank.booking_ctr_scorer import BookingCtrScorerService
from exhibit_feed_rank.crowd_cap_arbiter import (
    ArbitrationAction,
    CrowdCapArbiterService,
    RulePriority,
)
from exhibit_feed_rank.crowd_cap_arbiter.arbiter import DEFAULT_RULES
from exhibit_feed_rank.curator_quota_book.contracts import GalleryQuotaPolicy
from exhibit_feed_rank.gallery_feature_pack import (
    ExhibitCandidate,
    GalleryFeaturePackService,
    VisitorContext,
)


def _policy(version: int = 1, hall_caps: dict[str, int] | None = None) -> GalleryQuotaPolicy:
    return GalleryQuotaPolicy(
        policy_id="museum-test",
        version=version,
        total_slots=8,
        window_size=3,
        max_per_theme_in_window=1,
        hall_caps=hall_caps
        or {
            "hall_east_01": 180,
            "hall_west_02": 120,
        },
        theme_weights={"calligraphy": 0.5, "bronze": 0.5},
        updated_by="tester",
        updated_at="2026-01-01T00:00:00+00:00",
        reason="test",
    )


class TestCrowdCapArbiter(unittest.TestCase):
    def setUp(self) -> None:
        self.packer = GalleryFeaturePackService()
        self.scorer = BookingCtrScorerService()
        self.arbiter = CrowdCapArbiterService()
        self.visitor = VisitorContext(
            visitor_id="vis_arb",
            preferred_themes=("calligraphy", "bronze"),
            max_walk_minutes=15.0,
            party_size=2,
        )

    def _score_one(self, cand: ExhibitCandidate):
        pack = self.packer.pack_visitor_candidates(self.visitor, [cand])
        return self.scorer.score_packed_features(pack).scored_items[0]

    def _cand(self, exhibit_id: str, **overrides) -> ExhibitCandidate:
        base = {
            "exhibit_id": exhibit_id,
            "title": exhibit_id,
            "theme": "bronze",
            "hall_id": "hall_west_02",
            "recall_channel": "editorial",
            "channel_raw_score": 90.0,
            "historical_ctr": 0.28,
            "booking_rate": 0.45,
            "avg_dwell_minutes": 40.0,
            "walk_minutes_from_gate": 6.0,
            "days_to_close": 5.0,
            "days_since_open": 20.0,
            "daily_impressions": 3000,
            "hall_live_visitors": 60,
            "hall_capacity": 120,
            "is_emergency_closed": False,
            "curator_priority_tier": 0,
            "requires_timed_entry": False,
            "audio_guide_available": True,
        }
        base.update(overrides)
        return ExhibitCandidate(**base)

    def test_fire_code_cap_veto_overrides_curator_pin_conflict(self) -> None:
        """P1 fire-code hall cap veto strictly overrides P4 curator mandatory pin."""
        cand = self._cand(
            "exh_cap_conflict",
            hall_id="hall_west_02",
            hall_live_visitors=122,
            hall_capacity=120,
            curator_priority_tier=2,
        )
        scored = self._score_one(cand)
        result = self.arbiter.evaluate_single(scored, _policy(), party_size=2, max_walk_minutes=15.0)
        self.assertEqual(result.decision.action, ArbitrationAction.VETO)
        self.assertEqual(result.decision.winning_rule, "P1_FIRE_CODE_HALL_CAP")
        self.assertTrue(result.decision.conflict_resolved)
        triggered_names = {r.rule_name for r in result.decision.triggered_rules}
        self.assertIn("P1_FIRE_CODE_HALL_CAP", triggered_names)
        self.assertIn("P4_CURATOR_MANDATORY_PIN", triggered_names)

    def test_rule_registration_order_invariance(self) -> None:
        """reversing rule evaluation order produces identical priority conflict winner."""
        cand = self._cand(
            "exh_order_check",
            hall_id="hall_east_01",
            is_emergency_closed=True,
            hall_live_visitors=200,
            hall_capacity=180,
            curator_priority_tier=2,
        )
        scored = self._score_one(cand)
        forward = CrowdCapArbiterService(rules=DEFAULT_RULES).evaluate_single(scored, _policy())
        reversed_arb = CrowdCapArbiterService(rules=list(reversed(DEFAULT_RULES))).evaluate_single(scored, _policy())
        self.assertEqual(forward.decision.winning_rule, "P0_EMERGENCY_CLOSURE")
        self.assertEqual(reversed_arb.decision.winning_rule, forward.decision.winning_rule)
        self.assertEqual(reversed_arb.decision.winning_priority, int(RulePriority.P0_EMERGENCY_CLOSURE))
        self.assertEqual(reversed_arb.decision.action, ArbitrationAction.VETO)

    def test_policy_hall_cap_tightening_propagates_to_veto(self) -> None:
        cand = self._cand(
            "exh_live_cap",
            hall_id="hall_east_01",
            hall_live_visitors=110,
            hall_capacity=180,
        )
        scored = self._score_one(cand)
        pol_v1 = _policy(version=1, hall_caps={"hall_east_01": 180})
        pol_v2 = _policy(version=2, hall_caps={"hall_east_01": 100})

        res_v1 = self.arbiter.evaluate_single(scored, pol_v1, party_size=2)
        res_v2 = self.arbiter.evaluate_single(scored, pol_v2, party_size=2)
        self.assertEqual(res_v1.decision.action, ArbitrationAction.ALLOW)
        self.assertEqual(res_v1.decision.policy_version, 1)
        self.assertEqual(res_v2.decision.action, ArbitrationAction.VETO)
        self.assertEqual(res_v2.decision.policy_version, 2)
        self.assertEqual(res_v2.decision.effective_hall_cap, 100)

    def test_expired_exhibit_is_vetoed_even_when_curator_pinned(self) -> None:
        cand = self._cand("exh_expired", days_to_close=0.0, curator_priority_tier=2)
        scored = self._score_one(cand)
        res = self.arbiter.evaluate_single(scored, _policy())
        self.assertEqual(res.decision.action, ArbitrationAction.VETO)
        self.assertEqual(res.decision.winning_rule, "P2_EXPIRED_EXHIBIT_LOCK")
        self.assertTrue(res.decision.conflict_resolved)

    def test_timed_entry_headroom_veto_for_large_party(self) -> None:
        cand = self._cand(
            "exh_timed",
            hall_id="hall_west_02",
            hall_live_visitors=114,
            hall_capacity=120,
            requires_timed_entry=True,
        )
        scored = self._score_one(cand)
        # 114 / 120 = 95% >= 92%, remaining = 6, party_size = 5 > remaining // 2 (3)
        res = self.arbiter.evaluate_single(scored, _policy(), party_size=5)
        self.assertEqual(res.decision.action, ArbitrationAction.VETO)
        self.assertEqual(res.decision.winning_rule, "P3_TIMED_ENTRY_HEADROOM_VETO")

    def test_curator_pin_promotes_when_no_safety_rule_violated(self) -> None:
        cand = self._cand(
            "exh_promote",
            hall_id="hall_east_01",
            hall_live_visitors=50,
            hall_capacity=180,
            curator_priority_tier=2,
        )
        scored = self._score_one(cand)
        res = self.arbiter.evaluate_single(scored, _policy(), party_size=1)
        self.assertEqual(res.decision.action, ArbitrationAction.PROMOTE)
        self.assertGreater(res.decision.adjusted_score, scored.booking_prob)

    def test_walk_distance_penalty_demotes_far_hall(self) -> None:
        cand = self._cand(
            "exh_far",
            walk_minutes_from_gate=28.0,
            hall_live_visitors=30,
        )
        scored = self._score_one(cand)
        res = self.arbiter.evaluate_single(scored, _policy(), max_walk_minutes=12.0)
        self.assertEqual(res.decision.action, ArbitrationAction.DEMOTE)
        self.assertEqual(res.decision.winning_rule, "P6_WALK_DISTANCE_PENALTY")
        self.assertLess(res.decision.adjusted_score, scored.booking_prob)


if __name__ == "__main__":
    unittest.main()
