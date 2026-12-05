"""Service facade for M3 crowd_cap_arbiter."""

from __future__ import annotations

from typing import Sequence

from exhibit_feed_rank.booking_ctr_scorer.contracts import (
    CtrBatchScoreReport,
    ScoredExhibit,
)
from exhibit_feed_rank.curator_quota_book.contracts import GalleryQuotaPolicy

from .arbiter import CrowdCapArbiterEngine, DEFAULT_RULES, RuleEvaluator
from .contracts import ArbitratedExhibit, CrowdArbitrationSummary


class CrowdCapArbiterService:
    """Public service facade for live museum crowd cap enforcement and conflict resolution."""

    def __init__(self, rules: Sequence[RuleEvaluator] | None = None) -> None:
        self._engine = CrowdCapArbiterEngine(rules=rules or DEFAULT_RULES)

    def arbitrate_report(
        self,
        score_report: CtrBatchScoreReport,
        policy: GalleryQuotaPolicy,
        party_size: int = 1,
        max_walk_minutes: float = 18.0,
    ) -> CrowdArbitrationSummary:
        return self._engine.arbitrate_batch(
            scored_items=score_report.scored_items,
            policy=policy,
            party_size=max(1, int(party_size)),
            max_walk_minutes=float(max_walk_minutes),
        )

    def arbitrate_items(
        self,
        scored_items: Sequence[ScoredExhibit],
        policy: GalleryQuotaPolicy,
        party_size: int = 1,
        max_walk_minutes: float = 18.0,
    ) -> CrowdArbitrationSummary:
        return self._engine.arbitrate_batch(
            scored_items=scored_items,
            policy=policy,
            party_size=max(1, int(party_size)),
            max_walk_minutes=float(max_walk_minutes),
        )

    def evaluate_single(
        self,
        scored_item: ScoredExhibit,
        policy: GalleryQuotaPolicy,
        party_size: int = 1,
        max_walk_minutes: float = 18.0,
    ) -> ArbitratedExhibit:
        return self._engine.evaluate_item(
            item=scored_item,
            policy=policy,
            party_size=max(1, int(party_size)),
            max_walk_minutes=float(max_walk_minutes),
        )
