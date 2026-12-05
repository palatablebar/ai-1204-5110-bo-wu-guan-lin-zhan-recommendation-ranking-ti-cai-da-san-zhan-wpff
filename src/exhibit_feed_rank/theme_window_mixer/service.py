"""Service facade for M4 theme_window_mixer."""

from __future__ import annotations

from typing import Sequence

from exhibit_feed_rank.crowd_cap_arbiter.contracts import (
    ArbitratedExhibit,
    CrowdArbitrationSummary,
)
from exhibit_feed_rank.curator_quota_book.contracts import (
    GalleryQuotaPolicy,
    ThemeSlotAllocation,
)

from .contracts import ChannelCalibrationStat, ThemeMixReport
from .mixer import (
    ThemeWindowMixerEngine,
    calibrate_heterogeneous_channels,
    count_window_violations,
)


class ThemeWindowMixerService:
    """Public service facade for multi-channel calibration and theme sliding-window reranking."""

    def __init__(self, ctr_weight: float = 0.65, channel_weight: float = 0.35) -> None:
        self._engine = ThemeWindowMixerEngine(
            ctr_weight=ctr_weight,
            channel_weight=channel_weight,
        )

    def mix_exhibits(
        self,
        arbitration_summary: CrowdArbitrationSummary,
        policy: GalleryQuotaPolicy,
        slot_allocation: ThemeSlotAllocation,
    ) -> ThemeMixReport:
        return self._engine.mix(
            arbitration_summary=arbitration_summary,
            policy=policy,
            slot_allocation=slot_allocation,
        )

    @staticmethod
    def calibrate_channels(
        items: Sequence[ArbitratedExhibit],
    ) -> tuple[dict[str, float], list[ChannelCalibrationStat]]:
        return calibrate_heterogeneous_channels(items)

    @staticmethod
    def evaluate_window_violations(
        themes: Sequence[str],
        window_size: int,
        max_per_theme: int,
    ) -> int:
        return count_window_violations(themes, window_size=window_size, max_per_theme=max_per_theme)
