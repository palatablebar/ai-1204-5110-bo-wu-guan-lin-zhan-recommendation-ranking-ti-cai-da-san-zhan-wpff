"""Deterministic priority-ordered crowd cap and multi-rule conflict arbiter for M3."""

from __future__ import annotations

from typing import Callable, Sequence

from exhibit_feed_rank.booking_ctr_scorer.contracts import ScoredExhibit
from exhibit_feed_rank.curator_quota_book.contracts import GalleryQuotaPolicy

from .contracts import (
    ArbitratedExhibit,
    ArbitrationAction,
    ArbitrationDecision,
    ArbitrationRuleMatch,
    CrowdArbitrationSummary,
    RulePriority,
)

RuleEvaluator = Callable[
    [ScoredExhibit, GalleryQuotaPolicy, int, float, int],
    ArbitrationRuleMatch | None,
]


def _rule_emergency_closure(
    item: ScoredExhibit,
    policy: GalleryQuotaPolicy,
    party_size: int,
    max_walk_minutes: float,
    effective_cap: int,
) -> ArbitrationRuleMatch | None:
    cand = item.candidate
    if cand is not None and cand.is_emergency_closed:
        return ArbitrationRuleMatch(
            rule_name="P0_EMERGENCY_CLOSURE",
            priority=int(RulePriority.P0_EMERGENCY_CLOSURE),
            action=ArbitrationAction.VETO,
            score_multiplier=0.0,
            detail=f"hall '{item.hall_id}' is under emergency closure",
        )
    return None


def _rule_fire_code_hall_cap(
    item: ScoredExhibit,
    policy: GalleryQuotaPolicy,
    party_size: int,
    max_walk_minutes: float,
    effective_cap: int,
) -> ArbitrationRuleMatch | None:
    cand = item.candidate
    live = cand.hall_live_visitors if cand is not None else 0
    if effective_cap <= 0 or live >= effective_cap or (live + party_size) > effective_cap:
        return ArbitrationRuleMatch(
            rule_name="P1_FIRE_CODE_HALL_CAP",
            priority=int(RulePriority.P1_FIRE_CODE_HALL_CAP),
            action=ArbitrationAction.VETO,
            score_multiplier=0.0,
            detail=(
                f"hall '{item.hall_id}' live={live} + party={party_size} "
                f"exceeds live cap={effective_cap} (policy v{policy.version})"
            ),
        )
    return None


def _rule_expired_exhibit(
    item: ScoredExhibit,
    policy: GalleryQuotaPolicy,
    party_size: int,
    max_walk_minutes: float,
    effective_cap: int,
) -> ArbitrationRuleMatch | None:
    cand = item.candidate
    if cand is not None and cand.days_to_close <= 0.0:
        return ArbitrationRuleMatch(
            rule_name="P2_EXPIRED_EXHIBIT_LOCK",
            priority=int(RulePriority.P2_EXPIRED_EXHIBIT_LOCK),
            action=ArbitrationAction.VETO,
            score_multiplier=0.0,
            detail=f"exhibit '{item.exhibit_id}' already closed (days_to_close={cand.days_to_close})",
        )
    return None


def _rule_timed_entry_headroom(
    item: ScoredExhibit,
    policy: GalleryQuotaPolicy,
    party_size: int,
    max_walk_minutes: float,
    effective_cap: int,
) -> ArbitrationRuleMatch | None:
    cand = item.candidate
    if cand is None or not cand.requires_timed_entry or effective_cap <= 0:
        return None
    occupancy = cand.hall_live_visitors / float(effective_cap)
    remaining = effective_cap - cand.hall_live_visitors
    if occupancy >= 0.92 and party_size > max(1, remaining // 2):
        return ArbitrationRuleMatch(
            rule_name="P3_TIMED_ENTRY_HEADROOM_VETO",
            priority=int(RulePriority.P3_TIMED_ENTRY_HEADROOM_VETO),
            action=ArbitrationAction.VETO,
            score_multiplier=0.0,
            detail=(
                f"timed-entry hall '{item.hall_id}' at {occupancy:.1%} occupancy; "
                f"party_size={party_size} exceeds safety buffer"
            ),
        )
    return None


def _rule_curator_mandatory_pin(
    item: ScoredExhibit,
    policy: GalleryQuotaPolicy,
    party_size: int,
    max_walk_minutes: float,
    effective_cap: int,
) -> ArbitrationRuleMatch | None:
    cand = item.candidate
    if cand is not None and cand.curator_priority_tier >= 2:
        return ArbitrationRuleMatch(
            rule_name="P4_CURATOR_MANDATORY_PIN",
            priority=int(RulePriority.P4_CURATOR_MANDATORY_PIN),
            action=ArbitrationAction.PROMOTE,
            score_multiplier=1.18,
            detail=f"curator priority tier {cand.curator_priority_tier} showcase boost",
        )
    return None


def _rule_low_confidence_demote(
    item: ScoredExhibit,
    policy: GalleryQuotaPolicy,
    party_size: int,
    max_walk_minutes: float,
    effective_cap: int,
) -> ArbitrationRuleMatch | None:
    if item.abstained:
        return ArbitrationRuleMatch(
            rule_name="P5_LOW_CONFIDENCE_DEMOTE",
            priority=int(RulePriority.P5_LOW_CONFIDENCE_DEMOTE),
            action=ArbitrationAction.DEMOTE,
            score_multiplier=0.78,
            detail=f"CTR scorer abstained: {item.abstention_reason or 'uncertain'}",
        )
    return None


def _rule_walk_distance_penalty(
    item: ScoredExhibit,
    policy: GalleryQuotaPolicy,
    party_size: int,
    max_walk_minutes: float,
    effective_cap: int,
) -> ArbitrationRuleMatch | None:
    cand = item.candidate
    if cand is None or cand.walk_minutes_from_gate is None:
        return None
    if cand.walk_minutes_from_gate > max_walk_minutes:
        over = cand.walk_minutes_from_gate - max_walk_minutes
        mult = max(0.70, 1.0 - 0.02 * over)
        return ArbitrationRuleMatch(
            rule_name="P6_WALK_DISTANCE_PENALTY",
            priority=int(RulePriority.P6_WALK_DISTANCE_PENALTY),
            action=ArbitrationAction.DEMOTE,
            score_multiplier=mult,
            detail=(
                f"walk time {cand.walk_minutes_from_gate:.1f}m exceeds visitor limit "
                f"{max_walk_minutes:.1f}m"
            ),
        )
    return None


DEFAULT_RULES: tuple[RuleEvaluator, ...] = (
    _rule_emergency_closure,
    _rule_fire_code_hall_cap,
    _rule_expired_exhibit,
    _rule_timed_entry_headroom,
    _rule_curator_mandatory_pin,
    _rule_low_confidence_demote,
    _rule_walk_distance_penalty,
)


class CrowdCapArbiterEngine:
    """Evaluates all safety/promotion rules and resolves conflicts strictly by priority."""

    def __init__(self, rules: Sequence[RuleEvaluator] | None = None) -> None:
        self.rules: tuple[RuleEvaluator, ...] = tuple(rules) if rules is not None else DEFAULT_RULES

    @staticmethod
    def resolve_effective_cap(item: ScoredExhibit, policy: GalleryQuotaPolicy) -> int:
        physical_cap = item.candidate.hall_capacity if item.candidate is not None else 100
        policy_cap = policy.hall_caps.get(item.hall_id)
        if policy_cap is None:
            return max(0, int(physical_cap))
        return max(0, min(int(physical_cap), int(policy_cap)))

    def evaluate_item(
        self,
        item: ScoredExhibit,
        policy: GalleryQuotaPolicy,
        party_size: int = 1,
        max_walk_minutes: float = 18.0,
    ) -> ArbitratedExhibit:
        effective_cap = self.resolve_effective_cap(item, policy)
        live = item.candidate.hall_live_visitors if item.candidate is not None else 0
        occupancy = (live / float(effective_cap)) if effective_cap > 0 else 1.0

        matches: list[ArbitrationRuleMatch] = []
        for rule_fn in self.rules:
            hit = rule_fn(item, policy, party_size, max_walk_minutes, effective_cap)
            if hit is not None:
                matches.append(hit)

        # Sort strictly by descending rule priority, then deterministic rule_name (order-invariant!)
        matches.sort(key=lambda m: (-m.priority, m.rule_name))

        distinct_actions = {m.action for m in matches}
        conflict_resolved = len(distinct_actions) >= 2

        if not matches:
            decision = ArbitrationDecision(
                exhibit_id=item.exhibit_id,
                hall_id=item.hall_id,
                action=ArbitrationAction.ALLOW,
                winning_rule="P9_DEFAULT_ALLOW",
                winning_priority=int(RulePriority.P9_DEFAULT_ALLOW),
                triggered_rules=(),
                conflict_resolved=False,
                adjusted_score=item.booking_prob,
                effective_hall_cap=effective_cap,
                hall_live_visitors=live,
                hall_occupancy_ratio=occupancy,
                policy_version=policy.version,
                reason="within live hall cap and no restriction triggered",
            )
            return ArbitratedExhibit(scored=item, decision=decision)

        winner = matches[0]
        if winner.action == ArbitrationAction.VETO:
            adjusted = 0.0
            final_action = ArbitrationAction.VETO
        else:
            adjusted = item.booking_prob
            for match in matches:
                adjusted *= match.score_multiplier
            adjusted = max(0.0, min(1.0, adjusted))
            final_action = winner.action

        decision = ArbitrationDecision(
            exhibit_id=item.exhibit_id,
            hall_id=item.hall_id,
            action=final_action,
            winning_rule=winner.rule_name,
            winning_priority=winner.priority,
            triggered_rules=tuple(matches),
            conflict_resolved=conflict_resolved,
            adjusted_score=adjusted,
            effective_hall_cap=effective_cap,
            hall_live_visitors=live,
            hall_occupancy_ratio=occupancy,
            policy_version=policy.version,
            reason=winner.detail,
        )
        return ArbitratedExhibit(scored=item, decision=decision)

    def arbitrate_batch(
        self,
        scored_items: Sequence[ScoredExhibit],
        policy: GalleryQuotaPolicy,
        party_size: int = 1,
        max_walk_minutes: float = 18.0,
    ) -> CrowdArbitrationSummary:
        allowed: list[ArbitratedExhibit] = []
        vetoed: list[ArbitratedExhibit] = []
        conflicts = 0
        for item in scored_items:
            result = self.evaluate_item(
                item=item,
                policy=policy,
                party_size=party_size,
                max_walk_minutes=max_walk_minutes,
            )
            if result.decision.conflict_resolved:
                conflicts += 1
            if result.decision.action == ArbitrationAction.VETO:
                vetoed.append(result)
            else:
                allowed.append(result)

        return CrowdArbitrationSummary(
            policy_version=policy.version,
            allowed_items=tuple(allowed),
            vetoed_items=tuple(vetoed),
            conflict_count=conflicts,
            hall_cap_snapshot=dict(policy.hall_caps),
        )
