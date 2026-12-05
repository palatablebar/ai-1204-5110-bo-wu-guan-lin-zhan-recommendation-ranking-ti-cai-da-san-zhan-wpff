"""Unit tests for M6 curator_quota_book."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from exhibit_feed_rank.core.gallery_wal_db import (
    GalleryWalStore,
    PolicyConfigSnapshot,
)
from exhibit_feed_rank.curator_quota_book import (
    CuratorQuotaBookService,
    QuotaUpdateRequest,
    QuotaVersionConflictError,
)


def _default_snapshot() -> PolicyConfigSnapshot:
    return PolicyConfigSnapshot(
        policy_id="museum-quota-unit",
        total_slots=10,
        window_size=3,
        max_per_theme_in_window=1,
        hall_caps={"hall_east_01": 180, "hall_west_01": 160},
        theme_weights={
            "calligraphy": 0.33,
            "bronze": 0.33,
            "ceramic": 0.34,
        },
        ctr_model={},
        temporal_curve={},
        updated_by="init_curator",
        reason="unit seed",
    )


class TestCuratorQuotaBook(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="quota_book_test_")
        self.db_path = Path(self._tmp.name) / "quota.db"
        self.store = GalleryWalStore(self.db_path)
        self.service = CuratorQuotaBookService(self.store, _default_snapshot())

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_wal_journal_mode_enabled_and_seeded_v1(self) -> None:
        self.assertEqual(self.store.journal_mode(), "wal")
        policy = self.service.get_active_policy()
        self.assertEqual(policy.version, 1)
        self.assertEqual(policy.hall_caps["hall_east_01"], 180)

    def test_optimistic_lock_rejects_stale_version_update(self) -> None:
        """concurrent writer submitting stale expected_version raises QuotaVersionConflictError."""
        v1 = self.service.get_active_policy()
        self.assertEqual(v1.version, 1)

        # Writer A succeeds: v1 -> v2
        res_a = self.service.update_policy_optimistic(
            QuotaUpdateRequest(
                policy_id=v1.policy_id,
                expected_version=1,
                hall_caps={"hall_east_01": 120},
                updated_by="curator_a",
                reason="afternoon crowd surge",
            )
        )
        self.assertEqual(res_a.previous_version, 1)
        self.assertEqual(res_a.policy.version, 2)
        self.assertEqual(res_a.policy.hall_caps["hall_east_01"], 120)

        # Writer B still holds v1 and tries to overwrite hall_east_01 -> MUST fail without overwriting
        with self.assertRaises(QuotaVersionConflictError) as ctx:
            self.service.update_policy_optimistic(
                QuotaUpdateRequest(
                    policy_id=v1.policy_id,
                    expected_version=1,
                    hall_caps={"hall_east_01": 250},
                    updated_by="curator_b",
                    reason="stale overwrite attempt",
                )
            )
        self.assertEqual(ctx.exception.expected_version, 1)
        self.assertEqual(ctx.exception.actual_version, 2)

        # Verify Writer A's value was preserved intact
        current = self.service.get_active_policy()
        self.assertEqual(current.version, 2)
        self.assertEqual(current.hall_caps["hall_east_01"], 120)

    def test_hamilton_largest_remainder_exact_slot_conservation(self) -> None:
        """largest-remainder allocation strictly preserves sum(slots) == total_slots."""
        # Classic rounding trap: 3 equal themes across 10 slots -> naive round gives 3+3+3=9 (loses 1 slot)
        alloc = self.service.allocate_slots_direct(
            theme_weights={"calligraphy": 1.0, "bronze": 1.0, "ceramic": 1.0},
            total_slots=10,
            policy_version=1,
        )
        self.assertEqual(sum(alloc.allocations.values()), 10)
        self.assertEqual(alloc.conservation_delta, 0)
        self.assertEqual(sorted(alloc.allocations.values()), [3, 3, 4])

    def test_hamilton_asymmetric_remainders_and_deterministic_tie_break(self) -> None:
        """highest fractional remainders receive leftover slots deterministically."""
        # total_slots=7, weights=[0.24, 0.24, 0.24, 0.28] -> exact=[1.68, 1.68, 1.68, 1.96], floors=[1,1,1,1]=4, +3 leftover
        weights = {
            "digital_art": 0.24,
            "ceramic": 0.24,
            "bronze": 0.24,
            "calligraphy": 0.28,
        }
        alloc1 = self.service.allocate_slots_direct(weights, total_slots=7)
        alloc2 = self.service.allocate_slots_direct(dict(reversed(list(weights.items()))), total_slots=7)
        self.assertEqual(alloc1.allocations, alloc2.allocations)
        self.assertEqual(sum(alloc1.allocations.values()), 7)
        self.assertEqual(alloc1.allocations["calligraphy"], 2)
        self.assertEqual(alloc1.conservation_delta, 0)

    def test_hamilton_zero_slots_and_zero_weights_safe(self) -> None:
        alloc_zero = self.service.allocate_slots_direct({"calligraphy": 0.6, "bronze": 0.4}, total_slots=0)
        self.assertEqual(sum(alloc_zero.allocations.values()), 0)
        self.assertEqual(alloc_zero.conservation_delta, 0)

        alloc_all_zero_w = self.service.allocate_slots_direct({"calligraphy": 0.0, "bronze": 0.0}, total_slots=4)
        self.assertEqual(alloc_all_zero_w.allocations, {"bronze": 2, "calligraphy": 2})

    def test_revision_audit_trail_persists_across_updates(self) -> None:
        self.service.update_policy_optimistic(
            QuotaUpdateRequest(
                policy_id="museum-quota-unit",
                expected_version=1,
                total_slots=8,
                updated_by="chief_a",
                reason="evening reduction",
            )
        )
        self.service.update_policy_optimistic(
            QuotaUpdateRequest(
                policy_id="museum-quota-unit",
                expected_version=2,
                hall_caps={"hall_west_01": 90},
                updated_by="chief_b",
                reason="school group arrival",
            )
        )
        revs = self.service.list_revisions()
        self.assertEqual(len(revs), 3)  # seed + 2 updates
        self.assertEqual(revs[0].to_version, 3)
        self.assertEqual(revs[0].from_version, 2)
        self.assertEqual(revs[0].updated_by, "chief_b")

    def test_negative_weights_or_slots_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.service.allocate_slots_direct({"calligraphy": -0.2, "bronze": 1.0}, total_slots=5)
        with self.assertRaises(ValueError):
            self.service.allocate_slots_direct({"calligraphy": 1.0}, total_slots=-1)


if __name__ == "__main__":
    unittest.main()
