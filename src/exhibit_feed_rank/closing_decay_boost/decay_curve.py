"""Closing countdown half-life weighting and new-exhibition cold-start protection engine for M5."""

from __future__ import annotations

import math
from typing import Sequence

from exhibit_feed_rank.theme_window_mixer.contracts import (
    MixedExhibitItem,
    ThemeMixReport,
)

from .contracts import (
    ClosingScheduleResult,
    DecayCurveConfig,
    ScheduleRankedExhibit,
)


def compute_closing_urgency_boost(days_to_close: float, config: DecayCurveConfig) -> float:
    """Exponential half-life boost favoring exhibitions nearing closure without exploding near 0."""
    if not math.isfinite(days_to_close) or days_to_close <= 0.0:
        return 0.0
    half_life = max(0.5, float(config.closing_half_life_days))
    max_boost = max(0.0, float(config.closing_max_boost))
    if days_to_close <= config.urgent_horizon_days:
        elapsed = max(0.0, days_to_close - 1.0)
        raw = max_boost * (0.5 ** (elapsed / half_life))
        return max(0.0, min(max_boost, raw))
    # Smooth tail beyond urgent horizon so boundary at urgent_horizon_days is continuous
    boundary_val = max_boost * (0.5 ** (max(0.0, config.urgent_horizon_days - 1.0) / half_life))
    tail_days = days_to_close - config.urgent_horizon_days
    tail = boundary_val * math.exp(-tail_days / (half_life * 2.0))
    return max(0.0, tail)


def compute_cold_start_boost(
    days_since_open: float,
    daily_impressions: int,
    config: DecayCurveConfig,
) -> tuple[float, bool]:
    """Compute exposure-floor boost for newly opened exhibitions under daily impression floor."""
    if not math.isfinite(days_since_open) or days_since_open < 0.0:
        return 0.0, False
    if days_since_open > config.cold_start_window_days:
        return 0.0, False
    floor = max(1, int(config.cold_start_impression_floor))
    if daily_impressions >= floor:
        return 0.0, False
    deficit_ratio = max(0.0, min(1.0, 1.0 - (max(0, daily_impressions) / float(floor))))
    age_factor = max(0.0, min(1.0, 1.0 - (days_since_open / (config.cold_start_window_days + 1.0))))
    boost = config.cold_start_max_boost * deficit_ratio * (0.4 + 0.6 * age_factor)
    return max(0.0, min(config.cold_start_max_boost, boost)), True


def _window_theme_count(themes: Sequence[str], theme: str, window_size: int) -> int:
    if window_size <= 1 or not themes:
        return 0
    return sum(1 for t in themes[-(window_size - 1) :] if t == theme)


def _check_window_preserved(
    themes: Sequence[str],
    window_size: int,
    max_per_theme: int,
) -> bool:
    if window_size <= 1 or len(themes) <= 1:
        return True
    for start in range(len(themes)):
        end = min(len(themes), start + window_size)
        counts: dict[str, int] = {}
        for t in themes[start:end]:
            counts[t] = counts.get(t, 0) + 1
            if counts[t] > max_per_theme:
                return False
    return True


class ClosingDecayBoostEngine:
    """Applies temporal urgency and cold-start floor curves while maintaining theme window constraints."""

    def __init__(self, config: DecayCurveConfig | None = None) -> None:
        self.config = config or DecayCurveConfig()

    def _score_candidate(self, mixed: MixedExhibitItem) -> ScheduleRankedExhibit:
        cand = mixed.arbitrated.scored.candidate
        title = cand.title if cand is not None else mixed.exhibit_id
        days_to_close = cand.days_to_close if cand is not None else 30.0
        days_since_open = cand.days_since_open if cand is not None else 15.0
        daily_impressions = cand.daily_impressions if cand is not None else 2000

        closing_boost = compute_closing_urgency_boost(days_to_close, self.config)
        cold_boost, is_cold_protected = compute_cold_start_boost(
            days_since_open=days_since_open,
            daily_impressions=daily_impressions,
            config=self.config,
        )
        is_closing_soon = 0.0 < days_to_close <= self.config.urgent_horizon_days
        final_score = mixed.blended_score + closing_boost + cold_boost

        return ScheduleRankedExhibit(
            rank_position=0,
            exhibit_id=mixed.exhibit_id,
            title=title,
            theme=mixed.theme,
            hall_id=mixed.hall_id,
            recall_channel=mixed.recall_channel,
            base_mixed_score=mixed.blended_score,
            closing_boost=closing_boost,
            cold_start_boost=cold_boost,
            final_schedule_score=final_score,
            days_to_close=days_to_close,
            days_since_open=days_since_open,
            daily_impressions=daily_impressions,
            is_closing_soon=is_closing_soon,
            is_cold_start_protected=is_cold_protected,
            policy_version=mixed.policy_version,
            mixed_item=mixed,
        )

    def _window_aware_reorder(
        self,
        scored_pool: list[ScheduleRankedExhibit],
        window_size: int,
        max_per_theme: int,
    ) -> list[ScheduleRankedExhibit]:
        remaining = sorted(
            scored_pool,
            key=lambda it: (-it.final_schedule_score, it.days_to_close, it.exhibit_id),
        )
        ordered: list[ScheduleRankedExhibit] = []
        themes: list[str] = []

        while remaining:
            pick_idx: int | None = None
            for idx, item in enumerate(remaining):
                if _window_theme_count(themes, item.theme, window_size) < max_per_theme:
                    pick_idx = idx
                    break
            if pick_idx is None:
                pick_idx = 0
            chosen = remaining.pop(pick_idx)
            ordered.append(chosen)
            themes.append(chosen.theme)
        return ordered

    def apply(self, mix_report: ThemeMixReport) -> ClosingScheduleResult:
        if not mix_report.items:
            return ClosingScheduleResult(
                policy_version=mix_report.policy_version,
                ranked_items=(),
                closing_soon_count=0,
                cold_start_protected_count=0,
                window_preserved=True,
                window_size=mix_report.window_size,
                max_per_theme_in_window=mix_report.max_per_theme_in_window,
                total_slots=mix_report.total_slots,
                cold_start_promoted_ids=(),
            )

        selected_scored = [self._score_candidate(item) for item in mix_report.items]
        overflow_scored = [self._score_candidate(item) for item in mix_report.overflow_items]

        # Cold-start exposure floor preservation: if selected slate has fewer cold-start exhibits
        # than min_cold_start_slots and overflow contains eligible cold-start items, promote them.
        promoted_ids: list[str] = []
        current_cold = sum(1 for it in selected_scored if it.is_cold_start_protected)
        needed_cold = max(0, self.config.min_cold_start_slots - current_cold)

        if needed_cold > 0 and overflow_scored:
            overflow_cold = sorted(
                [it for it in overflow_scored if it.is_cold_start_protected],
                key=lambda it: (-it.final_schedule_score, it.daily_impressions, it.exhibit_id),
            )
            replaceable = sorted(
                [it for it in selected_scored if not it.is_cold_start_protected and not it.is_closing_soon],
                key=lambda it: (it.final_schedule_score, it.exhibit_id),
            )
            if not replaceable:
                replaceable = sorted(
                    [it for it in selected_scored if not it.is_cold_start_protected],
                    key=lambda it: (it.final_schedule_score, it.exhibit_id),
                )
            for cold_item, drop_item in zip(overflow_cold[:needed_cold], replaceable[:needed_cold]):
                selected_scored = [it for it in selected_scored if it.exhibit_id != drop_item.exhibit_id]
                selected_scored.append(cold_item)
                promoted_ids.append(cold_item.exhibit_id)

        reordered = self._window_aware_reorder(
            selected_scored,
            window_size=mix_report.window_size,
            max_per_theme=mix_report.max_per_theme_in_window,
        )

        final_items: list[ScheduleRankedExhibit] = []
        for pos, item in enumerate(reordered, start=1):
            final_items.append(
                ScheduleRankedExhibit(
                    rank_position=pos,
                    exhibit_id=item.exhibit_id,
                    title=item.title,
                    theme=item.theme,
                    hall_id=item.hall_id,
                    recall_channel=item.recall_channel,
                    base_mixed_score=item.base_mixed_score,
                    closing_boost=item.closing_boost,
                    cold_start_boost=item.cold_start_boost,
                    final_schedule_score=item.final_schedule_score,
                    days_to_close=item.days_to_close,
                    days_since_open=item.days_since_open,
                    daily_impressions=item.daily_impressions,
                    is_closing_soon=item.is_closing_soon,
                    is_cold_start_protected=item.is_cold_start_protected,
                    policy_version=item.policy_version,
                    mixed_item=item.mixed_item,
                )
            )

        themes_final = [it.theme for it in final_items]
        window_ok = _check_window_preserved(
            themes_final,
            window_size=mix_report.window_size,
            max_per_theme=mix_report.max_per_theme_in_window,
        )
        return ClosingScheduleResult(
            policy_version=mix_report.policy_version,
            ranked_items=tuple(final_items),
            closing_soon_count=sum(1 for it in final_items if it.is_closing_soon),
            cold_start_protected_count=sum(1 for it in final_items if it.is_cold_start_protected),
            window_preserved=window_ok,
            window_size=mix_report.window_size,
            max_per_theme_in_window=mix_report.max_per_theme_in_window,
            total_slots=mix_report.total_slots,
            cold_start_promoted_ids=tuple(promoted_ids),
        )
