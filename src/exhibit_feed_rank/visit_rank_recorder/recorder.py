"""Reconciliation checker, WAL ledger persister, and atomic JSON exporter for M7."""

from __future__ import annotations

import json
import math
import uuid
from pathlib import Path
from typing import Any

from exhibit_feed_rank.closing_decay_boost.contracts import ClosingScheduleResult
from exhibit_feed_rank.core.gallery_wal_db import (
    GalleryWalStore,
    utc_now_iso,
    write_json_atomic,
)
from exhibit_feed_rank.curator_quota_book.contracts import (
    GalleryQuotaPolicy,
    ThemeSlotAllocation,
)

from .contracts import (
    InvariantCheckItem,
    ReconciliationReport,
    RecordedScheduleLedger,
)


class VisitRankReconciler:
    """Validates exhibition ranking invariants and persists reconciled ledgers to SQLite WAL."""

    def __init__(self, store: GalleryWalStore) -> None:
        self.store = store

    def reconcile(
        self,
        batch_id: str,
        visitor_id: str,
        schedule: ClosingScheduleResult,
        policy: GalleryQuotaPolicy,
        slot_allocation: ThemeSlotAllocation,
    ) -> ReconciliationReport:
        items = schedule.ranked_items
        actual_counts: dict[str, int] = {}
        for item in items:
            actual_counts[item.theme] = actual_counts.get(item.theme, 0) + 1

        checks: list[InvariantCheckItem] = []

        # 1. Policy version lineage check across M6 -> M3 -> M4 -> M5 -> M7
        version_mismatches = [
            it.exhibit_id for it in items if it.policy_version != policy.version
        ]
        lineage_ok = (
            schedule.policy_version == policy.version
            and slot_allocation.policy_version == policy.version
            and not version_mismatches
        )
        checks.append(
            InvariantCheckItem(
                name="policy_version_lineage",
                passed=lineage_ok,
                detail=(
                    f"all items match policy v{policy.version}"
                    if lineage_ok
                    else f"version mismatch on {version_mismatches or schedule.policy_version}"
                ),
            )
        )

        # 2. Unique exhibit IDs
        ids = [it.exhibit_id for it in items]
        unique_ok = len(ids) == len(set(ids))
        checks.append(
            InvariantCheckItem(
                name="unique_exhibits",
                passed=unique_ok,
                detail=f"{len(ids)} ranked exhibits are unique" if unique_ok else "duplicate exhibit_id detected",
            )
        )

        # 3. Hamilton quota conservation invariant
        quota_sum = sum(slot_allocation.allocations.values())
        quota_ok = (quota_sum == policy.total_slots) and (slot_allocation.conservation_delta == 0)
        checks.append(
            InvariantCheckItem(
                name="quota_conservation_sum",
                passed=quota_ok,
                detail=f"sum(allocations)={quota_sum} == total_slots={policy.total_slots}",
            )
        )

        # 4. Slot capacity bound
        cap_ok = len(items) <= policy.total_slots
        checks.append(
            InvariantCheckItem(
                name="slot_capacity_bound",
                passed=cap_ok,
                detail=f"emitted {len(items)} <= total_slots {policy.total_slots}",
            )
        )

        # 5. Finite numeric scores & contiguous 1..N rank positions
        ranks_ok = [it.rank_position for it in items] == list(range(1, len(items) + 1))
        scores_ok = all(math.isfinite(it.final_schedule_score) for it in items)
        checks.append(
            InvariantCheckItem(
                name="finite_scores_and_positions",
                passed=ranks_ok and scores_ok,
                detail=(
                    f"{len(items)} finite scores with contiguous positions 1..{len(items)}"
                    if ranks_ok and scores_ok
                    else "non-finite score or broken rank positions"
                ),
            )
        )

        # 6. Sliding-window theme diversity status
        themes = [it.theme for it in items]
        distinct_themes = len(set(themes))
        window_ok = schedule.window_preserved or distinct_themes <= 1
        checks.append(
            InvariantCheckItem(
                name="sliding_window_theme_diversity",
                passed=window_ok,
                detail=(
                    f"window_size={policy.window_size}, max_per_theme={policy.max_per_theme_in_window}, "
                    f"preserved={schedule.window_preserved}"
                ),
            )
        )

        all_passed = all(c.passed for c in checks)
        return ReconciliationReport(
            batch_id=batch_id,
            visitor_id=visitor_id,
            policy_version=policy.version,
            expected_total_slots=policy.total_slots,
            actual_slot_count=len(items),
            target_theme_quota=dict(slot_allocation.allocations),
            actual_theme_counts=actual_counts,
            checks=tuple(checks),
            all_passed=all_passed,
        )

    def record(
        self,
        visitor_id: str,
        schedule: ClosingScheduleResult,
        policy: GalleryQuotaPolicy,
        slot_allocation: ThemeSlotAllocation,
        export_path: str | Path | None = None,
        batch_id: str | None = None,
    ) -> RecordedScheduleLedger:
        resolved_batch_id = batch_id or f"rank_{uuid.uuid4().hex[:12]}"
        created_at = utc_now_iso()
        report = self.reconcile(
            batch_id=resolved_batch_id,
            visitor_id=visitor_id,
            schedule=schedule,
            policy=policy,
            slot_allocation=slot_allocation,
        )
        serialized_items = tuple(item.to_dict() for item in schedule.ranked_items)

        exported_str: str | None = None
        if export_path is not None:
            payload = {
                "batch_id": resolved_batch_id,
                "visitor_id": visitor_id,
                "policy_version": policy.version,
                "created_at": created_at,
                "reconciliation": report.to_dict(),
                "ranked_items": list(serialized_items),
            }
            written = write_json_atomic(export_path, payload)
            exported_str = str(written)

        with self.store.transaction(immediate=True) as conn:
            conn.execute(
                """
                INSERT INTO rank_ledgers (
                    batch_id, visitor_id, policy_version, slot_count, reconciled_ok,
                    quota_report_json, items_json, exported_path, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    resolved_batch_id,
                    visitor_id,
                    policy.version,
                    len(serialized_items),
                    1 if report.all_passed else 0,
                    json.dumps(report.to_dict(), ensure_ascii=False),
                    json.dumps(list(serialized_items), ensure_ascii=False),
                    exported_str,
                    created_at,
                ),
            )

        return RecordedScheduleLedger(
            batch_id=resolved_batch_id,
            visitor_id=visitor_id,
            policy_version=policy.version,
            created_at=created_at,
            reconciliation=report,
            exported_path=exported_str,
            ranked_items=serialized_items,
        )

    def _row_to_ledger(self, row: Any) -> RecordedScheduleLedger:
        report_dict = json.loads(row["quota_report_json"])
        items_list = json.loads(row["items_json"])
        checks = tuple(
            InvariantCheckItem(
                name=str(c["name"]),
                passed=bool(c["passed"]),
                detail=str(c["detail"]),
            )
            for c in report_dict.get("checks", [])
        )
        reconciliation = ReconciliationReport(
            batch_id=str(report_dict["batch_id"]),
            visitor_id=str(report_dict["visitor_id"]),
            policy_version=int(report_dict["policy_version"]),
            expected_total_slots=int(report_dict["expected_total_slots"]),
            actual_slot_count=int(report_dict["actual_slot_count"]),
            target_theme_quota={str(k): int(v) for k, v in report_dict["target_theme_quota"].items()},
            actual_theme_counts={str(k): int(v) for k, v in report_dict["actual_theme_counts"].items()},
            checks=checks,
            all_passed=bool(report_dict["all_passed"]),
        )
        return RecordedScheduleLedger(
            batch_id=str(row["batch_id"]),
            visitor_id=str(row["visitor_id"]),
            policy_version=int(row["policy_version"]),
            created_at=str(row["created_at"]),
            reconciliation=reconciliation,
            exported_path=row["exported_path"],
            ranked_items=tuple(items_list),
        )

    def get_ledger(self, batch_id: str) -> RecordedScheduleLedger | None:
        conn = self.store.connect()
        try:
            row = conn.execute(
                "SELECT * FROM rank_ledgers WHERE batch_id = ?",
                (batch_id,),
            ).fetchone()
            return None if row is None else self._row_to_ledger(row)
        finally:
            conn.close()

    def list_recent(self, limit: int = 20) -> list[RecordedScheduleLedger]:
        conn = self.store.connect()
        try:
            rows = conn.execute(
                "SELECT * FROM rank_ledgers ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
            return [self._row_to_ledger(r) for r in rows]
        finally:
            conn.close()
