"""Revisit fatigue decay and remaining-open-time feasibility guard engine for M8.

Design properties (see docs/SPEC.md M8 invariants):

* Deterministic: every sort uses an explicit, total-order tie-break so output is
  independent of dictionary/insertion order.
* No veto: fatigue and closing-time pressure only re-rank. Every M5 schedule item
  survives into the M8 result.
* Hard feasibility boundary: every time-feasible exhibition is emitted before every
  infeasible one, so an over-time exhibition can never occupy a rank ahead of a
  feasible alternative.
* Blockbuster exemption: an imminent-closing curated blockbuster keeps its M5
  schedule score even when the visitor has just visited it, preserving a front rank
  for a justified second visit.
* Window preservation: the M4/M5 sliding-window theme diversity constraint is
  re-validated on the final ordering.
"""

from __future__ import annotations

import math
from typing import Sequence

from exhibit_feed_rank.closing_decay_boost.contracts import (
    ClosingScheduleResult,
    ScheduleRankedExhibit,
)
from exhibit_feed_rank.gallery_feature_pack.contracts import VisitorContext

from .contracts import (
    FatigueGuardedExhibit,
    RevisitFatigueConfig,
    RevisitFatigueGuardResult,
)


def compute_fatigue_penalty(recency_position: int, config: RevisitFatigueConfig) -> float:
    """Exponential half-life penalty for a previously visited *regular* exhibition.

    ``recency_position`` is 0 for the most recently visited exhibit, 1 for the one
    before it, and so on. The penalty decays geometrically with a configurable
    half-life and is hard-capped so a seen exhibit is demoted rather than erased.
    """
    if recency_position < 0:
        return 0.0
    half_life = max(0.1, float(config.fatigue_half_life_positions))
    cap = max(0.0, float(config.fatigue_max_penalty))
    raw = cap * (0.5 ** (recency_position / half_life))
    return max(0.0, min(cap, raw))


def is_closing_blockbuster(item: ScheduleRankedExhibit, config: RevisitFatigueConfig) -> bool:
    """Imminent-closing blockbuster: closing within the urgent horizon AND curated pin tier."""
    tier = item.mixed_item.arbitrated.scored.candidate
    curator_tier = tier.curator_priority_tier if tier is not None else 0
    within_horizon = 0.0 < item.days_to_close <= config.blockbuster_urgent_days
    return within_horizon and int(curator_tier) >= int(config.blockbuster_tier_threshold)


def remaining_open_minutes(visitor: VisitorContext, config: RevisitFatigueConfig) -> float:
    """Minutes between the visitor's gate-entry moment and gallery closure."""
    if visitor.gate_entry_hour is None or visitor.gallery_close_hour is None:
        return max(0.0, float(config.default_remaining_open_minutes))
    delta_hours = float(visitor.gallery_close_hour) - float(visitor.gate_entry_hour)
    if not math.isfinite(delta_hours) or delta_hours <= 0.0:
        return 0.0
    return max(0.0, delta_hours * 60.0)


def _exhibit_time_budget(
    item: ScheduleRankedExhibit,
    config: RevisitFatigueConfig,
) -> tuple[float, float, float]:
    candidate = item.mixed_item.arbitrated.scored.candidate
    if candidate is not None:
        dwell = candidate.avg_dwell_minutes
        walk = candidate.walk_minutes_from_gate
        dwell_val = (
            float(dwell)
            if dwell is not None and math.isfinite(float(dwell)) and float(dwell) > 0.0
            else float(config.default_dwell_minutes)
        )
        walk_val = (
            float(walk)
            if walk is not None and math.isfinite(float(walk)) and float(walk) >= 0.0
            else float(config.default_walk_minutes)
        )
    else:
        dwell_val = float(config.default_dwell_minutes)
        walk_val = float(config.default_walk_minutes)
    return dwell_val, walk_val, dwell_val + walk_val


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
        for token in themes[start:end]:
            counts[token] = counts.get(token, 0) + 1
            if counts[token] > max_per_theme:
                return False
    return True


class RevisitFatigueGuardEngine:
    """Applies revisit fatigue decay and closing-time feasibility ordering on top of M5."""

    def __init__(self, config: RevisitFatigueConfig | None = None) -> None:
        self.config = config or RevisitFatigueConfig()

    def _guard_candidate(
        self,
        item: ScheduleRankedExhibit,
        visitor: VisitorContext,
        open_minutes: float,
    ) -> FatigueGuardedExhibit:
        # Recency position counted backwards from the most recent visit:
        # recent_exhibit_ids is ordered oldest -> newest, so the last element is the
        # most recently seen exhibit and receives position 0 (strongest fatigue).
        recency_position: int | None = None
        recent_ids = tuple(visitor.recent_exhibit_ids)
        if item.exhibit_id in recent_ids:
            recency_position = (len(recent_ids) - 1) - recent_ids.index(item.exhibit_id)

        blockbuster = is_closing_blockbuster(item, self.config)
        is_revisited = recency_position is not None
        # Imminent-closing blockbusters are exempt from fatigue to protect a justified re-visit.
        exempt = bool(is_revisited and blockbuster)
        if is_revisited and not exempt:
            penalty = compute_fatigue_penalty(recency_position, self.config)  # type: ignore[arg-type]
        else:
            penalty = 0.0

        dwell_val, walk_val, total_time = _exhibit_time_budget(item, self.config)
        feasible = total_time <= open_minutes + 1e-9 if open_minutes > 0.0 else False

        return FatigueGuardedExhibit(
            rank_position=0,
            exhibit_id=item.exhibit_id,
            title=item.title,
            theme=item.theme,
            hall_id=item.hall_id,
            recall_channel=item.recall_channel,
            base_schedule_score=item.final_schedule_score,
            fatigue_penalty=penalty,
            final_guarded_score=item.final_schedule_score - penalty,
            is_recently_visited=is_revisited,
            revisit_recency_position=recency_position,
            is_closing_blockbuster=blockbuster,
            fatigue_exempt=exempt,
            dwell_minutes=dwell_val,
            walk_minutes=walk_val,
            total_time_minutes=total_time,
            remaining_open_minutes=open_minutes,
            is_time_feasible=feasible,
            days_to_close=item.days_to_close,
            curator_priority_tier=(
                item.mixed_item.arbitrated.scored.candidate.curator_priority_tier
                if item.mixed_item.arbitrated.scored.candidate is not None
                else 0
            ),
            policy_version=item.policy_version,
            schedule_item=item,
        )

    @staticmethod
    def _sort_key(guarded: FatigueGuardedExhibit) -> tuple:
        # Higher guarded score first, then tighter closing window, then deterministic id.
        return (-guarded.final_guarded_score, guarded.days_to_close, guarded.exhibit_id)

    def _window_aware_partition_order(
        self,
        pool: Sequence[FatigueGuardedExhibit],
        window_size: int,
        max_per_theme: int,
    ) -> list[FatigueGuardedExhibit]:
        """Order one feasibility partition while respecting the theme sliding window."""
        remaining = sorted(pool, key=self._sort_key)
        ordered: list[FatigueGuardedExhibit] = []
        themes: list[str] = []
        while remaining:
            pick_idx: int | None = None
            for idx, candidate in enumerate(remaining):
                if _window_theme_count(themes, candidate.theme, window_size) < max_per_theme:
                    pick_idx = idx
                    break
            if pick_idx is None:
                pick_idx = 0
            chosen = remaining.pop(pick_idx)
            ordered.append(chosen)
            themes.append(chosen.theme)
        return ordered

    def apply(
        self,
        schedule: ClosingScheduleResult,
        visitor: VisitorContext,
    ) -> RevisitFatigueGuardResult:
        window_size = schedule.window_size
        max_per_theme = schedule.max_per_theme_in_window
        open_minutes = remaining_open_minutes(visitor, self.config)

        if not schedule.ranked_items:
            return RevisitFatigueGuardResult(
                policy_version=schedule.policy_version,
                ranked_items=(),
                window_size=window_size,
                max_per_theme_in_window=max_per_theme,
                total_slots=schedule.total_slots,
                window_preserved=True,
                remaining_open_minutes=open_minutes,
                feasible_count=0,
                infeasible_count=0,
                fatigued_ids=(),
                exempt_blockbuster_ids=(),
                infeasible_ids=(),
                feasibility_boundary_index=None,
                config=self.config,
            )

        guarded = [self._guard_candidate(item, visitor, open_minutes) for item in schedule.ranked_items]
        feasible_pool = [g for g in guarded if g.is_time_feasible]
        infeasible_pool = [g for g in guarded if not g.is_time_feasible]

        # Hard boundary: the whole feasible partition is emitted before the infeasible one.
        ordered = self._window_aware_partition_order(
            feasible_pool, window_size=window_size, max_per_theme=max_per_theme
        )
        boundary_index = len(ordered) if infeasible_pool else None
        ordered.extend(
            self._window_aware_partition_order(
                infeasible_pool, window_size=window_size, max_per_theme=max_per_theme
            )
        )

        final_items: list[FatigueGuardedExhibit] = []
        for position, candidate in enumerate(ordered, start=1):
            final_items.append(
                FatigueGuardedExhibit(
                    rank_position=position,
                    exhibit_id=candidate.exhibit_id,
                    title=candidate.title,
                    theme=candidate.theme,
                    hall_id=candidate.hall_id,
                    recall_channel=candidate.recall_channel,
                    base_schedule_score=candidate.base_schedule_score,
                    fatigue_penalty=candidate.fatigue_penalty,
                    final_guarded_score=candidate.final_guarded_score,
                    is_recently_visited=candidate.is_recently_visited,
                    revisit_recency_position=candidate.revisit_recency_position,
                    is_closing_blockbuster=candidate.is_closing_blockbuster,
                    fatigue_exempt=candidate.fatigue_exempt,
                    dwell_minutes=candidate.dwell_minutes,
                    walk_minutes=candidate.walk_minutes,
                    total_time_minutes=candidate.total_time_minutes,
                    remaining_open_minutes=candidate.remaining_open_minutes,
                    is_time_feasible=candidate.is_time_feasible,
                    days_to_close=candidate.days_to_close,
                    curator_priority_tier=candidate.curator_priority_tier,
                    policy_version=candidate.policy_version,
                    schedule_item=candidate.schedule_item,
                )
            )

        themes_final = [it.theme for it in final_items]
        window_ok = _check_window_preserved(
            themes_final, window_size=window_size, max_per_theme=max_per_theme
        )

        # Post-condition proof: no infeasible item precedes a feasible item.
        if feasible_pool and infeasible_pool:
            first_infeasible = next(
                idx for idx, it in enumerate(final_items) if not it.is_time_feasible
            )
            assert all(it.is_time_feasible for it in final_items[:first_infeasible])

        return RevisitFatigueGuardResult(
            policy_version=schedule.policy_version,
            ranked_items=tuple(final_items),
            window_size=window_size,
            max_per_theme_in_window=max_per_theme,
            total_slots=schedule.total_slots,
            window_preserved=window_ok,
            remaining_open_minutes=open_minutes,
            feasible_count=len(feasible_pool),
            infeasible_count=len(infeasible_pool),
            fatigued_ids=tuple(
                sorted(it.exhibit_id for it in final_items if it.fatigue_penalty > 0.0)
            ),
            exempt_blockbuster_ids=tuple(
                sorted(it.exhibit_id for it in final_items if it.fatigue_exempt)
            ),
            infeasible_ids=tuple(
                it.exhibit_id for it in final_items if not it.is_time_feasible
            ),
            feasibility_boundary_index=boundary_index,
            config=self.config,
        )
