"""Service facade for M1 gallery_feature_pack."""

from __future__ import annotations

import math
from typing import Any, Sequence

from .contracts import (
    ExhibitCandidate,
    FeaturePackResult,
    VisitorContext,
)
from .packer import GalleryFeaturePacker


class GalleryFeaturePackService:
    """Public service entrypoint for visitor/exhibit feature packing and parity verification."""

    def __init__(self, recency_decay: float = 0.82) -> None:
        self._packer = GalleryFeaturePacker(recency_decay=recency_decay)

    @staticmethod
    def parse_visitor(raw: dict[str, Any]) -> VisitorContext:
        def _optional_float(key: str) -> float | None:
            value = raw.get(key)
            if value is None:
                return None
            try:
                numeric = float(value)
            except (TypeError, ValueError):
                return None
            return numeric if math.isfinite(numeric) else None

        return VisitorContext(
            visitor_id=str(raw.get("visitor_id") or "anonymous_visitor"),
            preferred_themes=tuple(str(t) for t in raw.get("preferred_themes") or ()),
            recent_exhibit_ids=tuple(str(e) for e in raw.get("recent_exhibit_ids") or ()),
            recent_theme_history=tuple(str(t) for t in raw.get("recent_theme_history") or ()),
            recent_dwell_minutes=tuple(float(d) for d in raw.get("recent_dwell_minutes") or ()),
            max_walk_minutes=float(raw.get("max_walk_minutes", 18.0)),
            is_member=bool(raw.get("is_member", False)),
            visit_hour=int(raw.get("visit_hour", 11)),
            party_size=max(1, int(raw.get("party_size", 1))),
            gate_entry_hour=_optional_float("gate_entry_hour"),
            gallery_close_hour=_optional_float("gallery_close_hour"),
        )

    @staticmethod
    def parse_candidates(raw_items: Sequence[dict[str, Any]]) -> list[ExhibitCandidate]:
        parsed: list[ExhibitCandidate] = []
        for item in raw_items:
            parsed.append(
                ExhibitCandidate(
                    exhibit_id=str(item.get("exhibit_id") or ""),
                    title=str(item.get("title") or ""),
                    theme=str(item.get("theme") or ""),
                    hall_id=str(item.get("hall_id") or ""),
                    recall_channel=str(item.get("recall_channel") or "editorial"),
                    channel_raw_score=item.get("channel_raw_score"),
                    historical_ctr=item.get("historical_ctr"),
                    booking_rate=item.get("booking_rate"),
                    avg_dwell_minutes=item.get("avg_dwell_minutes"),
                    walk_minutes_from_gate=item.get("walk_minutes_from_gate"),
                    days_to_close=float(item.get("days_to_close", 30.0)),
                    days_since_open=float(item.get("days_since_open", 10.0)),
                    daily_impressions=int(item.get("daily_impressions", 1000)),
                    hall_live_visitors=int(item.get("hall_live_visitors", 0)),
                    hall_capacity=int(item.get("hall_capacity", 100)),
                    is_emergency_closed=bool(item.get("is_emergency_closed", False)),
                    curator_priority_tier=int(item.get("curator_priority_tier", 0)),
                    requires_timed_entry=bool(item.get("requires_timed_entry", False)),
                    audio_guide_available=bool(item.get("audio_guide_available", False)),
                )
            )
        return parsed

    def pack_visitor_candidates(
        self,
        visitor: VisitorContext,
        candidates: Sequence[ExhibitCandidate],
    ) -> FeaturePackResult:
        return self._packer.pack_single_visitor(visitor, candidates)

    def pack_from_payload(self, payload: dict[str, Any]) -> tuple[VisitorContext, FeaturePackResult]:
        visitor = self.parse_visitor(payload.get("visitor") or {})
        candidates = self.parse_candidates(payload.get("candidates") or [])
        return visitor, self._packer.pack_single_visitor(visitor, candidates)

    def pack_mixed_batch(
        self,
        visitors: Sequence[VisitorContext],
        candidates_per_visitor: Sequence[Sequence[ExhibitCandidate]],
    ) -> list[FeaturePackResult]:
        return self._packer.pack_mixed_batch(visitors, candidates_per_visitor)

    def max_batch_parity_drift(
        self,
        visitors: Sequence[VisitorContext],
        candidates_per_visitor: Sequence[Sequence[ExhibitCandidate]],
    ) -> float:
        """Return max absolute numerical drift between single-item and padded-batch packing."""
        batched = self._packer.pack_mixed_batch(visitors, candidates_per_visitor)
        max_drift = 0.0
        for visitor, cands, batch_res in zip(visitors, candidates_per_visitor, batched):
            single_res = self._packer.pack_single_visitor(visitor, cands)
            for sv, bv in zip(single_res.vectors, batch_res.vectors):
                for x, y in zip(sv.numeric_features, bv.numeric_features):
                    max_drift = max(max_drift, abs(x - y))
        return max_drift
