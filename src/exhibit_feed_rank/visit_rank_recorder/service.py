"""Service facade for M7 visit_rank_recorder."""

from __future__ import annotations

from pathlib import Path

from exhibit_feed_rank.closing_decay_boost.contracts import ClosingScheduleResult
from exhibit_feed_rank.core.gallery_wal_db import GalleryWalStore
from exhibit_feed_rank.curator_quota_book.contracts import (
    GalleryQuotaPolicy,
    ThemeSlotAllocation,
)
from exhibit_feed_rank.revisit_fatigue_guard.contracts import RevisitFatigueGuardResult

from .contracts import ReconciliationReport, RecordedScheduleLedger
from .recorder import VisitRankReconciler


class VisitRankRecorderService:
    """Public service facade for persisting reconciled exhibition schedules and atomic exports."""

    def __init__(self, store: GalleryWalStore) -> None:
        self._reconciler = VisitRankReconciler(store=store)

    def record_and_reconcile(
        self,
        visitor_id: str,
        schedule_result: ClosingScheduleResult,
        policy: GalleryQuotaPolicy,
        slot_allocation: ThemeSlotAllocation,
        export_path: str | Path | None = None,
        batch_id: str | None = None,
        guard_result: RevisitFatigueGuardResult | None = None,
    ) -> RecordedScheduleLedger:
        return self._reconciler.record(
            visitor_id=visitor_id,
            schedule=schedule_result,
            policy=policy,
            slot_allocation=slot_allocation,
            export_path=export_path,
            batch_id=batch_id,
            guard_result=guard_result,
        )

    def preview_reconciliation(
        self,
        batch_id: str,
        visitor_id: str,
        schedule_result: ClosingScheduleResult,
        policy: GalleryQuotaPolicy,
        slot_allocation: ThemeSlotAllocation,
        guard_result: RevisitFatigueGuardResult | None = None,
    ) -> ReconciliationReport:
        return self._reconciler.reconcile(
            batch_id=batch_id,
            visitor_id=visitor_id,
            schedule=schedule_result,
            policy=policy,
            slot_allocation=slot_allocation,
            guard_result=guard_result,
        )

    def fetch_ledger(self, batch_id: str) -> RecordedScheduleLedger | None:
        return self._reconciler.get_ledger(batch_id)

    def list_recent_ledgers(self, limit: int = 20) -> list[RecordedScheduleLedger]:
        return self._reconciler.list_recent(limit=limit)
