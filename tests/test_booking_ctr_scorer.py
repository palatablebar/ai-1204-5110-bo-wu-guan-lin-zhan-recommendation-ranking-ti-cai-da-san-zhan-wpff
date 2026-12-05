"""Unit tests for M2 booking_ctr_scorer."""

from __future__ import annotations

import math
import unittest

from exhibit_feed_rank.booking_ctr_scorer import (
    BookingCtrScorerService,
    CtrModelConfig,
)
from exhibit_feed_rank.gallery_feature_pack import (
    ExhibitCandidate,
    GalleryFeaturePackService,
    VisitorContext,
)


class TestBookingCtrScorer(unittest.TestCase):
    def setUp(self) -> None:
        self.packer = GalleryFeaturePackService()
        self.scorer = BookingCtrScorerService(
            CtrModelConfig(
                temperature=1.35,
                min_confidence=0.56,
                max_normalized_entropy=0.96,
                fallback_prior=0.14,
            )
        )

    def _sample_candidate(self, exhibit_id: str, **overrides) -> ExhibitCandidate:
        base = {
            "exhibit_id": exhibit_id,
            "title": exhibit_id,
            "theme": "calligraphy",
            "hall_id": "hall_east_01",
            "recall_channel": "editorial",
            "channel_raw_score": 80.0,
            "historical_ctr": 0.25,
            "booking_rate": 0.44,
            "avg_dwell_minutes": 42.0,
            "walk_minutes_from_gate": 6.0,
            "days_to_close": 5.0,
            "days_since_open": 20.0,
            "daily_impressions": 3000,
            "hall_live_visitors": 70,
            "hall_capacity": 180,
            "curator_priority_tier": 1,
            "audio_guide_available": True,
        }
        base.update(overrides)
        return ExhibitCandidate(**base)

    def test_extreme_logits_sigmoid_and_softmax_numerical_stability(self) -> None:
        """extreme logits (±10000) never raise OverflowError and produce valid finite probabilities."""
        self.assertAlmostEqual(self.scorer.sigmoid(10000.0), 1.0, places=9)
        self.assertAlmostEqual(self.scorer.sigmoid(-10000.0), 0.0, places=9)
        self.assertAlmostEqual(self.scorer.sigmoid(0.0), 0.5, places=9)

        probs_pos = self.scorer.softmax([10000.0, 9999.0, -10000.0], temperature=1.0)
        self.assertEqual(len(probs_pos), 3)
        self.assertTrue(all(math.isfinite(p) for p in probs_pos))
        self.assertAlmostEqual(sum(probs_pos), 1.0, places=9)
        self.assertGreater(probs_pos[0], probs_pos[1])
        self.assertEqual(probs_pos[2], 0.0)

        probs_neg = self.scorer.softmax([-10000.0, -10001.0, -10005.0], temperature=0.5)
        self.assertTrue(all(math.isfinite(p) for p in probs_neg))
        self.assertAlmostEqual(sum(probs_neg), 1.0, places=9)

    def test_empty_softmax_and_empty_pack_report(self) -> None:
        self.assertEqual(self.scorer.softmax([]), [])
        visitor = VisitorContext(visitor_id="vis_none")
        empty_pack = self.packer.pack_visitor_candidates(visitor, [])
        report = self.scorer.score_packed_features(empty_pack)
        self.assertTrue(report.empty_input)
        self.assertEqual(report.scored_items, ())
        self.assertEqual(report.softmax_checksum, 0.0)

    def test_temperature_scaled_abstention_on_uncertain_and_degraded_inputs(self) -> None:
        """low-confidence near-0.5 logits and degraded feature inputs trigger abstention fallback."""
        visitor = VisitorContext(visitor_id="vis_cal", preferred_themes=("calligraphy",))
        degraded_cand = self._sample_candidate(
            "exh_degraded",
            historical_ctr=None,
            booking_rate=None,
            channel_raw_score=None,
        )
        # Configure high temperature to push borderline logit into uncertain band
        strict_scorer = BookingCtrScorerService(
            CtrModelConfig(
                temperature=3.0,
                min_confidence=0.65,
                max_normalized_entropy=0.90,
                fallback_prior=0.14,
            )
        )
        uncertain_cand = self._sample_candidate(
            "exh_borderline",
            historical_ctr=0.16,
            booking_rate=0.25,
            theme="bronze",
            curator_priority_tier=0,
        )
        pack = self.packer.pack_visitor_candidates(visitor, [degraded_cand, uncertain_cand])
        report = strict_scorer.score_packed_features(pack)

        by_id = {item.exhibit_id: item for item in report.scored_items}
        self.assertTrue(by_id["exh_degraded"].abstained)
        self.assertEqual(by_id["exh_degraded"].booking_prob, 0.14)
        self.assertIn("degraded_feature_inputs", by_id["exh_degraded"].abstention_reason or "")

        self.assertTrue(by_id["exh_borderline"].abstained)
        self.assertEqual(by_id["exh_borderline"].booking_prob, 0.14)
        self.assertEqual(report.abstained_count, 2)

    def test_temperature_calibration_reduces_overconfident_nll_and_ece(self) -> None:
        """fitting temperature on overconfident logits improves both NLL and ECE."""
        # Overconfident raw logits (scale 4.0) with ~75% true positive rate on positive logits
        logits = [4.0, 4.0, 4.0, 4.0, -4.0, -4.0, -4.0, -4.0] * 4
        labels = [1, 1, 1, 0, 0, 0, 0, 1] * 4
        fit = self.scorer.calibrate_temperature(logits, labels)
        self.assertGreater(fit.best_temperature, 1.5)
        self.assertLess(fit.calibrated_nll, fit.raw_nll)
        self.assertLess(fit.ece_after, fit.ece_before)

    def test_high_affinity_exhibit_scores_above_low_affinity(self) -> None:
        visitor = VisitorContext(
            visitor_id="vis_pref",
            preferred_themes=("calligraphy",),
            recent_theme_history=("calligraphy", "calligraphy"),
            recent_dwell_minutes=(45.0, 40.0),
            is_member=True,
        )
        strong = self._sample_candidate(
            "exh_strong",
            theme="calligraphy",
            historical_ctr=0.32,
            booking_rate=0.52,
            curator_priority_tier=2,
        )
        weak = self._sample_candidate(
            "exh_weak",
            theme="digital_art",
            historical_ctr=0.04,
            booking_rate=0.06,
            curator_priority_tier=0,
            audio_guide_available=False,
        )
        pack = self.packer.pack_visitor_candidates(visitor, [strong, weak])
        report = self.scorer.score_packed_features(pack)
        by_id = {it.exhibit_id: it for it in report.scored_items}
        self.assertGreater(by_id["exh_strong"].raw_logit, by_id["exh_weak"].raw_logit)
        self.assertGreater(by_id["exh_strong"].ranking_attention_weight, by_id["exh_weak"].ranking_attention_weight)
        self.assertAlmostEqual(report.softmax_checksum, 1.0, places=9)

    def test_invalid_temperature_rejected(self) -> None:
        with self.assertRaises(ValueError):
            BookingCtrScorerService(CtrModelConfig(temperature=0.0))
        with self.assertRaises(ValueError):
            self.scorer.softmax([1.0, 2.0], temperature=-0.5)

    def test_from_mapping_factory_overrides_temperature(self) -> None:
        svc = BookingCtrScorerService.from_mapping({"temperature": 1.8, "fallback_prior": 0.11})
        self.assertEqual(svc.config.temperature, 1.8)
        self.assertEqual(svc.config.fallback_prior, 0.11)


if __name__ == "__main__":
    unittest.main()
