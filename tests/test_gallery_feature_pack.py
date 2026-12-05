"""Unit tests for M1 gallery_feature_pack."""

from __future__ import annotations

import math
import unittest

from exhibit_feed_rank.gallery_feature_pack import (
    FEATURE_NAMES,
    ExhibitCandidate,
    GalleryFeaturePackService,
    VisitorContext,
)


def _make_candidate(
    exhibit_id: str = "exh_01",
    theme: str = "calligraphy",
    hall_id: str = "hall_east_01",
    **overrides,
) -> ExhibitCandidate:
    base = {
        "exhibit_id": exhibit_id,
        "title": f"Exhibit {exhibit_id}",
        "theme": theme,
        "hall_id": hall_id,
        "recall_channel": "editorial",
        "channel_raw_score": 85.0,
        "historical_ctr": 0.22,
        "booking_rate": 0.36,
        "avg_dwell_minutes": 40.0,
        "walk_minutes_from_gate": 6.0,
        "days_to_close": 10.0,
        "days_since_open": 12.0,
        "daily_impressions": 2200,
        "hall_live_visitors": 70,
        "hall_capacity": 150,
        "is_emergency_closed": False,
        "curator_priority_tier": 1,
        "requires_timed_entry": False,
        "audio_guide_available": True,
    }
    base.update(overrides)
    return ExhibitCandidate(**base)


class TestGalleryFeaturePack(unittest.TestCase):
    def setUp(self) -> None:
        self.service = GalleryFeaturePackService(recency_decay=0.82)

    def test_single_vs_mixed_length_padded_batch_invariance(self) -> None:
        """single-visitor packing must equal variable-length padded batch packing within 1e-9."""
        short_visitor = VisitorContext(
            visitor_id="vis_short",
            preferred_themes=("bronze",),
            recent_theme_history=("bronze",),
            recent_dwell_minutes=(42.0,),
            max_walk_minutes=15.0,
            is_member=True,
        )
        long_visitor = VisitorContext(
            visitor_id="vis_long",
            preferred_themes=("calligraphy", "ceramic"),
            recent_theme_history=(
                "calligraphy",
                "ceramic",
                "digital_art",
                "calligraphy",
                "bronze",
                "ceramic",
                "calligraphy",
            ),
            recent_dwell_minutes=(25.0, 30.0, 18.0, 52.0, 40.0, 28.0, 46.0),
            max_walk_minutes=20.0,
            is_member=False,
        )
        cold_visitor = VisitorContext(
            visitor_id="vis_cold",
            preferred_themes=(),
            recent_theme_history=(),
            recent_dwell_minutes=(),
        )
        candidates = [
            _make_candidate("exh_a", theme="bronze"),
            _make_candidate("exh_b", theme="calligraphy"),
            _make_candidate("exh_c", theme="ceramic"),
        ]

        batched = self.service.pack_mixed_batch(
            [short_visitor, long_visitor, cold_visitor],
            [candidates, candidates, candidates],
        )
        self.assertEqual(batched[0].padding_width, 7)
        self.assertEqual(batched[2].padding_width, 7)

        drift = self.service.max_batch_parity_drift(
            [short_visitor, long_visitor, cold_visitor],
            [candidates, candidates, candidates],
        )
        self.assertLessEqual(drift, 1e-9)

        single_short = self.service.pack_visitor_candidates(short_visitor, candidates)
        self.assertEqual(single_short.vectors[0].history_length, batched[0].vectors[0].history_length)
        self.assertAlmostEqual(
            single_short.vectors[0].mask_weight_sum,
            batched[0].vectors[0].mask_weight_sum,
            places=9,
        )

    def test_empty_candidates_safe_semantics(self) -> None:
        """empty candidate list returns structured empty result without raising."""
        visitor = VisitorContext(visitor_id="vis_empty")
        result = self.service.pack_visitor_candidates(visitor, [])
        self.assertTrue(result.is_empty)
        self.assertEqual(result.vectors, ())
        self.assertEqual(result.empty_reason, "no_candidates_supplied")

    def test_all_invalid_candidates_returns_safe_empty(self) -> None:
        """candidates missing exhibit_id or hall_id are dropped safely into empty envelope."""
        visitor = VisitorContext(visitor_id="vis_dirty")
        bad_candidates = [
            _make_candidate(exhibit_id="", hall_id="hall_east_01"),
            _make_candidate(exhibit_id="exh_no_hall", hall_id=""),
        ]
        result = self.service.pack_visitor_candidates(visitor, bad_candidates)
        self.assertTrue(result.is_empty)
        self.assertEqual(len(result.dropped_invalid_ids), 2)
        self.assertEqual(result.empty_reason, "all_candidates_invalid_or_dropped")

    def test_duplicate_exhibit_ids_are_deduplicated(self) -> None:
        visitor = VisitorContext(visitor_id="vis_dedup")
        cands = [
            _make_candidate("exh_dup", theme="bronze"),
            _make_candidate("exh_dup", theme="ceramic"),
        ]
        result = self.service.pack_visitor_candidates(visitor, cands)
        self.assertEqual(len(result.vectors), 1)
        self.assertIn("exh_dup#dup", result.dropped_invalid_ids)

    def test_nan_inf_and_out_of_range_metrics_sanitized_with_flags(self) -> None:
        visitor = VisitorContext(visitor_id="vis_nan")
        dirty = _make_candidate(
            "exh_weird",
            historical_ctr=float("nan"),
            booking_rate=2.5,
            avg_dwell_minutes=-20.0,
            channel_raw_score=float("inf"),
        )
        result = self.service.pack_visitor_candidates(visitor, [dirty])
        vec = result.vectors[0]
        self.assertEqual(len(vec.numeric_features), len(FEATURE_NAMES))
        self.assertTrue(all(math.isfinite(x) for x in vec.numeric_features))
        self.assertIn("missing_ctr_stats", vec.quality_flags)
        self.assertIn("missing_booking_stats_clamped", vec.quality_flags)
        self.assertIn("missing_channel_score", vec.quality_flags)

    def test_theme_alias_normalization_and_preference_hit(self) -> None:
        visitor = VisitorContext(
            visitor_id="vis_alias",
            preferred_themes=("porcelain",),
            recent_theme_history=("ink", "porcelain"),
            recent_dwell_minutes=(30.0, 50.0),
        )
        cand = _make_candidate("exh_cer", theme="porcelain")
        result = self.service.pack_visitor_candidates(visitor, [cand])
        vec = result.vectors[0]
        fmap = vec.feature_map()
        self.assertEqual(vec.theme, "ceramic")
        self.assertEqual(fmap["theme_pref_hit"], 1.0)
        self.assertGreater(fmap["masked_theme_affinity"], 0.5)

    def test_empty_batch_returns_empty_list(self) -> None:
        self.assertEqual(self.service.pack_mixed_batch([], []), [])


if __name__ == "__main__":
    unittest.main()
