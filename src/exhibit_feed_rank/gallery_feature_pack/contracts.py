"""Data contracts for M1 gallery_feature_pack."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


CANONICAL_THEMES: tuple[str, ...] = (
    "calligraphy",
    "bronze",
    "ceramic",
    "digital_art",
)

FEATURE_NAMES: tuple[str, ...] = (
    "hist_ctr_clamped",
    "booking_rate_clamped",
    "theme_pref_hit",
    "masked_theme_affinity",
    "masked_dwell_ratio",
    "walk_comfort_score",
    "hall_headroom_ratio",
    "closing_pressure_hint",
    "freshness_hint",
    "member_timed_entry_fit",
    "audio_guide_bonus",
    "curator_tier_norm",
)


@dataclass(frozen=True)
class VisitorContext:
    visitor_id: str
    preferred_themes: tuple[str, ...] = ()
    recent_exhibit_ids: tuple[str, ...] = ()
    recent_theme_history: tuple[str, ...] = ()
    recent_dwell_minutes: tuple[float, ...] = ()
    max_walk_minutes: float = 18.0
    is_member: bool = False
    visit_hour: int = 11
    party_size: int = 1
    gate_entry_hour: float | None = None
    gallery_close_hour: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "visitor_id": self.visitor_id,
            "preferred_themes": list(self.preferred_themes),
            "recent_exhibit_ids": list(self.recent_exhibit_ids),
            "recent_theme_history": list(self.recent_theme_history),
            "recent_dwell_minutes": list(self.recent_dwell_minutes),
            "max_walk_minutes": self.max_walk_minutes,
            "is_member": self.is_member,
            "visit_hour": self.visit_hour,
            "party_size": self.party_size,
            "gate_entry_hour": self.gate_entry_hour,
            "gallery_close_hour": self.gallery_close_hour,
        }


@dataclass(frozen=True)
class ExhibitCandidate:
    exhibit_id: str
    title: str
    theme: str
    hall_id: str
    recall_channel: str
    channel_raw_score: float | None
    historical_ctr: float | None
    booking_rate: float | None
    avg_dwell_minutes: float | None
    walk_minutes_from_gate: float | None
    days_to_close: float
    days_since_open: float
    daily_impressions: int
    hall_live_visitors: int
    hall_capacity: int
    is_emergency_closed: bool = False
    curator_priority_tier: int = 0
    requires_timed_entry: bool = False
    audio_guide_available: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "exhibit_id": self.exhibit_id,
            "title": self.title,
            "theme": self.theme,
            "hall_id": self.hall_id,
            "recall_channel": self.recall_channel,
            "channel_raw_score": self.channel_raw_score,
            "historical_ctr": self.historical_ctr,
            "booking_rate": self.booking_rate,
            "avg_dwell_minutes": self.avg_dwell_minutes,
            "walk_minutes_from_gate": self.walk_minutes_from_gate,
            "days_to_close": self.days_to_close,
            "days_since_open": self.days_since_open,
            "daily_impressions": self.daily_impressions,
            "hall_live_visitors": self.hall_live_visitors,
            "hall_capacity": self.hall_capacity,
            "is_emergency_closed": self.is_emergency_closed,
            "curator_priority_tier": self.curator_priority_tier,
            "requires_timed_entry": self.requires_timed_entry,
            "audio_guide_available": self.audio_guide_available,
        }


@dataclass(frozen=True)
class PackedExhibitVector:
    exhibit_id: str
    theme: str
    hall_id: str
    recall_channel: str
    channel_raw_score: float
    numeric_features: tuple[float, ...]
    history_length: int
    mask_weight_sum: float
    quality_flags: tuple[str, ...] = field(default_factory=tuple)
    candidate: ExhibitCandidate | None = None

    def feature_map(self) -> dict[str, float]:
        return dict(zip(FEATURE_NAMES, self.numeric_features))

    def to_dict(self) -> dict[str, Any]:
        return {
            "exhibit_id": self.exhibit_id,
            "theme": self.theme,
            "hall_id": self.hall_id,
            "recall_channel": self.recall_channel,
            "channel_raw_score": round(self.channel_raw_score, 6),
            "numeric_features": [round(v, 6) for v in self.numeric_features],
            "history_length": self.history_length,
            "mask_weight_sum": round(self.mask_weight_sum, 6),
            "quality_flags": list(self.quality_flags),
        }


@dataclass(frozen=True)
class FeaturePackResult:
    visitor_id: str
    vectors: tuple[PackedExhibitVector, ...]
    dropped_invalid_ids: tuple[str, ...]
    empty_reason: str | None
    padding_width: int
    feature_schema_version: str = "v1.2-masked"

    @property
    def is_empty(self) -> bool:
        return len(self.vectors) == 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "visitor_id": self.visitor_id,
            "vector_count": len(self.vectors),
            "dropped_invalid_ids": list(self.dropped_invalid_ids),
            "empty_reason": self.empty_reason,
            "padding_width": self.padding_width,
            "feature_schema_version": self.feature_schema_version,
            "vectors": [v.to_dict() for v in self.vectors],
        }
