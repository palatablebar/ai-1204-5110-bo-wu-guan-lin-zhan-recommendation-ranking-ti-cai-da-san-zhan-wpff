"""Service facade for M2 booking_ctr_scorer."""

from __future__ import annotations

from typing import Mapping, Sequence

from exhibit_feed_rank.gallery_feature_pack.contracts import FeaturePackResult

from .calibrator import BookingCtrCalibrator, stable_sigmoid, stable_softmax
from .contracts import CtrBatchScoreReport, CtrModelConfig, TemperatureFitReport


class BookingCtrScorerService:
    """Public service facade for museum booking CTR fine scoring and calibration."""

    def __init__(self, config: CtrModelConfig | None = None) -> None:
        self._config = config or CtrModelConfig()
        self._calibrator = BookingCtrCalibrator(config=self._config)

    @classmethod
    def from_mapping(cls, raw: Mapping[str, float]) -> "BookingCtrScorerService":
        defaults = CtrModelConfig()
        cfg = CtrModelConfig(
            feature_weights=defaults.feature_weights,
            bias=float(raw.get("bias", defaults.bias)),
            interaction_weight=float(raw.get("interaction_weight", defaults.interaction_weight)),
            temperature=float(raw.get("temperature", defaults.temperature)),
            min_confidence=float(raw.get("min_confidence", defaults.min_confidence)),
            max_normalized_entropy=float(
                raw.get("max_normalized_entropy", defaults.max_normalized_entropy)
            ),
            fallback_prior=float(raw.get("fallback_prior", defaults.fallback_prior)),
        )
        return cls(config=cfg)

    @property
    def config(self) -> CtrModelConfig:
        return self._config

    def score_packed_features(self, pack_result: FeaturePackResult) -> CtrBatchScoreReport:
        return self._calibrator.score_pack(pack_result)

    def calibrate_temperature(
        self,
        validation_logits: Sequence[float],
        validation_labels: Sequence[int],
    ) -> TemperatureFitReport:
        return self._calibrator.fit_temperature(validation_logits, validation_labels)

    @staticmethod
    def sigmoid(logit: float) -> float:
        return stable_sigmoid(logit)

    @staticmethod
    def softmax(logits: Sequence[float], temperature: float = 1.0) -> list[float]:
        return stable_softmax(logits, temperature=temperature)
