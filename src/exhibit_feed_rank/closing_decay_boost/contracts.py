"""Data contracts for M5 closing_decay_boost."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from exhibit_feed_rank.theme_window_mixer.contracts import MixedExhibitItem


@dataclass(frozen=True)
class DecayCurveConfig:
    closing_half_life_days: float = 5.0
    closing_max_boost: float = 0.28
    urgent_horizon_days: float = 14.0
    cold_start_window_days: float = 7.0
    cold_start_impression_floor: int = 1500
    cold_start_max_boost: float = 0.18
    min_cold_start_slots: int = 1


@dataclass(frozen=True)
class ScheduleRankedExhibit:
    rank_position: int
    exhibit_id: str
    title: str
    theme: str
    hall_id: str
    recall_channel: str
    base_mixed_score: float
    closing_boost: float
    cold_start_boost: float
    final_schedule_score: float
    days_to_close: float
    days_since_open: float
    daily_impressions: int
    is_closing_soon: bool
    is_cold_start_protected: bool
    policy_version: int
    mixed_item: MixedExhibitItem

    def to_dict(self) -> dict[str, Any]:
        return {
            "rank_position": self.rank_position,
            "exhibit_id": self.exhibit_id,
            "title": self.title,
            "theme": self.theme,
            "hall_id": self.hall_id,
            "recall_channel": self.recall_channel,
            "base_mixed_score": round(self.base_mixed_score, 6),
            "closing_boost": round(self.closing_boost, 6),
            "cold_start_boost": round(self.cold_start_boost, 6),
            "final_schedule_score": round(self.final_schedule_score, 6),
            "days_to_close": round(self.days_to_close, 2),
            "days_since_open": round(self.days_since_open, 2),
            "daily_impressions": self.daily_impressions,
            "is_closing_soon": self.is_closing_soon,
            "is_cold_start_protected": self.is_cold_start_protected,
            "policy_version": self.policy_version,
        }


@dataclass(frozen=True)
class ClosingScheduleResult:
    policy_version: int
    ranked_items: tuple[ScheduleRankedExhibit, ...]
    closing_soon_count: int
    cold_start_protected_count: int
    window_preserved: bool
    window_size: int
    max_per_theme_in_window: int
    total_slots: int
    cold_start_promoted_ids: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "policy_version": self.policy_version,
            "ranked_count": len(self.ranked_items),
            "closing_soon_count": self.closing_soon_count,
            "cold_start_protected_count": self.cold_start_protected_count,
            "window_preserved": self.window_preserved,
            "window_size": self.window_size,
            "max_per_theme_in_window": self.max_per_theme_in_window,
            "total_slots": self.total_slots,
            "cold_start_promoted_ids": list(self.cold_start_promoted_ids),
            "ranked_items": [item.to_dict() for item in self.ranked_items],
        }
