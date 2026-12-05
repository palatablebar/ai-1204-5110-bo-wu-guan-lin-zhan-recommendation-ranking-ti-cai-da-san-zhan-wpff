"""M3 crowd_cap_arbiter: real-time exhibition hall crowd cap and multi-rule priority conflict arbitration."""

from .contracts import (
    ArbitratedExhibit,
    ArbitrationAction,
    ArbitrationDecision,
    ArbitrationRuleMatch,
    CrowdArbitrationSummary,
    RulePriority,
)
from .service import CrowdCapArbiterService

__all__ = [
    "ArbitratedExhibit",
    "ArbitrationAction",
    "ArbitrationDecision",
    "ArbitrationRuleMatch",
    "CrowdArbitrationSummary",
    "CrowdCapArbiterService",
    "RulePriority",
]
