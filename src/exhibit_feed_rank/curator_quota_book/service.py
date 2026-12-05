"""Service facade for M6 curator_quota_book."""

from __future__ import annotations

from typing import Mapping

from exhibit_feed_rank.core.gallery_wal_db import (
    GalleryWalStore,
    PolicyConfigSnapshot,
)

from .contracts import (
    GalleryQuotaPolicy,
    QuotaRevisionEntry,
    QuotaUpdateRequest,
    QuotaUpdateResult,
    ThemeSlotAllocation,
)
from .quota_ledger import CuratorQuotaLedger, allocate_theme_slots_hamilton


class CuratorQuotaBookService:
    """Public service facade for versioned gallery quota management and Hamilton slot allocation."""

    def __init__(
        self,
        store: GalleryWalStore,
        default_snapshot: PolicyConfigSnapshot,
    ) -> None:
        self._store = store
        self._ledger = CuratorQuotaLedger(store)
        self._policy_id = default_snapshot.policy_id
        self._ledger.ensure_seeded(default_snapshot)

    @property
    def policy_id(self) -> str:
        return self._policy_id

    def get_active_policy(self, policy_id: str | None = None) -> GalleryQuotaPolicy:
        return self._ledger.get_policy(policy_id or self._policy_id)

    def compute_slot_allocation(
        self,
        policy: GalleryQuotaPolicy | None = None,
    ) -> ThemeSlotAllocation:
        active = policy or self.get_active_policy()
        return allocate_theme_slots_hamilton(
            theme_weights=active.theme_weights,
            total_slots=active.total_slots,
            policy_version=active.version,
        )

    def allocate_slots_direct(
        self,
        theme_weights: Mapping[str, float],
        total_slots: int,
        policy_version: int = 1,
    ) -> ThemeSlotAllocation:
        return allocate_theme_slots_hamilton(
            theme_weights=theme_weights,
            total_slots=total_slots,
            policy_version=policy_version,
        )

    def update_policy_optimistic(self, request: QuotaUpdateRequest) -> QuotaUpdateResult:
        return self._ledger.update_optimistic(request)

    def list_revisions(self, policy_id: str | None = None, limit: int = 20) -> list[QuotaRevisionEntry]:
        return self._ledger.list_revisions(policy_id or self._policy_id, limit=limit)
