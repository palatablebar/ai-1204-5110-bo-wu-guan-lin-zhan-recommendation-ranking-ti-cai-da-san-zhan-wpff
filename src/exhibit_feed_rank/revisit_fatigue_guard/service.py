"""Service facade for M8 revisit_fatigue_guard."""

from __future__ import annotations

from typing import Any, Mapping

from exhibit_feed_rank.closing_decay_boost.contracts import ClosingScheduleResult
from exhibit_feed_rank.gallery_feature_pack.contracts import VisitorContext

from .contracts import RevisitFatigueConfig, RevisitFatigueGuardResult
from .fatigue_guard import (
    RevisitFatigueGuardEngine,
    compute_fatigue_penalty,
    is_closing_blockbuster,
    remaining_open_minutes,
)


class RevisitFatigueGuardService:
    """Public service facade for revisit fatigue decay and closing-time feasibility guarding."""

    def __init__(self, config: RevisitFatigueConfig | None = None) -> None:
        self._config = config or RevisitFatigueConfig()
        self._engine = RevisitFatigueGuardEngine(config=self._config)

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any] | None) -> "RevisitFatigueGuardService":
        raw = raw or {}
        config = RevisitFatigueConfig(
            fatigue_half_life_positions=float(
                raw.get("fatigue_half_life_positions", RevisitFatigueConfig.fatigue_half_life_positions)
            ),
            fatigue_max_penalty=float(
                raw.get("fatigue_max_penalty", RevisitFatigueConfig.fatigue_max_penalty)
            ),
            blockbuster_urgent_days=float(
                raw.get("blockbuster_urgent_days", RevisitFatigueConfig.blockbuster_urgent_days)
            ),
            blockbuster_tier_threshold=int(
                raw.get("blockbuster_tier_threshold", RevisitFatigueConfig.blockbuster_tier_threshold)
            ),
            default_dwell_minutes=float(
                raw.get("default_dwell_minutes", RevisitFatigueConfig.default_dwell_minutes)
            ),
            default_walk_minutes=float(
                raw.get("default_walk_minutes", RevisitFatigueConfig.default_walk_minutes)
            ),
            default_remaining_open_minutes=float(
                raw.get(
                    "default_remaining_open_minutes",
                    RevisitFatigueConfig.default_remaining_open_minutes,
                )
            ),
        )
        return cls(config=config)

    @property
    def config(self) -> RevisitFatigueConfig:
        return self._config

    def guard_schedule(
        self,
        schedule_result: ClosingScheduleResult,
        visitor: VisitorContext,
    ) -> RevisitFatigueGuardResult:
        return self._engine.apply(schedule_result, visitor)

    def preview_fatigue_penalty(self, recency_position: int) -> float:
        return compute_fatigue_penalty(recency_position, self._config)

    def preview_remaining_open_minutes(self, visitor: VisitorContext) -> float:
        return remaining_open_minutes(visitor, self._config)

    def is_blockbuster(self, schedule_item) -> bool:
        return is_closing_blockbuster(schedule_item, self._config)
