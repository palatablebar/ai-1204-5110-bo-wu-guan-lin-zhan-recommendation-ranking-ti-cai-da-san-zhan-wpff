"""M8 revisit_fatigue_guard: revisit fatigue decay, blockbuster re-visit protection, and closing-time feasibility."""

from .contracts import (
    FatigueGuardedExhibit,
    RevisitFatigueConfig,
    RevisitFatigueGuardResult,
)
from .service import RevisitFatigueGuardService

__all__ = [
    "FatigueGuardedExhibit",
    "RevisitFatigueConfig",
    "RevisitFatigueGuardResult",
    "RevisitFatigueGuardService",
]
