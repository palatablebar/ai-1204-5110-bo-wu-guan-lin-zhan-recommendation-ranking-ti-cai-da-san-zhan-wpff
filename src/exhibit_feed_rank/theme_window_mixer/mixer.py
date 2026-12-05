"""Heterogeneous multi-channel score calibration and sliding-window theme diversity mixer for M4."""

from __future__ import annotations

import math
from typing import Sequence

from exhibit_feed_rank.crowd_cap_arbiter.contracts import (
    ArbitratedExhibit,
    CrowdArbitrationSummary,
)
from exhibit_feed_rank.curator_quota_book.contracts import (
    GalleryQuotaPolicy,
    ThemeSlotAllocation,
)

from .contracts import (
    ChannelCalibrationStat,
    MixedExhibitItem,
    ThemeMixReport,
)


def _logistic_unit(z: float) -> float:
    if z >= 0.0:
        return 1.0 / (1.0 + math.exp(-z))
    ez = math.exp(z)
    return ez / (1.0 + ez)


def calibrate_heterogeneous_channels(
    items: Sequence[ArbitratedExhibit],
) -> tuple[dict[str, float], list[ChannelCalibrationStat]]:
    """Normalize heterogeneous recall channel scores onto a comparable [0, 1] scale.

    Prevents high-magnitude channels (e.g. closing_alert in 0..1000) from overshadowing
    unit-scale channels (e.g. collaborative in 0..1) via per-channel rank-percentile +
    robust z-score logistic blending.
    """
    if not items:
        return {}, []

    grouped: dict[str, list[ArbitratedExhibit]] = {}
    for item in items:
        grouped.setdefault(item.recall_channel, []).append(item)

    calibrated: dict[str, float] = {}
    stats: list[ChannelCalibrationStat] = []

    for channel in sorted(grouped):
        bucket = grouped[channel]
        raw_vals = [it.channel_raw_score for it in bucket]
        count = len(raw_vals)
        mean_val = sum(raw_vals) / count
        variance = sum((v - mean_val) ** 2 for v in raw_vals) / count
        std_val = math.sqrt(variance)
        stats.append(
            ChannelCalibrationStat(
                channel=channel,
                item_count=count,
                raw_min=min(raw_vals),
                raw_max=max(raw_vals),
                raw_mean=mean_val,
                raw_std=std_val,
            )
        )

        if count == 1:
            # Single-item channel receives neutral calibration bounded near 0.5..0.7
            single_item = bucket[0]
            bounded = 0.50 + 0.15 * math.tanh(single_item.channel_raw_score / (abs(single_item.channel_raw_score) + 10.0))
            calibrated[single_item.exhibit_id] = max(0.0, min(1.0, bounded))
            continue

        # Compute average ranks for ties so equal raw scores receive identical calibrated values
        sorted_pairs = sorted(
            [(it.channel_raw_score, it.exhibit_id) for it in bucket],
            key=lambda p: (p[0], p[1]),
        )
        rank_by_id: dict[str, float] = {}
        idx = 0
        while idx < count:
            end = idx
            while end + 1 < count and abs(sorted_pairs[end + 1][0] - sorted_pairs[idx][0]) <= 1e-12:
                end += 1
            avg_rank = 0.5 * (idx + end)
            pct = avg_rank / float(count - 1)
            for pos in range(idx, end + 1):
                rank_by_id[sorted_pairs[pos][1]] = pct
            idx = end + 1

        for it in bucket:
            pct_score = rank_by_id[it.exhibit_id]
            if std_val > 1e-9:
                z_norm = (it.channel_raw_score - mean_val) / std_val
                z_score = _logistic_unit(z_norm)
            else:
                z_score = 0.5
            # Blend distribution-free percentile rank (0.55) with z-score shape (0.45)
            calibrated[it.exhibit_id] = max(0.0, min(1.0, 0.55 * pct_score + 0.45 * z_score))

    return calibrated, stats


def count_window_violations(
    themes: Sequence[str],
    window_size: int,
    max_per_theme: int,
) -> int:
    if window_size <= 1 or len(themes) <= 1:
        return 0
    violations = 0
    for start in range(len(themes)):
        end = min(len(themes), start + window_size)
        window = themes[start:end]
        counts: dict[str, int] = {}
        for t in window:
            counts[t] = counts.get(t, 0) + 1
        if any(c > max_per_theme for c in counts.values()):
            violations += 1
    return violations


class ThemeWindowMixerEngine:
    """Reranks allowed exhibits using calibrated multi-channel scores, M6 theme quotas, and sliding windows."""

    def __init__(self, ctr_weight: float = 0.65, channel_weight: float = 0.35) -> None:
        if ctr_weight < 0.0 or channel_weight < 0.0 or (ctr_weight + channel_weight) <= 0.0:
            raise ValueError("ctr_weight and channel_weight must be non-negative with positive sum")
        total = ctr_weight + channel_weight
        self.ctr_weight = ctr_weight / total
        self.channel_weight = channel_weight / total

    def _window_count_for(
        self,
        selected_themes: Sequence[str],
        candidate_theme: str,
        window_size: int,
    ) -> int:
        if window_size <= 1 or not selected_themes:
            return 0
        lookback = selected_themes[-(window_size - 1) :]
        return sum(1 for t in lookback if t == candidate_theme)

    def mix(
        self,
        arbitration_summary: CrowdArbitrationSummary,
        policy: GalleryQuotaPolicy,
        slot_allocation: ThemeSlotAllocation,
    ) -> ThemeMixReport:
        allowed = list(arbitration_summary.allowed_items)
        if not allowed:
            return ThemeMixReport(
                policy_version=policy.version,
                window_size=policy.window_size,
                max_per_theme_in_window=policy.max_per_theme_in_window,
                total_slots=policy.total_slots,
                target_theme_quota=dict(slot_allocation.allocations),
                actual_theme_counts={},
                items=(),
                overflow_items=(),
                window_violations=0,
                channel_stats=(),
            )

        calibrated_map, channel_stats = calibrate_heterogeneous_channels(allowed)

        # Build scored pool sorted deterministically by blended score descending
        pool: list[tuple[float, float, ArbitratedExhibit]] = []
        for item in allowed:
            cal_ch = calibrated_map.get(item.exhibit_id, 0.5)
            ctr_adj = item.decision.adjusted_score
            blended = self.ctr_weight * ctr_adj + self.channel_weight * cal_ch
            pool.append((blended, cal_ch, item))
        pool.sort(key=lambda row: (-row[0], row[2].exhibit_id))

        target_quota = dict(slot_allocation.allocations)
        actual_counts: dict[str, int] = {}
        selected_items: list[MixedExhibitItem] = []
        selected_themes: list[str] = []
        remaining = list(pool)
        limit_slots = min(policy.total_slots, len(remaining))

        for slot_idx in range(limit_slots):
            top_exhibit_id = remaining[0][2].exhibit_id
            chosen_pos: int | None = None

            # Tier 1: satisfies BOTH sliding-window theme cap AND M6 Hamilton theme quota
            for pos, (_, _, cand) in enumerate(remaining):
                w_cnt = self._window_count_for(selected_themes, cand.theme, policy.window_size)
                used_q = actual_counts.get(cand.theme, 0)
                limit_q = target_quota.get(cand.theme, policy.total_slots)
                if w_cnt < policy.max_per_theme_in_window and used_q < limit_q:
                    chosen_pos = pos
                    break

            # Tier 2: satisfies sliding-window theme cap (relaxes theme quota if pool scarce)
            if chosen_pos is None:
                for pos, (_, _, cand) in enumerate(remaining):
                    w_cnt = self._window_count_for(selected_themes, cand.theme, policy.window_size)
                    if w_cnt < policy.max_per_theme_in_window:
                        chosen_pos = pos
                        break

            # Tier 3: extreme single-theme scarcity fallback — pick highest remaining
            if chosen_pos is None:
                chosen_pos = 0

            blended, cal_ch, chosen = remaining.pop(chosen_pos)
            prev_win_cnt = self._window_count_for(selected_themes, chosen.theme, policy.window_size)
            new_theme_count = actual_counts.get(chosen.theme, 0) + 1
            actual_counts[chosen.theme] = new_theme_count
            selected_themes.append(chosen.theme)

            selected_items.append(
                MixedExhibitItem(
                    slot_index=slot_idx + 1,
                    exhibit_id=chosen.exhibit_id,
                    theme=chosen.theme,
                    hall_id=chosen.hall_id,
                    recall_channel=chosen.recall_channel,
                    raw_channel_score=chosen.channel_raw_score,
                    calibrated_channel_score=cal_ch,
                    arbitrated_ctr_score=chosen.decision.adjusted_score,
                    blended_score=blended,
                    window_theme_count=prev_win_cnt + 1,
                    quota_bucket_used=new_theme_count,
                    quota_bucket_limit=target_quota.get(chosen.theme, policy.total_slots),
                    diversity_deferred=(chosen.exhibit_id != top_exhibit_id),
                    policy_version=policy.version,
                    arbitrated=chosen,
                )
            )

        overflow: list[MixedExhibitItem] = []
        for idx, (blended, cal_ch, item) in enumerate(remaining):
            overflow.append(
                MixedExhibitItem(
                    slot_index=limit_slots + idx + 1,
                    exhibit_id=item.exhibit_id,
                    theme=item.theme,
                    hall_id=item.hall_id,
                    recall_channel=item.recall_channel,
                    raw_channel_score=item.channel_raw_score,
                    calibrated_channel_score=cal_ch,
                    arbitrated_ctr_score=item.decision.adjusted_score,
                    blended_score=blended,
                    window_theme_count=0,
                    quota_bucket_used=actual_counts.get(item.theme, 0),
                    quota_bucket_limit=target_quota.get(item.theme, policy.total_slots),
                    diversity_deferred=True,
                    policy_version=policy.version,
                    arbitrated=item,
                )
            )

        violations = count_window_violations(
            selected_themes,
            window_size=policy.window_size,
            max_per_theme=policy.max_per_theme_in_window,
        )
        return ThemeMixReport(
            policy_version=policy.version,
            window_size=policy.window_size,
            max_per_theme_in_window=policy.max_per_theme_in_window,
            total_slots=policy.total_slots,
            target_theme_quota=target_quota,
            actual_theme_counts=actual_counts,
            items=tuple(selected_items),
            overflow_items=tuple(overflow),
            window_violations=violations,
            channel_stats=tuple(channel_stats),
        )
