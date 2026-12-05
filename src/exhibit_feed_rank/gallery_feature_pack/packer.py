"""Core masked sequence encoder and safe feature vector packer for M1."""

from __future__ import annotations

import math
from typing import Iterable, Sequence

from .contracts import (
    CANONICAL_THEMES,
    ExhibitCandidate,
    FeaturePackResult,
    PackedExhibitVector,
    VisitorContext,
)

PAD_THEME_TOKEN = "<PAD>"
DEFAULT_CTR_PRIOR = 0.12
DEFAULT_BOOKING_PRIOR = 0.20
DEFAULT_DWELL_MINUTES = 30.0
DEFAULT_WALK_MINUTES = 12.0


def _sanitize_finite(
    value: float | None,
    fallback: float,
    low: float,
    high: float,
    flag_name: str,
    flags: list[str],
) -> float:
    if value is None or isinstance(value, bool):
        flags.append(flag_name)
        return fallback
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        flags.append(flag_name)
        return fallback
    if not math.isfinite(numeric):
        flags.append(flag_name)
        return fallback
    if numeric < low or numeric > high:
        flags.append(f"{flag_name}_clamped")
        return max(low, min(high, numeric))
    return numeric


def _normalize_theme(raw_theme: str) -> str:
    cleaned = str(raw_theme or "").strip().lower()
    if cleaned in CANONICAL_THEMES:
        return cleaned
    aliases = {
        "painting": "calligraphy",
        "ink": "calligraphy",
        "shuhua": "calligraphy",
        "bronzes": "bronze",
        "qingtong": "bronze",
        "ceramics": "ceramic",
        "porcelain": "ceramic",
        "taoci": "ceramic",
        "digital": "digital_art",
        "media": "digital_art",
    }
    return aliases.get(cleaned, cleaned or "other")


class MaskedHistoryEncoder:
    """Encodes variable-length visitor exhibit history with strict binary padding masks.

    Guarantees exact equivalence between single-request encoding and padded mixed-length
    batch encoding: padded positions carry mask=0.0 and never leak into
    recency decay weights, theme affinity numerators, or dwell denominators.
    """

    def __init__(self, recency_decay: float = 0.82) -> None:
        if not (0.1 <= recency_decay <= 1.0):
            raise ValueError("recency_decay must be inside [0.1, 1.0]")
        self.recency_decay = recency_decay

    def pad_visitor_histories(
        self,
        visitors: Sequence[VisitorContext],
    ) -> tuple[list[list[str]], list[list[float]], list[list[float]], int]:
        if not visitors:
            return [], [], [], 0
        raw_lengths = [
            min(len(v.recent_theme_history), len(v.recent_dwell_minutes))
            if v.recent_dwell_minutes
            else len(v.recent_theme_history)
            for v in visitors
        ]
        max_len = max(raw_lengths) if raw_lengths else 0
        padded_themes: list[list[str]] = []
        padded_dwells: list[list[float]] = []
        masks: list[list[float]] = []

        for visitor, valid_len in zip(visitors, raw_lengths):
            themes_row: list[str] = []
            dwells_row: list[float] = []
            mask_row: list[float] = []
            for idx in range(max_len):
                if idx < valid_len:
                    themes_row.append(_normalize_theme(visitor.recent_theme_history[idx]))
                    raw_dwell = (
                        visitor.recent_dwell_minutes[idx]
                        if idx < len(visitor.recent_dwell_minutes)
                        else DEFAULT_DWELL_MINUTES
                    )
                    dwell_val = (
                        float(raw_dwell)
                        if raw_dwell is not None and math.isfinite(float(raw_dwell)) and float(raw_dwell) > 0.0
                        else DEFAULT_DWELL_MINUTES
                    )
                    dwells_row.append(min(180.0, dwell_val))
                    mask_row.append(1.0)
                else:
                    themes_row.append(PAD_THEME_TOKEN)
                    dwells_row.append(0.0)
                    mask_row.append(0.0)
            padded_themes.append(themes_row)
            padded_dwells.append(dwells_row)
            masks.append(mask_row)
        return padded_themes, padded_dwells, masks, max_len

    def encode_masked_row(
        self,
        padded_themes: Sequence[str],
        padded_dwells: Sequence[float],
        mask: Sequence[float],
    ) -> tuple[dict[str, float], float, int, float]:
        """Compute theme affinity distribution and average dwell using ONLY active mask positions."""
        active_indices = [i for i, m in enumerate(mask) if m > 0.5]
        valid_len = len(active_indices)
        if valid_len == 0:
            return {t: 0.0 for t in CANONICAL_THEMES}, DEFAULT_DWELL_MINUTES, 0, 0.0

        theme_weights: dict[str, float] = {t: 0.0 for t in CANONICAL_THEMES}
        weight_sum = 0.0
        weighted_dwell_sum = 0.0

        # Distance from the most recent ACTIVE token (independent of trailing padding length!)
        for order_pos, idx in enumerate(active_indices):
            age_steps = (valid_len - 1) - order_pos
            m_val = mask[idx]
            decay_w = (self.recency_decay ** age_steps) * m_val
            dwell = padded_dwells[idx] * m_val
            token = padded_themes[idx]
            weight_sum += decay_w
            weighted_dwell_sum += decay_w * dwell
            if token in theme_weights:
                theme_weights[token] += decay_w * (0.5 + min(dwell / 60.0, 1.5))

        if weight_sum <= 0.0:
            return {t: 0.0 for t in CANONICAL_THEMES}, DEFAULT_DWELL_MINUTES, valid_len, 0.0

        mean_dwell = weighted_dwell_sum / weight_sum
        affinity_norm = sum(theme_weights.values())
        if affinity_norm > 0.0:
            affinities = {k: v / affinity_norm for k, v in theme_weights.items()}
        else:
            affinities = {k: 0.0 for k in CANONICAL_THEMES}
        return affinities, mean_dwell, valid_len, weight_sum


class GalleryFeaturePacker:
    """Packs museum visitor context and exhibit candidates into deterministic numeric feature vectors."""

    def __init__(self, recency_decay: float = 0.82) -> None:
        self.encoder = MaskedHistoryEncoder(recency_decay=recency_decay)

    def _build_single_vector(
        self,
        visitor: VisitorContext,
        candidate: ExhibitCandidate,
        theme_affinities: dict[str, float],
        visitor_mean_dwell: float,
        history_len: int,
        mask_weight_sum: float,
    ) -> PackedExhibitVector:
        flags: list[str] = []
        norm_theme = _normalize_theme(candidate.theme)
        if norm_theme not in CANONICAL_THEMES:
            flags.append("unknown_theme")

        ctr = _sanitize_finite(
            candidate.historical_ctr,
            DEFAULT_CTR_PRIOR,
            0.0,
            1.0,
            "missing_ctr_stats",
            flags,
        )
        booking = _sanitize_finite(
            candidate.booking_rate,
            DEFAULT_BOOKING_PRIOR,
            0.0,
            1.0,
            "missing_booking_stats",
            flags,
        )
        exhibit_dwell = _sanitize_finite(
            candidate.avg_dwell_minutes,
            DEFAULT_DWELL_MINUTES,
            5.0,
            180.0,
            "invalid_dwell_minutes",
            flags,
        )
        walk_mins = _sanitize_finite(
            candidate.walk_minutes_from_gate,
            DEFAULT_WALK_MINUTES,
            0.0,
            120.0,
            "invalid_walk_minutes",
            flags,
        )
        raw_channel_score = _sanitize_finite(
            candidate.channel_raw_score,
            0.0,
            -1e6,
            1e6,
            "missing_channel_score",
            flags,
        )

        preferred_set = {_normalize_theme(t) for t in visitor.preferred_themes}
        theme_pref_hit = 1.0 if norm_theme in preferred_set else 0.0
        masked_affinity = theme_affinities.get(norm_theme, 0.0)
        dwell_diff = abs(exhibit_dwell - visitor_mean_dwell)
        masked_dwell_ratio = max(0.0, 1.0 - min(dwell_diff / 60.0, 1.0))

        walk_budget = max(1.0, float(visitor.max_walk_minutes))
        walk_comfort = max(0.0, min(1.0, 1.0 - max(0.0, walk_mins - walk_budget) / (walk_budget + 10.0)))

        cap = max(1, int(candidate.hall_capacity))
        live = max(0, int(candidate.hall_live_visitors))
        headroom = max(0.0, min(1.0, 1.0 - (live / float(cap))))

        days_to_close = float(candidate.days_to_close) if math.isfinite(float(candidate.days_to_close)) else 30.0
        if days_to_close <= 0.0:
            closing_hint = 0.0
            flags.append("already_closed")
        else:
            closing_hint = max(0.0, min(1.0, math.exp(-days_to_close / 10.0)))

        days_open = max(0.0, float(candidate.days_since_open))
        freshness_hint = max(0.0, min(1.0, math.exp(-days_open / 14.0)))

        if candidate.requires_timed_entry:
            member_fit = 1.0 if visitor.is_member else 0.35
        else:
            member_fit = 0.75

        audio_bonus = 1.0 if candidate.audio_guide_available else 0.0
        curator_norm = max(0.0, min(1.0, float(candidate.curator_priority_tier) / 2.0))

        if history_len == 0:
            flags.append("cold_visitor_history")
        if candidate.exhibit_id in set(visitor.recent_exhibit_ids):
            flags.append("recently_visited_exhibit")

        numeric = (
            ctr,
            booking,
            theme_pref_hit,
            masked_affinity,
            masked_dwell_ratio,
            walk_comfort,
            headroom,
            closing_hint,
            freshness_hint,
            member_fit,
            audio_bonus,
            curator_norm,
        )
        return PackedExhibitVector(
            exhibit_id=candidate.exhibit_id.strip(),
            theme=norm_theme,
            hall_id=candidate.hall_id.strip(),
            recall_channel=candidate.recall_channel.strip() or "unknown",
            channel_raw_score=raw_channel_score,
            numeric_features=numeric,
            history_length=history_len,
            mask_weight_sum=mask_weight_sum,
            quality_flags=tuple(flags),
            candidate=candidate,
        )

    def pack_single_visitor(
        self,
        visitor: VisitorContext,
        candidates: Iterable[ExhibitCandidate],
    ) -> FeaturePackResult:
        """Pack one visitor's candidates with empty-candidate safe semantics."""
        candidate_list = list(candidates)
        if not candidate_list:
            return FeaturePackResult(
                visitor_id=visitor.visitor_id,
                vectors=(),
                dropped_invalid_ids=(),
                empty_reason="no_candidates_supplied",
                padding_width=len(visitor.recent_theme_history),
            )
        results = self.pack_mixed_batch([visitor], [candidate_list])
        return results[0]

    def pack_mixed_batch(
        self,
        visitors: Sequence[VisitorContext],
        candidates_per_visitor: Sequence[Sequence[ExhibitCandidate]],
    ) -> list[FeaturePackResult]:
        """Pack a mixed-length batch of visitors with strict padding mask invariance."""
        if len(visitors) != len(candidates_per_visitor):
            raise ValueError("visitors and candidates_per_visitor length mismatch")
        if not visitors:
            return []

        padded_themes, padded_dwells, masks, max_len = self.encoder.pad_visitor_histories(visitors)
        batch_results: list[FeaturePackResult] = []

        for idx, visitor in enumerate(visitors):
            raw_candidates = list(candidates_per_visitor[idx])
            if not raw_candidates:
                batch_results.append(
                    FeaturePackResult(
                        visitor_id=visitor.visitor_id,
                        vectors=(),
                        dropped_invalid_ids=(),
                        empty_reason="no_candidates_supplied",
                        padding_width=max_len,
                    )
                )
                continue

            affinities, mean_dwell, valid_len, weight_sum = self.encoder.encode_masked_row(
                padded_themes[idx],
                padded_dwells[idx],
                masks[idx],
            )
            vectors: list[PackedExhibitVector] = []
            dropped: list[str] = []
            seen_ids: set[str] = set()

            for cand in raw_candidates:
                exh_id = str(cand.exhibit_id or "").strip()
                hall_id = str(cand.hall_id or "").strip()
                if not exh_id or not hall_id:
                    dropped.append(exh_id or "<missing_exhibit_id>")
                    continue
                if exh_id in seen_ids:
                    dropped.append(f"{exh_id}#dup")
                    continue
                seen_ids.add(exh_id)
                vectors.append(
                    self._build_single_vector(
                        visitor=visitor,
                        candidate=cand,
                        theme_affinities=affinities,
                        visitor_mean_dwell=mean_dwell,
                        history_len=valid_len,
                        mask_weight_sum=weight_sum,
                    )
                )

            empty_reason = None if vectors else "all_candidates_invalid_or_dropped"
            batch_results.append(
                FeaturePackResult(
                    visitor_id=visitor.visitor_id,
                    vectors=tuple(vectors),
                    dropped_invalid_ids=tuple(dropped),
                    empty_reason=empty_reason,
                    padding_width=max_len,
                )
            )
        return batch_results
