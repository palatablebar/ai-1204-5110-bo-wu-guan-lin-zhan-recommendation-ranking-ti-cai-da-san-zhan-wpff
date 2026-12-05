"""Data contracts for M4 theme_window_mixer."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from exhibit_feed_rank.crowd_cap_arbiter.contracts import ArbitratedExhibit


@dataclass(frozen=True)
class ChannelCalibrationStat:
    channel: str
    item_count: int
    raw_min: float
    raw_max: float
    raw_mean: float
    raw_std: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "channel": self.channel,
            "item_count": self.item_count,
            "raw_min": round(self.raw_min, 6),
            "raw_max": round(self.raw_max, 6),
            "raw_mean": round(self.raw_mean, 6),
            "raw_std": round(self.raw_std, 6),
        }


@dataclass(frozen=True)
class MixedExhibitItem:
    slot_index: int
    exhibit_id: str
    theme: str
    hall_id: str
    recall_channel: str
    raw_channel_score: float
    calibrated_channel_score: float
    arbitrated_ctr_score: float
    blended_score: float
    window_theme_count: int
    quota_bucket_used: int
    quota_bucket_limit: int
    diversity_deferred: bool
    policy_version: int
    arbitrated: ArbitratedExhibit

    def to_dict(self) -> dict[str, Any]:
        return {
            "slot_index": self.slot_index,
            "exhibit_id": self.exhibit_id,
            "theme": self.theme,
            "hall_id": self.hall_id,
            "recall_channel": self.recall_channel,
            "raw_channel_score": round(self.raw_channel_score, 6),
            "calibrated_channel_score": round(self.calibrated_channel_score, 6),
            "arbitrated_ctr_score": round(self.arbitrated_ctr_score, 6),
            "blended_score": round(self.blended_score, 6),
            "window_theme_count": self.window_theme_count,
            "quota_bucket_used": self.quota_bucket_used,
            "quota_bucket_limit": self.quota_bucket_limit,
            "diversity_deferred": self.diversity_deferred,
            "policy_version": self.policy_version,
        }


@dataclass(frozen=True)
class ThemeMixReport:
    policy_version: int
    window_size: int
    max_per_theme_in_window: int
    total_slots: int
    target_theme_quota: dict[str, int]
    actual_theme_counts: dict[str, int]
    items: tuple[MixedExhibitItem, ...]
    overflow_items: tuple[MixedExhibitItem, ...]
    window_violations: int
    channel_stats: tuple[ChannelCalibrationStat, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "policy_version": self.policy_version,
            "window_size": self.window_size,
            "max_per_theme_in_window": self.max_per_theme_in_window,
            "total_slots": self.total_slots,
            "selected_count": len(self.items),
            "overflow_count": len(self.overflow_items),
            "target_theme_quota": dict(self.target_theme_quota),
            "actual_theme_counts": dict(self.actual_theme_counts),
            "window_violations": self.window_violations,
            "channel_stats": [s.to_dict() for s in self.channel_stats],
            "items": [item.to_dict() for item in self.items],
        }
