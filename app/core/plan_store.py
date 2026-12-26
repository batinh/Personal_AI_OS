"""Two-layer training calendar.

``plan_items`` holds the athlete's Garmin plan exactly as Garmin has it.
``training_plans`` holds the effective day that every flow reads.
``plan_changes`` records each adjustment, which keeps the sync from overwriting it
and makes it possible to undo.
"""

import json
import uuid
from contextlib import contextmanager
from datetime import date, timedelta
from typing import Iterator, Optional

from app.core.database import get_db
from app.core.logging_conf import get_module_logger

logger = get_module_logger("database")

_DAY_COLUMNS = (
    "workout_title",
    "description",
    "status",
    "workout_type",
    "target_distance_km",
    "target_duration_min",
    "target_pace_range",
    "target_hr_zone",
    "target_hr_range",
    "rpe_target",
    "nutrition_alert",
    "weekly_plan_id",
)
_CONTENT_COLUMNS = tuple(c for c in _DAY_COLUMNS if c != "status")


def _ensure_schema(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS plan_items (
            user_id TEXT NOT NULL,
            date TEXT NOT NULL,
            garmin_workout_id INTEGER NOT NULL,
            garmin_plan_id INTEGER,
            title TEXT NOT NULL,
            workout_type TEXT NOT NULL,
            structure TEXT,
            duration_min INTEGER,
            synced_at TEXT DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (user_id, date, garmin_workout_id)
        )
        """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS plan_changes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            batch_id TEXT NOT NULL,
            date TEXT NOT NULL,
            before_json TEXT,
            after_json TEXT,
            reason TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            undone_at TEXT
        )
        """)


def _read_day(conn, user_id: str, day: str) -> Optional[dict]:
    row = conn.execute(
        f"SELECT {','.join(_DAY_COLUMNS)} FROM training_plans WHERE user_id=? AND date=?",  # nosec B608
        (user_id, day),
    ).fetchone()
    return dict(row) if row else None


def _write_day(conn, user_id: str, day: str, content: Optional[dict]) -> None:
    if content is None:
        conn.execute(
            "DELETE FROM training_plans WHERE user_id=? AND date=?", (user_id, day)
        )
        return
    marks = ",".join("?" * (len(_DAY_COLUMNS) + 2))
    updates = ",".join(f"{c}=excluded.{c}" for c in _DAY_COLUMNS)
    conn.execute(
        f"""INSERT INTO training_plans (user_id, date, {','.join(_DAY_COLUMNS)})
            VALUES ({marks}) ON CONFLICT(user_id, date) DO UPDATE SET {updates},
            updated_at=CURRENT_TIMESTAMP""",  # nosec B608
        (user_id, day, *(content.get(c) for c in _DAY_COLUMNS)),
    )


def _record(conn, user_id, batch, day, before, after, reason) -> None:
    conn.execute(
        """INSERT INTO plan_changes (user_id, batch_id, date, before_json, after_json, reason)
           VALUES (?,?,?,?,?,?)""",
        (user_id, batch, day, json.dumps(before), json.dumps(after), reason),
    )


@contextmanager
def track_changes(user_id: str, days: list[str], reason: str) -> Iterator[None]:
    """Record what the wrapped code changes on ``days`` as one undoable adjustment."""
    with get_db() as conn:
        _ensure_schema(conn)
        before = {day: _read_day(conn, user_id, day) for day in days}
    yield
    batch = uuid.uuid4().hex
    with get_db() as conn:
        for day in days:
            after = _read_day(conn, user_id, day)
            if after != before[day]:
                _record(conn, user_id, batch, day, before[day], after, reason)


def swap_days(user_id: str, first: str, second: str, reason: str) -> tuple[dict, dict]:
    """Exchange two days and record it. Raises ValueError when that makes no sense."""
    with get_db() as conn:
        _ensure_schema(conn)
        old_first = _read_day(conn, user_id, first)
        old_second = _read_day(conn, user_id, second)
        if old_first is None:
            raise ValueError(f"Ngày {first} chưa có bài nào")
        if old_first["workout_type"] == "Rest":
            raise ValueError(
                f"Ngày {first} đang là ngày nghỉ, có thể bài đã được dời trước đó"
            )
        for day, row in ((first, old_first), (second, old_second)):
            if row and (row["status"] or "").lower() == "completed":
                raise ValueError(f"Bài ngày {day} đã hoàn thành")
        rest = {
            **dict.fromkeys(_DAY_COLUMNS),
            "workout_title": "Nghỉ",
            "description": "",
            "status": "planned",
            "workout_type": "Rest",
            "target_distance_km": 0.0,
        }
        new_first, new_second = old_second or rest, old_first
        batch = uuid.uuid4().hex
        for day, before, after in (
            (first, old_first, new_first),
            (second, old_second, new_second),
        ):
            _write_day(conn, user_id, day, after)
            _record(conn, user_id, batch, day, before, after, reason)
    return new_first, new_second


def undo_last_change(user_id: str) -> list[str]:
    """Undo the latest adjustment. Returns its dates, or [] when there is none.

    Raises ValueError if a day has moved on since, so newer facts are never lost.
    """
    with get_db() as conn:
        _ensure_schema(conn)
        last = conn.execute(
            """SELECT batch_id FROM plan_changes WHERE user_id=? AND undone_at IS NULL
               ORDER BY id DESC LIMIT 1""",
            (user_id,),
        ).fetchone()
        if last is None:
            return []
        rows = conn.execute(
            "SELECT * FROM plan_changes WHERE batch_id=? ORDER BY date",
            (last["batch_id"],),
        ).fetchall()
        for row in rows:
            if _read_day(conn, user_id, row["date"]) != json.loads(row["after_json"]):
                raise ValueError(f"Ngày {row['date']} đã thay đổi sau lần chỉnh đó")
        for row in rows:
            _write_day(conn, user_id, row["date"], json.loads(row["before_json"]))
        conn.execute(
            "UPDATE plan_changes SET undone_at=CURRENT_TIMESTAMP WHERE batch_id=?",
            (last["batch_id"],),
        )
    return [row["date"] for row in rows]


def get_base_items(user_id: str, start: str, end: str) -> list[dict]:
    """Garmin's own workouts between two dates, inclusive."""
    with get_db() as conn:
        _ensure_schema(conn)
        rows = conn.execute(
            """SELECT * FROM plan_items WHERE user_id=? AND date BETWEEN ? AND ?
               ORDER BY date, garmin_workout_id""",
            (user_id, start, end),
        ).fetchall()
    return [dict(r) for r in rows]


def get_effective_days(user_id: str, start: str, end: str) -> list[dict]:
    """Days as the athlete should follow them, flagged when adjusted."""
    with get_db() as conn:
        _ensure_schema(conn)
        rows = conn.execute(
            """SELECT p.*, EXISTS(SELECT 1 FROM plan_changes c WHERE c.user_id=p.user_id
                      AND c.date=p.date AND c.undone_at IS NULL) AS is_adjusted
               FROM training_plans p WHERE p.user_id=? AND p.date BETWEEN ? AND ?
               ORDER BY p.date""",
            (user_id, start, end),
        ).fetchall()
    return [dict(r) for r in rows]


def save_base_plan(
    user_id: str,
    start: str,
    end: str,
    items: list[dict],
    base_days: dict[str, dict],
    restore: bool = False,
) -> list[str]:
    """Store Garmin's plan and refresh effective days that nobody has adjusted.

    base_days: content for every date in the range, including rest days.
    restore=True also drops the adjustments in the range. Completed days never change.
    """
    written = []
    with get_db() as conn:
        _ensure_schema(conn)
        conn.execute(
            "DELETE FROM plan_items WHERE user_id=? AND date BETWEEN ? AND ?",
            (user_id, start, end),
        )
        conn.executemany(
            """INSERT INTO plan_items (user_id, date, garmin_workout_id, garmin_plan_id,
                                       title, workout_type, structure, duration_min)
               VALUES (?,?,?,?,?,?,?,?)""",
            [
                (
                    user_id,
                    i["date"],
                    i["garmin_workout_id"],
                    i["garmin_plan_id"],
                    i["title"],
                    i["workout_type"],
                    i["structure"],
                    i["duration_min"],
                )
                for i in items
            ],
        )
        if restore:
            conn.execute(
                """UPDATE plan_changes SET undone_at=CURRENT_TIMESTAMP
                   WHERE user_id=? AND undone_at IS NULL AND date BETWEEN ? AND ?""",
                (user_id, start, end),
            )
        adjusted = {
            r["date"]
            for r in conn.execute(
                "SELECT date FROM plan_changes WHERE user_id=? AND undone_at IS NULL",
                (user_id,),
            )
        }
        for day, content in base_days.items():
            current = _read_day(conn, user_id, day)
            is_done = current and (current["status"] or "").lower() == "completed"
            if day in adjusted or is_done:
                continue
            new = {**dict.fromkeys(_DAY_COLUMNS), **content, "status": "planned"}
            if current is None or any(current[c] != new[c] for c in _CONTENT_COLUMNS):
                _write_day(conn, user_id, day, new)
                written.append(day)
    return written


def list_days(start: date, end: date) -> list[str]:
    return [
        (start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1)
    ]
