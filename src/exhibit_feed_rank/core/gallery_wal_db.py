"""SQLite WAL storage engine and atomic JSON serialization for museum ranking ledgers."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


@dataclass(frozen=True)
class PolicyConfigSnapshot:
    policy_id: str
    total_slots: int
    window_size: int
    max_per_theme_in_window: int
    hall_caps: dict[str, int]
    theme_weights: dict[str, float]
    ctr_model: dict[str, float]
    temporal_curve: dict[str, float | int]
    fatigue_guard: dict[str, float | int] = field(default_factory=dict)
    updated_by: str = "system_init"
    reason: str = "bootstrap policy"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def load_policy_config(config_path: str | Path) -> PolicyConfigSnapshot:
    path = Path(config_path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    return PolicyConfigSnapshot(
        policy_id=str(raw["policy_id"]),
        total_slots=int(raw["total_slots"]),
        window_size=int(raw["window_size"]),
        max_per_theme_in_window=int(raw["max_per_theme_in_window"]),
        hall_caps={str(k): int(v) for k, v in raw["hall_caps"].items()},
        theme_weights={str(k): float(v) for k, v in raw["theme_weights"].items()},
        ctr_model={str(k): float(v) for k, v in raw.get("ctr_model", {}).items()},
        temporal_curve={
            str(k): (int(v) if isinstance(v, int) and not isinstance(v, bool) else float(v))
            for k, v in raw.get("temporal_curve", {}).items()
        },
        fatigue_guard={
            str(k): (int(v) if isinstance(v, int) and not isinstance(v, bool) else float(v))
            for k, v in raw.get("fatigue_guard", {}).items()
        },
        updated_by=str(raw.get("updated_by", "system_init")),
        reason=str(raw.get("reason", "bootstrap policy")),
    )


def write_json_atomic(target_path: str | Path, payload: dict[str, Any]) -> Path:
    destination = Path(target_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{destination.name}.",
        suffix=".tmp",
        dir=str(destination.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, destination)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
    return destination


class GalleryWalStore:
    """Thread-safe SQLite WAL database wrapper for museum quota books and ranking ledgers."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=10.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    @contextmanager
    def transaction(self, immediate: bool = True) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        begin_sql = "BEGIN IMMEDIATE" if immediate else "BEGIN"
        try:
            conn.execute(begin_sql)
            yield conn
            conn.execute("COMMIT")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self.transaction(immediate=True) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS quota_policies (
                    policy_id TEXT PRIMARY KEY,
                    version INTEGER NOT NULL,
                    total_slots INTEGER NOT NULL,
                    window_size INTEGER NOT NULL,
                    max_per_theme_in_window INTEGER NOT NULL,
                    hall_caps_json TEXT NOT NULL,
                    theme_weights_json TEXT NOT NULL,
                    updated_by TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    reason TEXT NOT NULL
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS quota_revisions (
                    revision_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    policy_id TEXT NOT NULL,
                    from_version INTEGER NOT NULL,
                    to_version INTEGER NOT NULL,
                    hall_caps_json TEXT NOT NULL,
                    theme_weights_json TEXT NOT NULL,
                    updated_by TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    reason TEXT NOT NULL
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS rank_ledgers (
                    batch_id TEXT PRIMARY KEY,
                    visitor_id TEXT NOT NULL,
                    policy_version INTEGER NOT NULL,
                    slot_count INTEGER NOT NULL,
                    reconciled_ok INTEGER NOT NULL,
                    quota_report_json TEXT NOT NULL,
                    items_json TEXT NOT NULL,
                    exported_path TEXT,
                    created_at TEXT NOT NULL
                );
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_rank_ledgers_created
                ON rank_ledgers (created_at DESC);
                """
            )

    def journal_mode(self) -> str:
        conn = self.connect()
        try:
            row = conn.execute("PRAGMA journal_mode;").fetchone()
            return str(row[0]).lower() if row else "unknown"
        finally:
            conn.close()
