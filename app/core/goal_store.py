"""Stored evidence and daily results of the goal assessment."""

from datetime import date, timedelta
from typing import Optional

from app.core.database import get_db

_DISTANCE_COLUMNS = {"half": "half_sec", "full": "full_sec"}


def _ensure_schema(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS race_results (
            user_id TEXT NOT NULL,
            date TEXT NOT NULL,
            name TEXT NOT NULL,
            distance_km REAL NOT NULL,
            seconds REAL NOT NULL,
            PRIMARY KEY (user_id, date)
        )
        """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS garmin_predictions (
            user_id TEXT NOT NULL,
            date TEXT NOT NULL,
            half_sec REAL,
            full_sec REAL,
            PRIMARY KEY (user_id, date)
        )
        """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS goal_confidence (
            user_id TEXT NOT NULL,
            date TEXT NOT NULL,
            race_date TEXT NOT NULL,
            target_min INTEGER,
            gcs INTEGER,
            predicted_sec REAL NOT NULL,
            PRIMARY KEY (user_id, date)
        )
        """)


def save_race_results(user_id: str, races: list[dict]) -> None:
    with get_db() as conn:
        _ensure_schema(conn)
        conn.executemany(
            """INSERT INTO race_results (user_id, date, name, distance_km, seconds)
               VALUES (?,?,?,?,?) ON CONFLICT(user_id, date) DO UPDATE SET
               name=excluded.name, distance_km=excluded.distance_km,
               seconds=excluded.seconds""",
            [
                (user_id, r["date"], r["name"], r["distance_km"], r["seconds"])
                for r in races
            ],
        )


def get_race_results(user_id: str) -> list[dict]:
    """Oldest first."""
    with get_db() as conn:
        _ensure_schema(conn)
        rows = conn.execute(
            """SELECT date, name, distance_km, seconds FROM race_results
               WHERE user_id=? ORDER BY date""",
            (user_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def save_garmin_predictions(user_id: str, items: list[dict]) -> None:
    with get_db() as conn:
        _ensure_schema(conn)
        conn.executemany(
            """INSERT OR REPLACE INTO garmin_predictions
               (user_id, date, half_sec, full_sec) VALUES (?,?,?,?)""",
            [(user_id, i["date"], i["half"], i["full"]) for i in items],
        )


def get_garmin_prediction(
    user_id: str, on: date, distance: str, max_age_days: int
) -> Optional[float]:
    """Latest prediction in seconds made on ``on`` or shortly before."""
    column = _DISTANCE_COLUMNS[distance]
    with get_db() as conn:
        _ensure_schema(conn)
        row = conn.execute(
            f"""SELECT {column} FROM garmin_predictions WHERE user_id=?
                AND date BETWEEN ? AND ? AND {column} IS NOT NULL
                ORDER BY date DESC LIMIT 1""",
            (user_id, (on - timedelta(days=max_age_days)).isoformat(), on.isoformat()),
        ).fetchone()
    return row[0] if row else None


def save_goal_confidence(
    user_id: str,
    day: str,
    race_date: str,
    target_min: Optional[int],
    gcs: Optional[int],
    predicted_sec: float,
) -> None:
    with get_db() as conn:
        _ensure_schema(conn)
        conn.execute(
            """INSERT OR REPLACE INTO goal_confidence
               (user_id, date, race_date, target_min, gcs, predicted_sec)
               VALUES (?,?,?,?,?,?)""",
            (user_id, day, race_date, target_min, gcs, predicted_sec),
        )


def get_goal_history(user_id: str, days: int) -> dict[str, int]:
    """GCS by date, for the chart."""
    since = (date.today() - timedelta(days=days)).isoformat()
    with get_db() as conn:
        _ensure_schema(conn)
        rows = conn.execute(
            """SELECT date, gcs FROM goal_confidence
               WHERE user_id=? AND date>=? AND gcs IS NOT NULL""",
            (user_id, since),
        ).fetchall()
    return {row["date"]: row["gcs"] for row in rows}


def get_long_runs(user_id: str, since: str, min_km: float) -> list[dict]:
    with get_db() as conn:
        rows = conn.execute(
            """SELECT substr(start_date,1,10) AS date, distance_km FROM run_activities
               WHERE user_id=? AND start_date>=? AND distance_km>=?
               ORDER BY start_date""",
            (user_id, since, min_km),
        ).fetchall()
    return [dict(row) for row in rows]


def get_average_weekly_km(user_id: str, end: date, weeks: int) -> float:
    """Average weekly distance over the weeks before ``end`` (exclusive)."""
    start = end - timedelta(weeks=weeks)
    with get_db() as conn:
        row = conn.execute(
            """SELECT SUM(distance_km) FROM run_activities
               WHERE user_id=? AND start_date>=? AND start_date<?""",
            (user_id, start.isoformat(), end.isoformat()),
        ).fetchone()
    return (row[0] or 0.0) / weeks
