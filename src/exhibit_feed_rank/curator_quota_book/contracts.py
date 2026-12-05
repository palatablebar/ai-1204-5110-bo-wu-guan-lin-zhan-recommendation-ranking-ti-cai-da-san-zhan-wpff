"""Data contracts and domain exceptions for M6 curator_quota_book."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class QuotaVersionConflictError(RuntimeError):
    """Raised when an optimistic-lock quota update submits a stale policy version."""

    def __init__(self, policy_id: str, expected_version: int, actual_version: int) -> None:
        self.policy_id = policy_id
        self.expected_version = expected_version
        self.actual_version = actual_version
        super().__init__(
            f"quota policy '{policy_id}' version conflict: expected v{expected_version}, "
            f"actual v{actual_version}"
        )


@dataclass(frozen=True)
class GalleryQuotaPolicy:
    policy_id: str
    version: int
    total_slots: int
    window_size: int
    max_per_theme_in_window: int
    hall_caps: dict[str, int]
    theme_weights: dict[str, float]
    updated_by: str
    updated_at: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "policy_id": self.policy_id,
            "version": self.version,
            "total_slots": self.total_slots,
            "window_size": self.window_size,
            "max_per_theme_in_window": self.max_per_theme_in_window,
            "hall_caps": dict(self.hall_caps),
            "theme_weights": dict(self.theme_weights),
            "updated_by": self.updated_by,
            "updated_at": self.updated_at,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class ThemeSlotAllocation:
    policy_version: int
    total_slots: int
    allocations: dict[str, int]
    exact_shares: dict[str, float]
    remainders: dict[str, float]
    conservation_delta: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "policy_version": self.policy_version,
            "total_slots": self.total_slots,
            "allocations": dict(self.allocations),
            "exact_shares": {k: round(v, 6) for k, v in self.exact_shares.items()},
            "remainders": {k: round(v, 6) for k, v in self.remainders.items()},
            "conservation_delta": self.conservation_delta,
        }


@dataclass(frozen=True)
class QuotaUpdateRequest:
    policy_id: str
    expected_version: int
    total_slots: int | None = None
    window_size: int | None = None
    max_per_theme_in_window: int | None = None
    hall_caps: dict[str, int] | None = None
    theme_weights: dict[str, float] | None = None
    updated_by: str = "curator_operator"
    reason: str = "live crowd and quota adjustment"


@dataclass(frozen=True)
class QuotaUpdateResult:
    policy: GalleryQuotaPolicy
    allocation: ThemeSlotAllocation
    previous_version: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "previous_version": self.previous_version,
            "policy": self.policy.to_dict(),
            "allocation": self.allocation.to_dict(),
        }


@dataclass(frozen=True)
class QuotaRevisionEntry:
    revision_id: int
    policy_id: str
    from_version: int
    to_version: int
    hall_caps: dict[str, int]
    theme_weights: dict[str, float]
    updated_by: str
    updated_at: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "revision_id": self.revision_id,
            "policy_id": self.policy_id,
            "from_version": self.from_version,
            "to_version": self.to_version,
            "hall_caps": dict(self.hall_caps),
            "theme_weights": dict(self.theme_weights),
            "updated_by": self.updated_by,
            "updated_at": self.updated_at,
            "reason": self.reason,
        }
