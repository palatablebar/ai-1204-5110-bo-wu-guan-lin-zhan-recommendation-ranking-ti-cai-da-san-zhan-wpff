"""Numerically stable CTR scoring, softmax/sigmoid, and temperature-scaled abstention for M2."""

from __future__ import annotations

import math
from typing import Sequence

from exhibit_feed_rank.gallery_feature_pack.contracts import (
    FeaturePackResult,
    PackedExhibitVector,
)

from .contracts import (
    CtrBatchScoreReport,
    CtrModelConfig,
    ScoredExhibit,
    TemperatureFitReport,
)

DEGRADED_FEATURE_FLAGS = frozenset(
    {
        "missing_ctr_stats",
        "missing_ctr_stats_clamped",
        "missing_booking_stats",
        "missing_booking_stats_clamped",
        "missing_channel_score",
    }
)


def stable_sigmoid(logit: float) -> float:
    """Overflow-safe logistic sigmoid supporting arbitrary finite magnitudes."""
    if not math.isfinite(logit):
        return 0.5 if math.isnan(logit) else (1.0 if logit > 0.0 else 0.0)
    if logit >= 0.0:
        z = math.exp(-logit)
        return 1.0 / (1.0 + z)
    z = math.exp(logit)
    return z / (1.0 + z)


def stable_log_loss_single(logit: float, label: int) -> float:
    """Numerically stable binary cross-entropy loss using max(z, 0) - z*y + log1p(exp(-|z|))."""
    y = 1.0 if label > 0 else 0.0
    return max(logit, 0.0) - logit * y + math.log1p(math.exp(-abs(logit)))


def stable_softmax(logits: Sequence[float], temperature: float = 1.0) -> list[float]:
    """Max-shifted softmax preventing exp overflow and underflow division by zero."""
    if not logits:
        return []
    temp = float(temperature)
    if not math.isfinite(temp) or temp <= 0.0:
        raise ValueError("temperature must be a finite positive float")

    scaled = [float(z) / temp for z in logits]
    finite_vals = [v for v in scaled if math.isfinite(v)]
    if not finite_vals:
        uniform = 1.0 / len(scaled)
        return [uniform for _ in scaled]

    max_val = max(finite_vals)
    exps: list[float] = []
    for val in scaled:
        if not math.isfinite(val):
            exps.append(0.0)
        else:
            shifted = val - max_val
            exps.append(0.0 if shifted < -745.0 else math.exp(shifted))

    denom = sum(exps)
    if denom <= 0.0 or not math.isfinite(denom):
        uniform = 1.0 / len(scaled)
        return [uniform for _ in scaled]
    return [val / denom for val in exps]


def binary_entropy_bits(prob: float) -> float:
    """Normalized Shannon entropy in [0, 1] bits for binary booking probability."""
    p = max(1e-12, min(1.0 - 1e-12, prob))
    return -(p * math.log2(p) + (1.0 - p) * math.log2(1.0 - p))


def compute_ece(probs: Sequence[float], labels: Sequence[int], num_bins: int = 10) -> float:
    """Expected Calibration Error (ECE) over equal-width probability bins."""
    n = len(probs)
    if n == 0 or n != len(labels):
        return 0.0
    bin_sums = [0.0] * num_bins
    bin_hits = [0.0] * num_bins
    bin_counts = [0] * num_bins
    for p, y in zip(probs, labels):
        idx = min(num_bins - 1, max(0, int(p * num_bins)))
        bin_sums[idx] += p
        bin_hits[idx] += 1.0 if y > 0 else 0.0
        bin_counts[idx] += 1
    ece = 0.0
    for b in range(num_bins):
        if bin_counts[b] > 0:
            avg_conf = bin_sums[b] / bin_counts[b]
            avg_acc = bin_hits[b] / bin_counts[b]
            ece += (bin_counts[b] / n) * abs(avg_acc - avg_conf)
    return ece


class BookingCtrCalibrator:
    """Computes museum booking CTR probabilities with temperature scaling and abstention."""

    def __init__(self, config: CtrModelConfig | None = None) -> None:
        self.config = config or CtrModelConfig()
        if self.config.temperature <= 0.0 or not math.isfinite(self.config.temperature):
            raise ValueError("CtrModelConfig.temperature must be finite and > 0")

    def compute_raw_logit(self, vector: PackedExhibitVector) -> float:
        weights = self.config.feature_weights
        feats = vector.numeric_features
        limit = min(len(weights), len(feats))
        linear_part = self.config.bias
        for idx in range(limit):
            linear_part += weights[idx] * feats[idx]

        # Bilinear cross-term: booking_rate * (theme_pref_hit + masked_theme_affinity)
        if len(feats) >= 4:
            cross_term = feats[1] * (0.5 * feats[2] + 0.5 * feats[3])
            linear_part += self.config.interaction_weight * cross_term
        return linear_part

    def _should_abstain(
        self,
        calibrated_prob: float,
        entropy: float,
        quality_flags: Sequence[str],
    ) -> tuple[bool, str | None]:
        flag_set = set(quality_flags)
        degraded_hits = sorted(flag_set & DEGRADED_FEATURE_FLAGS)
        if len(degraded_hits) >= 2:
            return True, f"degraded_feature_inputs:{','.join(degraded_hits)}"

        confidence = max(calibrated_prob, 1.0 - calibrated_prob)
        if confidence < self.config.min_confidence:
            return True, f"low_calibrated_confidence:{confidence:.4f}<{self.config.min_confidence:.4f}"
        if entropy > self.config.max_normalized_entropy:
            return True, f"high_prediction_entropy:{entropy:.4f}>{self.config.max_normalized_entropy:.4f}"
        return False, None

    def score_pack(self, pack_result: FeaturePackResult) -> CtrBatchScoreReport:
        if pack_result.is_empty:
            return CtrBatchScoreReport(
                visitor_id=pack_result.visitor_id,
                scored_items=(),
                abstained_count=0,
                mean_booking_prob=0.0,
                temperature_used=self.config.temperature,
                softmax_checksum=0.0,
                empty_input=True,
            )

        raw_logits = [self.compute_raw_logit(vec) for vec in pack_result.vectors]
        attention_weights = stable_softmax(raw_logits, temperature=self.config.temperature)

        scored: list[ScoredExhibit] = []
        abstained_count = 0
        prob_sum = 0.0

        for vec, raw_z, attn_w in zip(pack_result.vectors, raw_logits, attention_weights):
            cal_z = raw_z / self.config.temperature
            cal_prob = stable_sigmoid(cal_z)
            entropy = binary_entropy_bits(cal_prob)
            abstained, reason = self._should_abstain(cal_prob, entropy, vec.quality_flags)
            final_prob = self.config.fallback_prior if abstained else cal_prob
            if abstained:
                abstained_count += 1
            prob_sum += final_prob
            scored.append(
                ScoredExhibit(
                    exhibit_id=vec.exhibit_id,
                    theme=vec.theme,
                    hall_id=vec.hall_id,
                    recall_channel=vec.recall_channel,
                    channel_raw_score=vec.channel_raw_score,
                    raw_logit=raw_z,
                    calibrated_logit=cal_z,
                    booking_prob=final_prob,
                    ranking_attention_weight=attn_w,
                    uncertainty_entropy=entropy,
                    abstained=abstained,
                    abstention_reason=reason,
                    quality_flags=vec.quality_flags,
                    candidate=vec.candidate,
                )
            )

        return CtrBatchScoreReport(
            visitor_id=pack_result.visitor_id,
            scored_items=tuple(scored),
            abstained_count=abstained_count,
            mean_booking_prob=prob_sum / len(scored),
            temperature_used=self.config.temperature,
            softmax_checksum=sum(attention_weights),
            empty_input=False,
        )

    def fit_temperature(
        self,
        validation_logits: Sequence[float],
        validation_labels: Sequence[int],
        candidate_grid: Sequence[float] | None = None,
    ) -> TemperatureFitReport:
        """Select optimal scalar temperature minimizing validation NLL."""
        if not validation_logits or len(validation_logits) != len(validation_labels):
            return TemperatureFitReport(
                best_temperature=self.config.temperature,
                raw_nll=0.0,
                calibrated_nll=0.0,
                ece_before=0.0,
                ece_after=0.0,
                sample_size=0,
            )

        grid = list(candidate_grid) if candidate_grid else [round(0.4 + 0.05 * i, 2) for i in range(65)]
        n = len(validation_logits)
        raw_probs = [stable_sigmoid(z) for z in validation_logits]
        raw_nll = sum(stable_log_loss_single(z, y) for z, y in zip(validation_logits, validation_labels)) / n
        ece_before = compute_ece(raw_probs, validation_labels)

        best_temp = 1.0
        best_nll = raw_nll
        for temp in grid:
            if temp <= 0.0:
                continue
            nll = sum(
                stable_log_loss_single(z / temp, y)
                for z, y in zip(validation_logits, validation_labels)
            ) / n
            if nll < best_nll:
                best_nll = nll
                best_temp = temp

        cal_probs = [stable_sigmoid(z / best_temp) for z in validation_logits]
        ece_after = compute_ece(cal_probs, validation_labels)
        return TemperatureFitReport(
            best_temperature=best_temp,
            raw_nll=raw_nll,
            calibrated_nll=best_nll,
            ece_before=ece_before,
            ece_after=ece_after,
            sample_size=n,
        )
