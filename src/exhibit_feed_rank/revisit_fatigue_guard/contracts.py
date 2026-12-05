"""Data contracts for M8 revisit_fatigue_guard.

M8 sits between M5 (closing decay schedule) and M7 (ledger recording). It adjudicates
two late-stage visit-context rules without discarding any candidate:

1. Revisit fatigue: regular exhibitions already seen by the visitor receive an
   exponential recency penalty, while imminent-closing blockbuster exhibitions are
   exempt and may keep a front rank for a second visit.
2. Remaining-open-time feasibility: an exhibition whose viewing dwell plus walking
   time exceeds the minutes left until gallery closure is demoted behind every
   feasible exhibition (never vetoed, never placed ahead of a feasible one).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from exhibit_feed_rank.closing_decay_boost.contracts import ScheduleRankedExhibit


@dataclass(frozen=True)
class RevisitFatigueConfig:
    """Tuning knobs for the M8 revisit fatigue and closing-time guard."""

    # Exponential fatigue half-life measured in positions within recent_exhibit_ids:
    # the most recently visited exhibit suffers the strongest penalty.
    fatigue_half_life_positions: float = 1.5
    # Hard cap on the fatigue penalty so regular exhibits are never fully erased.
    fatigue_max_penalty: float = 0.35
    # An exhibition closing within this many days counts as "imminent closing".
    blockbuster_urgent_days: float = 7.0
    # Curator pin tier at or above this level marks a curated blockbuster.
    blockbuster_tier_threshold: int = 1
    # Fallback dwell (minutes) when an exhibit lacks avg_dwell_minutes.
    default_dwell_minutes: float = 30.0
    # Fallback gate walk (minutes) when an exhibit lacks walk_minutes_from_gate.
    default_walk_minutes: float = 12.0
    # Fallback remaining open minutes when the visitor omits entry/close moments.
    default_remaining_open_minutes: float = 240.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "fatigue_half_life_positions": self.fatigue_half_life_positions,
            "fatigue_max_penalty": self.fatigue_max_penalty,
            "blockbuster_urgent_days": self.blockbuster_urgent_days,
            "blockbuster_tier_threshold": self.blockbuster_tier_threshold,
            "default_dwell_minutes": self.default_dwell_minutes,
            "default_walk_minutes": self.default_walk_minutes,
            "default_remaining_open_minutes": self.default_remaining_open_minutes,
        }


@dataclass(frozen=True)
class FatigueGuardedExhibit:
    """M8 output row: M5 schedule item enriched with fatigue and feasibility verdicts."""

    rank_position: int
    exhibit_id: str
    title: str
    theme: str
    hall_id: str
    recall_channel: str
    base_schedule_score: float
    fatigue_penalty: float
    final_guarded_score: float
    is_recently_visited: bool
    revisit_recency_position: int | None
    is_closing_blockbuster: bool
    fatigue_exempt: bool
    dwell_minutes: float
    walk_minutes: float
    total_time_minutes: float
    remaining_open_minutes: float
    is_time_feasible: bool
    days_to_close: float
    curator_priority_tier: int
    policy_version: int
    schedule_item: ScheduleRankedExhibit

    def to_dict(self) -> dict[str, Any]:
        return {
            "rank_position": self.rank_position,
            "exhibit_id": self.exhibit_id,
            "title": self.title,
            "theme": self.theme,
            "hall_id": self.hall_id,
            "recall_channel": self.recall_channel,
            "base_schedule_score": round(self.base_schedule_score, 6),
            "fatigue_penalty": round(self.fatigue_penalty, 6),
            "final_guarded_score": round(self.final_guarded_score, 6),
            "is_recently_visited": self.is_recently_visited,
            "revisit_recency_position": self.revisit_recency_position,
            "is_closing_blockbuster": self.is_closing_blockbuster,
            "fatigue_exempt": self.fatigue_exempt,
            "dwell_minutes": round(self.dwell_minutes, 2),
            "walk_minutes": round(self.walk_minutes, 2),
            "total_time_minutes": round(self.total_time_minutes, 2),
            "remaining_open_minutes": round(self.remaining_open_minutes, 2),
            "is_time_feasible": self.is_time_feasible,
            "days_to_close": round(self.days_to_close, 2),
            "curator_priority_tier": self.curator_priority_tier,
            "policy_version": self.policy_version,
        }


@dataclass(frozen=True)
class RevisitFatigueGuardResult:
    policy_version: int
    ranked_items: tuple[FatigueGuardedExhibit, ...]
    window_size: int
    max_per_theme_in_window: int
    total_slots: int
    window_preserved: bool
    remaining_open_minutes: float
    feasible_count: int
    infeasible_count: int
    fatigued_ids: tuple[str, ...]
    exempt_blockbuster_ids: tuple[str, ...]
    infeasible_ids: tuple[str, ...]
    feasibility_boundary_index: int | None
    config: RevisitFatigueConfig

    def to_dict(self) -> dict[str, Any]:
        return {
            "policy_version": self.policy_version,
            "ranked_count": len(self.ranked_items),
            "window_size": self.window_size,
            "max_per_theme_in_window": self.max_per_theme_in_window,
            "total_slots": self.total_slots,
            "window_preserved": self.window_preserved,
            "remaining_open_minutes": round(self.remaining_open_minutes, 2),
            "feasible_count": self.feasible_count,
            "infeasible_count": self.infeasible_count,
            "fatigued_ids": list(self.fatigued_ids),
            "exempt_blockbuster_ids": list(self.exempt_blockbuster_ids),
            "infeasible_ids": list(self.infeasible_ids),
            "feasibility_boundary_index": self.feasibility_boundary_index,
            "config": self.config.to_dict(),
            "ranked_items": [item.to_dict() for item in self.ranked_items],
        }
