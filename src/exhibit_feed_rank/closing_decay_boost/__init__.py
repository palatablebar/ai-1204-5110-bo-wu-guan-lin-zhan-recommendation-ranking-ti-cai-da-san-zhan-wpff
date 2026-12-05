"""M5 closing_decay_boost: closing countdown half-life boost and cold-start exhibition protection."""

from .contracts import (
    ClosingScheduleResult,
    DecayCurveConfig,
    ScheduleRankedExhibit,
)
from .service import ClosingDecayBoostService

__all__ = [
    "ClosingDecayBoostService",
    "ClosingScheduleResult",
    "DecayCurveConfig",
    "ScheduleRankedExhibit",
]
