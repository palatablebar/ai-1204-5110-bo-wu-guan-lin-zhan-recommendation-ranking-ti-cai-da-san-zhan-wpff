"""Data contracts for M2 booking_ctr_scorer."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from exhibit_feed_rank.gallery_feature_pack.contracts import ExhibitCandidate


@dataclass(frozen=True)
class CtrModelConfig:
    feature_weights: tuple[float, ...] = (
        2.15,   # hist_ctr_clamped
        2.45,   # booking_rate_clamped
        0.72,   # theme_pref_hit
        0.88,   # masked_theme_affinity
        0.46,   # masked_dwell_ratio
        0.38,   # walk_comfort_score
        0.32,   # hall_headroom_ratio
        0.41,   # closing_pressure_hint
        0.24,   # freshness_hint
        0.29,   # member_timed_entry_fit
        0.18,   # audio_guide_bonus
        0.35,   # curator_tier_norm
    )
    bias: float = -2.35
    interaction_weight: float = 0.55
    temperature: float = 1.35
    min_confidence: float = 0.56
    max_normalized_entropy: float = 0.96
    fallback_prior: float = 0.14


@dataclass(frozen=True)
class ScoredExhibit:
    exhibit_id: str
    theme: str
    hall_id: str
    recall_channel: str
    channel_raw_score: float
    raw_logit: float
    calibrated_logit: float
    booking_prob: float
    ranking_attention_weight: float
    uncertainty_entropy: float
    abstained: bool
    abstention_reason: str | None
    quality_flags: tuple[str, ...]
    candidate: ExhibitCandidate | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "exhibit_id": self.exhibit_id,
            "theme": self.theme,
            "hall_id": self.hall_id,
            "recall_channel": self.recall_channel,
            "channel_raw_score": round(self.channel_raw_score, 6),
            "raw_logit": round(self.raw_logit, 6),
            "calibrated_logit": round(self.calibrated_logit, 6),
            "booking_prob": round(self.booking_prob, 6),
            "ranking_attention_weight": round(self.ranking_attention_weight, 6),
            "uncertainty_entropy": round(self.uncertainty_entropy, 6),
            "abstained": self.abstained,
            "abstention_reason": self.abstention_reason,
            "quality_flags": list(self.quality_flags),
        }


@dataclass(frozen=True)
class CtrBatchScoreReport:
    visitor_id: str
    scored_items: tuple[ScoredExhibit, ...]
    abstained_count: int
    mean_booking_prob: float
    temperature_used: float
    softmax_checksum: float
    empty_input: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "visitor_id": self.visitor_id,
            "scored_count": len(self.scored_items),
            "abstained_count": self.abstained_count,
            "mean_booking_prob": round(self.mean_booking_prob, 6),
            "temperature_used": round(self.temperature_used, 6),
            "softmax_checksum": round(self.softmax_checksum, 6),
            "empty_input": self.empty_input,
            "scored_items": [item.to_dict() for item in self.scored_items],
        }


@dataclass(frozen=True)
class TemperatureFitReport:
    best_temperature: float
    raw_nll: float
    calibrated_nll: float
    ece_before: float
    ece_after: float
    sample_size: int
