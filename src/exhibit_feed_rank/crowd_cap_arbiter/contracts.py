"""Data contracts and priority rule hierarchy for M3 crowd_cap_arbiter."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, IntEnum
from typing import Any

from exhibit_feed_rank.booking_ctr_scorer.contracts import ScoredExhibit


class ArbitrationAction(str, Enum):
    ALLOW = "ALLOW"
    PROMOTE = "PROMOTE"
    DEMOTE = "DEMOTE"
    VETO = "VETO"


class RulePriority(IntEnum):
    """Strict precedence levels for exhibition crowd and safety arbitration."""

    P0_EMERGENCY_CLOSURE = 100
    P1_FIRE_CODE_HALL_CAP = 90
    P2_EXPIRED_EXHIBIT_LOCK = 85
    P3_TIMED_ENTRY_HEADROOM_VETO = 75
    P4_CURATOR_MANDATORY_PIN = 60
    P5_LOW_CONFIDENCE_DEMOTE = 40
    P6_WALK_DISTANCE_PENALTY = 20
    P9_DEFAULT_ALLOW = 0


@dataclass(frozen=True)
class ArbitrationRuleMatch:
    rule_name: str
    priority: int
    action: ArbitrationAction
    score_multiplier: float
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_name": self.rule_name,
            "priority": self.priority,
            "action": self.action.value,
            "score_multiplier": round(self.score_multiplier, 4),
            "detail": self.detail,
        }


@dataclass(frozen=True)
class ArbitrationDecision:
    exhibit_id: str
    hall_id: str
    action: ArbitrationAction
    winning_rule: str
    winning_priority: int
    triggered_rules: tuple[ArbitrationRuleMatch, ...]
    conflict_resolved: bool
    adjusted_score: float
    effective_hall_cap: int
    hall_live_visitors: int
    hall_occupancy_ratio: float
    policy_version: int
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "exhibit_id": self.exhibit_id,
            "hall_id": self.hall_id,
            "action": self.action.value,
            "winning_rule": self.winning_rule,
            "winning_priority": self.winning_priority,
            "triggered_rules": [r.to_dict() for r in self.triggered_rules],
            "conflict_resolved": self.conflict_resolved,
            "adjusted_score": round(self.adjusted_score, 6),
            "effective_hall_cap": self.effective_hall_cap,
            "hall_live_visitors": self.hall_live_visitors,
            "hall_occupancy_ratio": round(self.hall_occupancy_ratio, 6),
            "policy_version": self.policy_version,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class ArbitratedExhibit:
    scored: ScoredExhibit
    decision: ArbitrationDecision

    @property
    def exhibit_id(self) -> str:
        return self.scored.exhibit_id

    @property
    def theme(self) -> str:
        return self.scored.theme

    @property
    def hall_id(self) -> str:
        return self.scored.hall_id

    @property
    def recall_channel(self) -> str:
        return self.scored.recall_channel

    @property
    def channel_raw_score(self) -> float:
        return self.scored.channel_raw_score

    def to_dict(self) -> dict[str, Any]:
        return {
            "exhibit_id": self.exhibit_id,
            "theme": self.theme,
            "hall_id": self.hall_id,
            "booking_prob": round(self.scored.booking_prob, 6),
            "decision": self.decision.to_dict(),
        }


@dataclass(frozen=True)
class CrowdArbitrationSummary:
    policy_version: int
    allowed_items: tuple[ArbitratedExhibit, ...]
    vetoed_items: tuple[ArbitratedExhibit, ...]
    conflict_count: int
    hall_cap_snapshot: dict[str, int]

    def to_dict(self) -> dict[str, Any]:
        return {
            "policy_version": self.policy_version,
            "allowed_count": len(self.allowed_items),
            "vetoed_count": len(self.vetoed_items),
            "conflict_count": self.conflict_count,
            "hall_cap_snapshot": dict(self.hall_cap_snapshot),
            "allowed_items": [item.to_dict() for item in self.allowed_items],
            "vetoed_items": [item.to_dict() for item in self.vetoed_items],
        }
