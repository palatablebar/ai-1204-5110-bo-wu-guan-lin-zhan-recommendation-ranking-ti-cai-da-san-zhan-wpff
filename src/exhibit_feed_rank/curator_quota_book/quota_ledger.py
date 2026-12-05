"""Optimistic-lock SQLite WAL curator quota ledger and Hamilton slot conservation allocator."""

from __future__ import annotations

import json
import math
from typing import Mapping

from exhibit_feed_rank.core.gallery_wal_db import (
    GalleryWalStore,
    PolicyConfigSnapshot,
    utc_now_iso,
)

from .contracts import (
    GalleryQuotaPolicy,
    QuotaRevisionEntry,
    QuotaUpdateRequest,
    QuotaUpdateResult,
    QuotaVersionConflictError,
    ThemeSlotAllocation,
)


def allocate_theme_slots_hamilton(
    theme_weights: Mapping[str, float],
    total_slots: int,
    policy_version: int = 1,
) -> ThemeSlotAllocation:
    """Allocate integer theme slots via Largest Remainder Method (Hamilton) preserving exact sum."""
    if total_slots < 0:
        raise ValueError("total_slots must be non-negative")
    cleaned: dict[str, float] = {}
    for theme, weight in theme_weights.items():
        key = str(theme).strip().lower()
        val = float(weight)
        if not key:
            continue
        if not math.isfinite(val) or val < 0.0:
            raise ValueError(f"theme weight for '{key}' must be finite and >= 0")
        cleaned[key] = val

    if not cleaned:
        return ThemeSlotAllocation(
            policy_version=policy_version,
            total_slots=total_slots,
            allocations={},
            exact_shares={},
            remainders={},
            conservation_delta=total_slots,
        )

    weight_sum = sum(cleaned.values())
    if weight_sum <= 0.0:
        equal_w = 1.0 / len(cleaned)
        cleaned = {k: equal_w for k in cleaned}
        weight_sum = 1.0

    if total_slots == 0:
        return ThemeSlotAllocation(
            policy_version=policy_version,
            total_slots=0,
            allocations={k: 0 for k in sorted(cleaned)},
            exact_shares={k: 0.0 for k in sorted(cleaned)},
            remainders={k: 0.0 for k in sorted(cleaned)},
            conservation_delta=0,
        )

    exact_shares: dict[str, float] = {}
    base_floors: dict[str, int] = {}
    remainders: dict[str, float] = {}

    for theme in sorted(cleaned):
        quota = total_slots * (cleaned[theme] / weight_sum)
        floor_val = int(math.floor(quota + 1e-12))
        exact_shares[theme] = quota
        base_floors[theme] = floor_val
        remainders[theme] = max(0.0, quota - floor_val)

    leftover = total_slots - sum(base_floors.values())
    # Deterministic tie-breaking: largest remainder, then higher weight, then lexicographical theme name
    priority_order = sorted(
        cleaned.keys(),
        key=lambda t: (-round(remainders[t], 12), -cleaned[t], t),
    )

    allocations = dict(base_floors)
    idx = 0
    while leftover > 0:
        target = priority_order[idx % len(priority_order)]
        allocations[target] += 1
        leftover -= 1
        idx += 1

    # Guard against tiny floating overshoots if floor_val was bumped on exact integers
    while sum(allocations.values()) > total_slots:
        removable = sorted(
            [t for t, c in allocations.items() if c > 0],
            key=lambda t: (round(remainders[t], 12), cleaned[t], t),
        )
        allocations[removable[0]] -= 1

    delta = total_slots - sum(allocations.values())
    return ThemeSlotAllocation(
        policy_version=policy_version,
        total_slots=total_slots,
        allocations=allocations,
        exact_shares=exact_shares,
        remainders=remainders,
        conservation_delta=delta,
    )


class CuratorQuotaLedger:
    """SQLite WAL repository managing versioned museum crowd caps and theme quota weights."""

    def __init__(self, store: GalleryWalStore) -> None:
        self.store = store

    def _row_to_policy(self, row) -> GalleryQuotaPolicy:
        return GalleryQuotaPolicy(
            policy_id=str(row["policy_id"]),
            version=int(row["version"]),
            total_slots=int(row["total_slots"]),
            window_size=int(row["window_size"]),
            max_per_theme_in_window=int(row["max_per_theme_in_window"]),
            hall_caps={str(k): int(v) for k, v in json.loads(row["hall_caps_json"]).items()},
            theme_weights={str(k): float(v) for k, v in json.loads(row["theme_weights_json"]).items()},
            updated_by=str(row["updated_by"]),
            updated_at=str(row["updated_at"]),
            reason=str(row["reason"]),
        )

    def ensure_seeded(self, snapshot: PolicyConfigSnapshot) -> GalleryQuotaPolicy:
        now = utc_now_iso()
        with self.store.transaction(immediate=True) as conn:
            existing = conn.execute(
                "SELECT * FROM quota_policies WHERE policy_id = ?",
                (snapshot.policy_id,),
            ).fetchone()
            if existing is not None:
                return self._row_to_policy(existing)

            conn.execute(
                """
                INSERT INTO quota_policies (
                    policy_id, version, total_slots, window_size, max_per_theme_in_window,
                    hall_caps_json, theme_weights_json, updated_by, updated_at, reason
                ) VALUES (?, 1, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    snapshot.policy_id,
                    snapshot.total_slots,
                    snapshot.window_size,
                    snapshot.max_per_theme_in_window,
                    json.dumps(snapshot.hall_caps, ensure_ascii=False, sort_keys=True),
                    json.dumps(snapshot.theme_weights, ensure_ascii=False, sort_keys=True),
                    snapshot.updated_by,
                    now,
                    snapshot.reason,
                ),
            )
            conn.execute(
                """
                INSERT INTO quota_revisions (
                    policy_id, from_version, to_version, hall_caps_json, theme_weights_json,
                    updated_by, updated_at, reason
                ) VALUES (?, 0, 1, ?, ?, ?, ?, ?)
                """,
                (
                    snapshot.policy_id,
                    json.dumps(snapshot.hall_caps, ensure_ascii=False, sort_keys=True),
                    json.dumps(snapshot.theme_weights, ensure_ascii=False, sort_keys=True),
                    snapshot.updated_by,
                    now,
                    snapshot.reason,
                ),
            )
            created = conn.execute(
                "SELECT * FROM quota_policies WHERE policy_id = ?",
                (snapshot.policy_id,),
            ).fetchone()
            return self._row_to_policy(created)

    def get_policy(self, policy_id: str) -> GalleryQuotaPolicy:
        conn = self.store.connect()
        try:
            row = conn.execute(
                "SELECT * FROM quota_policies WHERE policy_id = ?",
                (policy_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"quota policy '{policy_id}' not found")
            return self._row_to_policy(row)
        finally:
            conn.close()

    def update_optimistic(self, request: QuotaUpdateRequest) -> QuotaUpdateResult:
        """Apply CAS versioned update in SQLite WAL; reject stale versions with QuotaVersionConflictError."""
        now = utc_now_iso()
        with self.store.transaction(immediate=True) as conn:
            current_row = conn.execute(
                "SELECT * FROM quota_policies WHERE policy_id = ?",
                (request.policy_id,),
            ).fetchone()
            if current_row is None:
                raise KeyError(f"quota policy '{request.policy_id}' not found")

            current = self._row_to_policy(current_row)
            if current.version != request.expected_version:
                raise QuotaVersionConflictError(
                    policy_id=request.policy_id,
                    expected_version=request.expected_version,
                    actual_version=current.version,
                )

            next_total_slots = current.total_slots if request.total_slots is None else int(request.total_slots)
            next_window = current.window_size if request.window_size is None else int(request.window_size)
            next_max_in_win = (
                current.max_per_theme_in_window
                if request.max_per_theme_in_window is None
                else int(request.max_per_theme_in_window)
            )
            if next_total_slots <= 0 or next_window <= 0 or next_max_in_win <= 0:
                raise ValueError("total_slots, window_size, and max_per_theme_in_window must be > 0")

            merged_caps = dict(current.hall_caps)
            if request.hall_caps:
                for hall_id, cap in request.hall_caps.items():
                    if int(cap) < 0:
                        raise ValueError(f"hall cap for '{hall_id}' must be >= 0")
                    merged_caps[str(hall_id)] = int(cap)

            merged_weights = dict(current.theme_weights)
            if request.theme_weights:
                merged_weights = {str(k).strip().lower(): float(v) for k, v in request.theme_weights.items()}

            next_version = current.version + 1
            allocation = allocate_theme_slots_hamilton(
                merged_weights,
                next_total_slots,
                policy_version=next_version,
            )

            cursor = conn.execute(
                """
                UPDATE quota_policies
                SET version = ?,
                    total_slots = ?,
                    window_size = ?,
                    max_per_theme_in_window = ?,
                    hall_caps_json = ?,
                    theme_weights_json = ?,
                    updated_by = ?,
                    updated_at = ?,
                    reason = ?
                WHERE policy_id = ? AND version = ?
                """,
                (
                    next_version,
                    next_total_slots,
                    next_window,
                    next_max_in_win,
                    json.dumps(merged_caps, ensure_ascii=False, sort_keys=True),
                    json.dumps(merged_weights, ensure_ascii=False, sort_keys=True),
                    request.updated_by,
                    now,
                    request.reason,
                    request.policy_id,
                    request.expected_version,
                ),
            )
            if cursor.rowcount != 1:
                latest_row = conn.execute(
                    "SELECT version FROM quota_policies WHERE policy_id = ?",
                    (request.policy_id,),
                ).fetchone()
                actual_v = int(latest_row["version"]) if latest_row else -1
                raise QuotaVersionConflictError(
                    policy_id=request.policy_id,
                    expected_version=request.expected_version,
                    actual_version=actual_v,
                )

            conn.execute(
                """
                INSERT INTO quota_revisions (
                    policy_id, from_version, to_version, hall_caps_json, theme_weights_json,
                    updated_by, updated_at, reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    request.policy_id,
                    current.version,
                    next_version,
                    json.dumps(merged_caps, ensure_ascii=False, sort_keys=True),
                    json.dumps(merged_weights, ensure_ascii=False, sort_keys=True),
                    request.updated_by,
                    now,
                    request.reason,
                ),
            )
            updated_row = conn.execute(
                "SELECT * FROM quota_policies WHERE policy_id = ?",
                (request.policy_id,),
            ).fetchone()
            updated_policy = self._row_to_policy(updated_row)

        return QuotaUpdateResult(
            policy=updated_policy,
            allocation=allocation,
            previous_version=current.version,
        )

    def list_revisions(self, policy_id: str, limit: int = 20) -> list[QuotaRevisionEntry]:
        conn = self.store.connect()
        try:
            rows = conn.execute(
                """
                SELECT * FROM quota_revisions
                WHERE policy_id = ?
                ORDER BY revision_id DESC
                LIMIT ?
                """,
                (policy_id, int(limit)),
            ).fetchall()
            return [
                QuotaRevisionEntry(
                    revision_id=int(r["revision_id"]),
                    policy_id=str(r["policy_id"]),
                    from_version=int(r["from_version"]),
                    to_version=int(r["to_version"]),
                    hall_caps={str(k): int(v) for k, v in json.loads(r["hall_caps_json"]).items()},
                    theme_weights={str(k): float(v) for k, v in json.loads(r["theme_weights_json"]).items()},
                    updated_by=str(r["updated_by"]),
                    updated_at=str(r["updated_at"]),
                    reason=str(r["reason"]),
                )
                for r in rows
            ]
        finally:
            conn.close()
