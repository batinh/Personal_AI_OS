import json
import sqlite3
import os
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import List, Dict, Optional
from datetime import datetime, timedelta
import pytz

from app.core.logging_conf import get_module_logger

logger = get_module_logger("database")

# --- Absolute path anchored to this file's location ---
# database.py is at: <project_root>/app/core/database.py
# So parent.parent.parent = <project_root>
_BASE_DIR = Path(__file__).resolve().parent.parent.parent
DB_PATH = str(_BASE_DIR / "data" / "os_core.db")


_WEEKLY_PLANS_DDL = """
    CREATE TABLE IF NOT EXISTS weekly_plans (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id TEXT NOT NULL,
        week_start_date TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending',
        ai_output TEXT,
        rejected_reason TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(user_id, week_start_date)
    )
"""


def get_db_connection():
    """
    Helper function to get a database connection.
    Uses WAL journal mode for safe concurrent access (multiple threads/BackgroundTasks).
    busy_timeout prevents 'database is locked' errors under write contention.
    """
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row  # Return results as dict instead of tuple
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


@contextmanager
def get_db():
    """
    Context manager for safe database access.
    Guarantees connection is always closed and transaction is rolled back on error.
    Use for new code: `with get_db() as conn:`
    """
    conn = get_db_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db():
    """Initialize the relational database schema."""
    os.makedirs("data", exist_ok=True)
    conn = get_db_connection()
    c = conn.cursor()

    # 1. Table: users
    c.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id TEXT PRIMARY KEY,
            name TEXT,
            max_hr INTEGER DEFAULT 185,
            rest_hr INTEGER DEFAULT 55,
            race_date TEXT,
            current_goal TEXT,
            is_active BOOLEAN DEFAULT 1
        )
    """)

    # 2. Table: run_activities
    c.execute("""
        CREATE TABLE IF NOT EXISTS run_activities (
            activity_id TEXT PRIMARY KEY,
            user_id TEXT,
            name TEXT,
            start_date DATETIME,
            distance_km REAL,
            moving_time_min REAL,
            avg_hr INTEGER,
            max_hr INTEGER,
            suffer_score INTEGER,
            trimp_score REAL,
            gcs_score INTEGER DEFAULT NULL,
            FOREIGN KEY (user_id) REFERENCES users (user_id)
        )
    """)

    # [NEW] Auto-migrate: Add gcs_score column to legacy DB if not exists
    try:
        c.execute(
            "ALTER TABLE run_activities ADD COLUMN gcs_score INTEGER DEFAULT NULL"
        )
    except sqlite3.OperationalError:
        pass  # Ignore if column already exists

    # [PHASE 1] Coach Strava Metrics Upgrade — 25 new computed metric columns
    _metric_migrations = [
        "ALTER TABLE run_activities ADD COLUMN rpe_score INTEGER",
        "ALTER TABLE run_activities ADD COLUMN analysis_status TEXT",
        # Group A — Aerobic Base
        "ALTER TABLE run_activities ADD COLUMN aerobic_decoupling_pct REAL DEFAULT NULL",
        "ALTER TABLE run_activities ADD COLUMN cardiac_drift_pct REAL DEFAULT NULL",
        "ALTER TABLE run_activities ADD COLUMN avg_efficiency_factor REAL DEFAULT NULL",
        "ALTER TABLE run_activities ADD COLUMN hr_zone_distribution TEXT DEFAULT NULL",  # JSON
        "ALTER TABLE run_activities ADD COLUMN time_in_hr_zones_sec TEXT DEFAULT NULL",  # JSON
        # Group B — Cadence / Mechanics
        "ALTER TABLE run_activities ADD COLUMN avg_cadence_spm REAL DEFAULT NULL",
        "ALTER TABLE run_activities ADD COLUMN avg_stride_length_m REAL DEFAULT NULL",
        # Group C — Pace / Effort
        "ALTER TABLE run_activities ADD COLUMN avg_pace_min_km REAL DEFAULT NULL",
        "ALTER TABLE run_activities ADD COLUMN pace_variability_cv REAL DEFAULT NULL",
        "ALTER TABLE run_activities ADD COLUMN positive_split_ratio REAL DEFAULT NULL",
        "ALTER TABLE run_activities ADD COLUMN time_in_pace_zones_pct TEXT DEFAULT NULL",  # JSON
        # Group D — Elevation / Grade
        "ALTER TABLE run_activities ADD COLUMN total_elevation_gain_m REAL DEFAULT NULL",
        "ALTER TABLE run_activities ADD COLUMN grade_adjusted_pace_min_km REAL DEFAULT NULL",
        # Group E — Power (Stryd only, all nullable)
        "ALTER TABLE run_activities ADD COLUMN avg_power_watts REAL DEFAULT NULL",
        "ALTER TABLE run_activities ADD COLUMN normalized_power_watts REAL DEFAULT NULL",
        "ALTER TABLE run_activities ADD COLUMN intensity_factor REAL DEFAULT NULL",
        "ALTER TABLE run_activities ADD COLUMN training_stress_score REAL DEFAULT NULL",
        # Group F — Interval / Sprint (auto-detected)
        "ALTER TABLE run_activities ADD COLUMN workout_type_detected TEXT DEFAULT NULL",
        "ALTER TABLE run_activities ADD COLUMN interval_reps_count INTEGER DEFAULT NULL",
        "ALTER TABLE run_activities ADD COLUMN interval_avg_pace_min_km REAL DEFAULT NULL",
        "ALTER TABLE run_activities ADD COLUMN interval_pace_consistency_pct REAL DEFAULT NULL",
        "ALTER TABLE run_activities ADD COLUMN interval_avg_hr_bpm REAL DEFAULT NULL",
        "ALTER TABLE run_activities ADD COLUMN recovery_hr_quality_bpm REAL DEFAULT NULL",
        "ALTER TABLE run_activities ADD COLUMN max_velocity_m_s REAL DEFAULT NULL",
        "ALTER TABLE run_activities ADD COLUMN anaerobic_time_sec REAL DEFAULT NULL",
        "ALTER TABLE run_activities ADD COLUMN z4_z5_time_pct REAL DEFAULT NULL",
        # Origin of the row; pre-existing rows are Strava imports.
        "ALTER TABLE run_activities ADD COLUMN source TEXT DEFAULT 'strava'",
    ]
    for _sql in _metric_migrations:
        try:
            c.execute(_sql)
        except sqlite3.OperationalError:
            pass  # Column already exists

    # 2b. Table: run_activity_raw (full Strava payload per run for analysis, recall, tools)
    c.execute("""
        CREATE TABLE IF NOT EXISTS run_activity_raw (
            activity_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            activity_name TEXT,
            full_meta TEXT,
            stream_csv TEXT,
            stream_file_path TEXT,
            fetched_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (activity_id) REFERENCES run_activities (activity_id)
        )
    """)
    try:
        c.execute("ALTER TABLE run_activity_raw ADD COLUMN stream_file_path TEXT")
    except sqlite3.OperationalError:
        pass  # Column already exists

    # 3. Table: chat_history (Upgraded)
    c.execute("""
        CREATE TABLE IF NOT EXISTS chat_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT,
            role TEXT,
            content TEXT,
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users (user_id)
        )
    """)

    # 4. Table: training_plans (Single Source of Truth)
    # [REFACTOR MULTI-TENANT] Check if legacy table exists and lacks user_id to Migrate
    cursor = c.execute("PRAGMA table_info(training_plans)")
    columns = [col[1] for col in cursor.fetchall()]

    if columns and "user_id" not in columns:
        logger.info(
            "[DATABASE] Migrating training_plans table to Multi-Tenant architecture..."
        )
        c.execute("ALTER TABLE training_plans RENAME TO training_plans_old")
        c.execute("""
            CREATE TABLE training_plans (
                user_id TEXT,
                date TEXT,
                workout_title TEXT,
                description TEXT,
                status TEXT DEFAULT 'Pending',
                PRIMARY KEY (user_id, date)
            )
        """)
        # Migrate old data (assign temporarily to 'default' user)
        c.execute(
            "INSERT INTO training_plans (user_id, date, workout_title, description, status) SELECT 'default', date, workout_title, description, status FROM training_plans_old"
        )
        c.execute("DROP TABLE training_plans_old")
    else:
        # Create standard Multi-Tenant table
        c.execute("""
            CREATE TABLE IF NOT EXISTS training_plans (
                user_id TEXT,
                date TEXT,
                workout_title TEXT,
                description TEXT,
                status TEXT DEFAULT 'Pending',
                PRIMARY KEY (user_id, date)
            )
        """)

    # [MIGRATION] Add extended columns to training_plans if missing (added in weekly_plan_generation phase)
    _training_plan_migrations = [
        "ALTER TABLE training_plans ADD COLUMN workout_type TEXT",
        "ALTER TABLE training_plans ADD COLUMN target_distance_km REAL",
        "ALTER TABLE training_plans ADD COLUMN target_duration_min REAL",
        "ALTER TABLE training_plans ADD COLUMN target_pace_range TEXT",
        "ALTER TABLE training_plans ADD COLUMN target_hr_zone TEXT",
        "ALTER TABLE training_plans ADD COLUMN target_hr_range TEXT",
        "ALTER TABLE training_plans ADD COLUMN rpe_target INTEGER",
        "ALTER TABLE training_plans ADD COLUMN nutrition_alert TEXT",
        "ALTER TABLE training_plans ADD COLUMN weekly_plan_id INTEGER",
        "ALTER TABLE training_plans ADD COLUMN created_at TEXT DEFAULT CURRENT_TIMESTAMP",
        "ALTER TABLE training_plans ADD COLUMN updated_at TEXT DEFAULT CURRENT_TIMESTAMP",
    ]
    for _sql in _training_plan_migrations:
        try:
            c.execute(_sql)
        except sqlite3.OperationalError:
            pass  # Column already exists

    c.execute(_WEEKLY_PLANS_DDL)

    # 5. [SPRINT A] Table: user_weekly_targets (Ledger Pattern for Weekly Volume)
    c.execute("""
        CREATE TABLE IF NOT EXISTS user_weekly_targets (
            user_id TEXT,
            week_start_date TEXT,       -- Format YYYY-MM-DD (Always a Monday)
            standard_target_km REAL,    -- Original volume assigned by Coach
            actual_target_km REAL,      -- Negotiated volume set by AI or User
            ai_reasoning TEXT,          -- Reason for AI adjustment
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (user_id, week_start_date)
        )
    """)
    # [PHASE 8] Multi-Agent Core Memory Table (Multi-Tenant Ready)
    c.execute("""
        CREATE TABLE IF NOT EXISTS core_memory (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL DEFAULT 'default_user',
            domain TEXT NOT NULL,
            category TEXT NOT NULL,
            fact TEXT NOT NULL,
            confidence REAL DEFAULT 1.0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            last_accessed TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            status TEXT DEFAULT 'active'
        )
    """)

    # [DATABASE MIGRATION] Zero-downtime column injection for existing DB
    try:
        cursor_check = c.execute("PRAGMA table_info(core_memory)")
        columns = [col[1] for col in cursor_check.fetchall()]
        if "user_id" not in columns:
            logger.info(
                "[DATABASE] Migrating core_memory to support Multi-Tenant (adding user_id)..."
            )
            c.execute(
                "ALTER TABLE core_memory ADD COLUMN user_id TEXT DEFAULT 'default_user'"
            )
    except Exception as e:
        logger.error(f"[DATABASE] Migration error on core_memory: {e}")

    # [NEWS AGENT] Table: news_sent_articles (dedup — prevents same article sent morning + afternoon)
    c.execute("""
        CREATE TABLE IF NOT EXISTS news_sent_articles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            article_link TEXT NOT NULL,
            session TEXT NOT NULL,
            sent_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    c.execute("""
        CREATE INDEX IF NOT EXISTS idx_news_sent_user_link
        ON news_sent_articles (user_id, article_link)
    """)

    # [NEWS AGENT] Table: news_agent_state (persistent key-value memory for news agent)
    c.execute("""
        CREATE TABLE IF NOT EXISTS news_agent_state (
            user_id TEXT NOT NULL,
            key TEXT NOT NULL,
            value TEXT NOT NULL,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (user_id, key)
        )
    """)

    # [LOG AUDIT] Table: audit_entries (structured log issue tracker)
    c.execute("""
        CREATE TABLE IF NOT EXISTS audit_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            severity TEXT NOT NULL CHECK(severity IN ('error', 'warning', 'info')),
            category TEXT NOT NULL,
            message TEXT NOT NULL,
            raw_line TEXT NOT NULL,
            status TEXT DEFAULT 'open' CHECK(status IN ('open', 'acknowledged', 'resolved')),
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(user_id, raw_line)
        )
    """)
    c.execute("""
        CREATE INDEX IF NOT EXISTS idx_audit_user_status
        ON audit_entries(user_id, status)
    """)
    c.execute("""
        CREATE INDEX IF NOT EXISTS idx_audit_severity
        ON audit_entries(severity, category)
    """)

    # [PHASE 1] Index for user+date range queries on computed metrics
    c.execute("""
        CREATE INDEX IF NOT EXISTS idx_run_activities_user_date
        ON run_activities(user_id, start_date)
    """)

    # [GARMIN] Ensure schema exists and reconcile any missing metric column.
    # Single source of truth: _GARMIN_METRIC_COLUMNS (see GARMIN DAILY METRICS section).
    try:
        _ensure_garmin_schema(c)
    except Exception as e:
        logger.error(f"[DATABASE] garmin_daily_metrics migration error: {e}")

    conn.commit()
    conn.close()
    logger.info(
        "[DATABASE] Relational DB initialized successfully (Multi-Tenant Ready)."
    )


# ==========================================
# USERS CRUD
# ==========================================
def upsert_user(
    user_id: str, name: str = "Runner", max_hr: int = 185, rest_hr: int = 55
):
    """Insert a new user or update existing user."""
    try:
        conn = get_db_connection()
        c = conn.cursor()
        c.execute(
            """
            INSERT INTO users (user_id, name, max_hr, rest_hr)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                name=excluded.name,
                max_hr=excluded.max_hr,
                rest_hr=excluded.rest_hr
        """,
            (str(user_id), name, max_hr, rest_hr),
        )
        conn.commit()
        conn.close()
    except Exception as e:
        logger.error(f"[DB_ERROR] Failed to upsert user: {e}")


def get_user(user_id: str) -> Optional[Dict]:
    """Retrieve user physiology profile."""
    try:
        conn = get_db_connection()
        c = conn.cursor()
        c.execute("SELECT * FROM users WHERE user_id = ?", (str(user_id),))
        row = c.fetchone()
        conn.close()
        return dict(row) if row else None
    except Exception as e:
        logger.error(f"[DB_ERROR] Failed to get user: {e}")
        return None


# ==========================================
# RUN ACTIVITIES CRUD
# ==========================================
def save_run_activity(user_id: str, activity_data: dict):
    """Save run activity to SQLite. Use UPSERT to ensure Data Integrity between Webhook and Harvest pipelines."""
    with get_db() as conn:
        c = conn.cursor()

        # [ARCHITECTURE UPDATE] Use ON CONFLICT DO UPDATE (UPSERT)
        # If a Placeholder exists (created by Webhook), it will populate NULL columns WITHOUT losing gcs_score
        c.execute(
            """
            INSERT INTO run_activities 
            (activity_id, user_id, name, start_date, distance_km, moving_time_min, avg_hr, max_hr, suffer_score, trimp_score, source, analysis_status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(activity_id) DO UPDATE SET
                name=excluded.name,
                start_date=excluded.start_date,
                distance_km=excluded.distance_km,
                moving_time_min=excluded.moving_time_min,
                avg_hr=excluded.avg_hr,
                max_hr=excluded.max_hr,
                suffer_score=excluded.suffer_score,
                trimp_score=excluded.trimp_score
            WHERE run_activities.user_id = excluded.user_id
        """,
            (
                str(activity_data["activity_id"]),
                str(user_id),
                activity_data.get("name"),
                activity_data.get("start_date"),
                activity_data.get("distance_km"),
                activity_data.get("moving_time_min"),
                activity_data.get("avg_hr"),
                activity_data.get("max_hr"),
                activity_data.get("suffer_score"),
                activity_data.get("trimp_score"),
                activity_data.get("source") or "strava",
                activity_data.get("analysis_status"),
            ),
        )
        if not c.rowcount:
            raise ValueError("Activity owner does not match existing record")


def update_run_gcs_score(activity_id: str, user_id: str, gcs_score: int):
    """Update GCS score, automatically creating a placeholder if the run hasn't been Harvested yet."""
    try:
        conn = get_db_connection()
        c = conn.cursor()
        # [FIX BUG] Create a placeholder row first so GCS score is not lost
        c.execute(
            "INSERT OR IGNORE INTO run_activities (activity_id, user_id) VALUES (?, ?)",
            (str(activity_id), str(user_id)),
        )
        # Then update the GCS score
        c.execute(
            "UPDATE run_activities SET gcs_score = ?, analysis_status = 'complete' WHERE activity_id = ? AND user_id = ?",
            (gcs_score, str(activity_id), str(user_id)),
        )
        conn.commit()
        conn.close()
    except Exception as e:
        logger.error(f"[DB_ERROR] Failed to update GCS: {e}")


RECENT_TOTALS_DAYS = 28


def get_run_totals_km(user_id: str) -> dict:
    """Distance totals (km) for the last RECENT_TOTALS_DAYS days, this year, and all time."""
    try:
        with get_db() as conn:
            row = conn.execute(
                """
                SELECT
                  COALESCE(SUM(CASE WHEN date(start_date) >= date('now', ?)
                               THEN distance_km END), 0) AS recent,
                  COALESCE(SUM(CASE WHEN strftime('%Y', start_date) = strftime('%Y', 'now')
                               THEN distance_km END), 0) AS ytd,
                  COALESCE(SUM(distance_km), 0) AS total
                FROM run_activities WHERE user_id = ?
                """,
                (f"-{RECENT_TOTALS_DAYS} days", str(user_id)),
            ).fetchone()
            return {
                "recent_run_totals": round(row["recent"], 1),
                "ytd_run_totals": round(row["ytd"], 1),
                "all_run_totals": round(row["total"], 1),
            }
    except Exception as e:
        logger.error(f"[DB_ERROR] get_run_totals_km failed: {e}")
        return {}


def get_latest_run_date(user_id: str) -> Optional[str]:
    """YYYY-MM-DD of the newest stored run for the user, or None when there are none."""
    try:
        with get_db() as conn:
            row = conn.execute(
                "SELECT max(date(start_date)) AS d FROM run_activities WHERE user_id = ?",
                (str(user_id),),
            ).fetchone()
            return row["d"] if row and row["d"] else None
    except Exception as e:
        logger.error(f"[DB_ERROR] get_latest_run_date failed: {e}")
        return None


DUPLICATE_START_WINDOW_MIN = 5
DUPLICATE_DISTANCE_TOLERANCE = 0.03


def has_run_activity(activity_id: str) -> bool:
    """True when a run with this exact id is already stored."""
    try:
        with get_db() as conn:
            row = conn.execute(
                "SELECT 1 FROM run_activities WHERE activity_id=?", (str(activity_id),)
            ).fetchone()
            return row is not None
    except Exception as e:
        logger.error(f"[DB_ERROR] has_run_activity failed: {e}")
        return False


def needs_run_detail(user_id: str, activity_id: str) -> bool:
    """Return whether this user's Runalyze summary still lacks raw detail."""
    with get_db() as conn:
        return (
            conn.execute(
                """SELECT 1 FROM run_activities AS a
               WHERE a.user_id = ? AND a.activity_id = ? AND a.source = 'runalyze'
                 AND NOT EXISTS (SELECT 1 FROM run_activity_raw AS r
                                 WHERE r.user_id = a.user_id AND r.activity_id = a.activity_id)""",
                (str(user_id), str(activity_id)),
            ).fetchone()
            is not None
        )


def find_duplicate_run(
    user_id: str, start_date: Optional[str], distance_km: float, exclude_id: str
) -> Optional[str]:
    """Id of a stored run that is the same workout under another id, else None.

    Same user, start within DUPLICATE_START_WINDOW_MIN minutes and distance within
    DUPLICATE_DISTANCE_TOLERANCE — used to avoid double-counting a run that exists
    both as a legacy Strava row and as a Runalyze row.
    """
    if not start_date or not distance_km:
        return None
    try:
        with get_db() as conn:
            row = conn.execute(
                """
                SELECT activity_id FROM run_activities
                WHERE user_id = ? AND activity_id != ?
                  AND abs(julianday(start_date) - julianday(?)) * 1440 <= ?
                  AND abs(distance_km - ?) <= ? * ?
                LIMIT 1
                """,
                (
                    str(user_id),
                    str(exclude_id),
                    start_date,
                    DUPLICATE_START_WINDOW_MIN,
                    distance_km,
                    DUPLICATE_DISTANCE_TOLERANCE,
                    distance_km,
                ),
            ).fetchone()
            return row["activity_id"] if row else None
    except Exception as e:
        logger.error(f"[DB_ERROR] find_duplicate_run failed: {e}")
        return None


def delete_run_activity(activity_id: str):
    """Delete a run activity from the database when receiving a Delete signal from Strava.
    Also removes the stream file if it exists (path stored in run_activity_raw).
    """
    try:
        conn = get_db_connection()
        c = conn.cursor()
        c.execute(
            "SELECT stream_file_path FROM run_activity_raw WHERE activity_id = ?",
            (str(activity_id),),
        )
        row = c.fetchone()
        stream_path = (
            row["stream_file_path"] if row and row["stream_file_path"] else None
        )
        c.execute(
            "DELETE FROM run_activity_raw WHERE activity_id = ?", (str(activity_id),)
        )
        c.execute(
            "DELETE FROM run_activities WHERE activity_id = ?", (str(activity_id),)
        )
        conn.commit()
        conn.close()
        if stream_path:
            try:
                from pathlib import Path
                from app.services.stream_storage import DATA_DIR

                full = Path(DATA_DIR) / stream_path.lstrip("/").replace("data/", "")
                if full.is_file():
                    full.unlink()
                    logger.info(f"[DB] Deleted stream file {full}")
            except Exception as e:
                logger.warning(
                    f"[DB] Could not delete stream file for {activity_id}: {e}"
                )
        logger.info(
            f"[DB] Successfully deleted run activity {activity_id} from SQLite."
        )
    except Exception as e:
        logger.error(f"[DB_ERROR] Error deleting run activity {activity_id}: {e}")


def list_run_activity_ids_in_date_range(
    user_id: str,
    start_date_str: str,
    end_date_str: str,
    source: Optional[str] = None,
) -> List[Dict]:
    """
    Return list of run activity ids in the inclusive date range [start_date_str, end_date_str].
    Each item is a dict: {"activity_id": str, "start_date": str} ordered by start_date DESC.
    Dates must be YYYY-MM-DD strings. When ``source`` is given, only rows from that
    source are returned (reconcile must never touch rows from another source).
    """
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        source_clause = "AND source = ?" if source else ""
        params = (str(user_id), start_date_str, end_date_str) + (
            (source,) if source else ()
        )
        cursor.execute(
            f"""
            SELECT activity_id, start_date FROM run_activities
            WHERE user_id = ? AND date(start_date) >= ? AND date(start_date) <= ?
            {source_clause}
            ORDER BY start_date DESC
        """,
            params,
        )
        rows = cursor.fetchall()
        conn.close()
        return [{"activity_id": r[0], "start_date": r[1]} for r in rows]
    except Exception as e:
        logger.error(f"[DB_ERROR] list_run_activity_ids_in_date_range: {e}")
        return []


def get_activities_needing_analysis(user_id: str, days_back: int = 3) -> List[Dict]:
    """
    Return recent run activities with gcs_score IS NULL — webhook analysis failed or never ran.
    Used by the retry scheduler to re-attempt Gemini analysis.
    """
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT activity_id, name, start_date, distance_km, source
            FROM run_activities
            WHERE user_id = ?
              AND (analysis_status = 'pending' OR (analysis_status IS NULL AND gcs_score IS NULL))
              AND date(start_date) >= date('now', ? || ' days')
            ORDER BY start_date DESC
            """,
            (str(user_id), f"-{days_back}"),
        )
        rows = cursor.fetchall()
        conn.close()
        return [
            {
                "activity_id": r["activity_id"],
                "name": r["name"],
                "start_date": r["start_date"],
                "distance_km": r["distance_km"],
                "source": r["source"],
            }
            for r in rows
        ]
    except Exception as e:
        logger.error(f"[DB_ERROR] get_activities_needing_analysis: {e}")
        return []


def save_run_activity_raw(
    user_id: str,
    activity_id: str,
    activity_name: str,
    full_meta: dict,
    stream_csv: Optional[str] = None,
    stream_file_path: Optional[str] = None,
):
    """
    Persist full run data: metadata in DB; stream content in file (path stored here).
    full_meta: extended_meta from Strava (splits, laps, best_efforts, device_name, etc.).
    stream_file_path: relative path from data/ to JSON file (e.g. streams/user_id/activity_id.json).
    """
    with get_db() as conn:
        c = conn.cursor()
        meta_json = json.dumps(full_meta, ensure_ascii=False, default=str)
        c.execute(
            """
            INSERT INTO run_activity_raw (activity_id, user_id, activity_name, full_meta, stream_csv, stream_file_path, fetched_at)
            VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(activity_id) DO UPDATE SET
                activity_name=excluded.activity_name,
                full_meta=excluded.full_meta,
                stream_csv=excluded.stream_csv,
                stream_file_path=excluded.stream_file_path,
                fetched_at=CURRENT_TIMESTAMP
            WHERE run_activity_raw.user_id = excluded.user_id
        """,
            (
                str(activity_id),
                str(user_id),
                activity_name or "",
                meta_json,
                stream_csv or "",
                stream_file_path or "",
            ),
        )


def get_run_activity_raw(activity_id: str) -> Optional[Dict]:
    """
    Load full run data (metadata + stream file path) for analysis, recall, or tools.
    Returns dict with keys: activity_name, full_meta (dict), stream_file_path (str), fetched_at; or None.
    Stream content: load from file via stream_storage.load_activity_stream_from_file(stream_file_path).
    """
    try:
        conn = get_db_connection()
        c = conn.cursor()
        c.execute(
            "SELECT activity_name, full_meta, stream_csv, stream_file_path, fetched_at FROM run_activity_raw WHERE activity_id = ?",
            (str(activity_id),),
        )
        row = c.fetchone()
        conn.close()
        if not row:
            return None
        meta = json.loads(row["full_meta"]) if row["full_meta"] else {}
        out = {
            "activity_name": row["activity_name"],
            "full_meta": meta,
            "fetched_at": row["fetched_at"],
        }
        if "stream_file_path" in row.keys():
            out["stream_file_path"] = row["stream_file_path"] or ""
        else:
            out["stream_file_path"] = ""
        out["stream_csv"] = (
            row["stream_csv"] if row["stream_csv"] else ""
        )  # legacy; prefer loading from file
        return out
    except Exception as e:
        logger.error(f"[DB_ERROR] get_run_activity_raw {activity_id}: {e}")
        return None


# ==========================================
# CHAT HISTORY CRUD
# ==========================================
def save_message(user_id: str, role: str, text: str):
    """Save conversation message to chat history."""
    try:
        conn = get_db_connection()
        c = conn.cursor()
        c.execute(
            "INSERT INTO chat_history (user_id, role, content) VALUES (?, ?, ?)",
            (str(user_id), role, text),
        )
        conn.commit()
        conn.close()
    except Exception as e:
        logger.error(f"[DB_ERROR] Save Message Error: {e}")


def load_history_for_gemini(user_id: str, limit: int = 20) -> List[Dict]:
    """Load conversation history for the AI Agent."""
    try:
        conn = get_db_connection()
        c = conn.cursor()
        c.execute(
            "SELECT role, content FROM chat_history WHERE user_id = ? ORDER BY timestamp DESC, rowid DESC LIMIT ?",
            (str(user_id), limit),
        )
        rows = c.fetchall()
        conn.close()

        history = []
        for row in reversed(rows):
            history.append({"role": row["role"], "parts": [row["content"]]})
        return history
    except Exception as e:
        logger.error(f"[DB_ERROR] Load History Error: {e}")
        return []


def clear_history(user_id: str):
    """Clear conversation history for a specific user."""
    try:
        conn = get_db_connection()
        c = conn.cursor()
        c.execute("DELETE FROM chat_history WHERE user_id = ?", (str(user_id),))
        conn.commit()
        conn.close()
    except Exception as e:
        logger.error(f"[DB_ERROR] Clear History Error: {e}")


# ==========================================
# ADVANCED ANALYTICS (AI QUERIES)
# ==========================================
def get_training_loads(user_id: str) -> dict:
    """
    [UPGRADED] Calculate both TRIMP Loads and Weekly Mileage in a single DB scan.
    Returns data used for ACWR and the 15% Volume Rule.
    """
    try:
        conn = get_db_connection()
        cursor = conn.cursor()

        # Fetch data from the last 28 days
        cursor.execute(
            """
            SELECT trimp_score, distance_km, start_date 
            FROM run_activities 
            WHERE user_id = ? AND start_date >= date('now', '-28 days')
        """,
            (str(user_id),),
        )
        rows = cursor.fetchall()
        conn.close()

        acute_trimp = 0.0
        chronic_trimp = 0.0
        total_dist_28d = 0.0  # [NEW]

        from datetime import datetime, timedelta

        now = datetime.now()
        seven_days_ago = (now - timedelta(days=7)).isoformat()

        for row in rows:
            trimp = row["trimp_score"] or 0
            dist = row["distance_km"] or 0
            s_date = row["start_date"]

            # Calculate TRIMP
            chronic_trimp += trimp
            if s_date >= seven_days_ago:
                acute_trimp += trimp

            # Calculate Mileage [NEW]
            total_dist_28d += dist

        return {
            "acute_load_7d": round(acute_trimp, 1),
            "chronic_load_28d": round(chronic_trimp, 1),  # 28-day total
            "avg_weekly_mileage": round(
                total_dist_28d / 4.0, 1
            ),  # [NEW] Average km per week
        }
    except Exception as e:
        logger.error(f"[DB_ERROR] get_training_loads Error: {e}")
        return {"acute_load_7d": 0, "chronic_load_28d": 0, "avg_weekly_mileage": 0}


def get_coaching_review(user_id: str, now: datetime) -> str:
    """Read this week's schedule and recorded runs, plus the previous week's reflection."""
    monday = (now - timedelta(days=now.weekday())).date()
    week_start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(
        days=now.weekday()
    )
    # chat_history timestamps are SQLite UTC; activity start_date stores local time.
    cutoff = week_start.astimezone(pytz.UTC).strftime("%Y-%m-%d %H:%M:%S")
    previous_start = (
        (week_start - timedelta(days=7))
        .astimezone(pytz.UTC)
        .strftime("%Y-%m-%d %H:%M:%S")
    )
    try:
        with get_db() as db:
            plans = db.execute(
                """SELECT date, workout_title, status, target_distance_km FROM training_plans
                   WHERE user_id=? AND date BETWEEN ? AND ? ORDER BY date""",
                (user_id, monday.isoformat(), now.date().isoformat()),
            ).fetchall()
            runs = db.execute(
                """SELECT start_date, name, distance_km, avg_hr FROM run_activities
                   WHERE user_id=? AND substr(start_date,1,10) BETWEEN ? AND ?
                   AND substr(replace(start_date,'T',' '),1,19) <= ? ORDER BY start_date""",
                (
                    user_id,
                    monday.isoformat(),
                    now.date().isoformat(),
                    now.strftime("%Y-%m-%d %H:%M:%S"),
                ),
            ).fetchall()
            remarks = db.execute(
                """SELECT content FROM chat_history WHERE user_id=? AND role='user'
                   AND timestamp BETWEEN ? AND ? AND substr(content,1,1) != '/'
                   ORDER BY timestamp DESC, id DESC LIMIT 3""",
                (
                    user_id,
                    cutoff,
                    now.astimezone(pytz.UTC).strftime("%Y-%m-%d %H:%M:%S"),
                ),
            ).fetchall()
            prior = db.execute(
                """SELECT content FROM chat_history WHERE user_id=? AND role='model'
                   AND content LIKE '[WEEKLY REFLECTION]%' AND timestamp >= ? AND timestamp < ?
                   ORDER BY timestamp DESC, id DESC LIMIT 1""",
                (user_id, previous_start, cutoff),
            ).fetchone()
    except sqlite3.Error as exc:
        logger.warning("[DB_ERROR] Coaching review unavailable: %s", exc)
        return "Chưa đọc được lịch và dữ liệu chạy để đối chiếu."
    lines = [f"Tuần từ {monday} đến {now.date()}."]
    for plan in plans:
        target = (
            f", {plan['target_distance_km']:g} km"
            if plan["target_distance_km"] is not None
            else ""
        )
        lines.append(
            f"Giáo án {plan['date']}: {plan['workout_title']} ({plan['status']}{target})."
        )
    for run in runs:
        distance = (
            f"{run['distance_km']} km"
            if run["distance_km"] is not None
            else "chưa có cự ly"
        )
        heart_rate = (
            f", nhịp tim trung bình {run['avg_hr']} bpm" if run["avg_hr"] else ""
        )
        lines.append(
            f"Đã ghi nhận {str(run['start_date'])[:10]}: {run['name']}, {distance}{heart_rate}."
        )
    if not runs:
        lines.append("Chưa có bài chạy được ghi nhận trong khoảng này.")
    for remark in reversed(remarks):
        lines.append("Lời VĐV trong tuần: " + remark["content"][:300])
    if prior:
        lines.append(
            "Tổng kết tuần trước (để kiểm chứng): "
            + prior["content"].removeprefix("[WEEKLY REFLECTION]").strip()[:2000]
        )
    return "\n".join(lines)


def has_morning_briefing(user_id: str, now: datetime) -> bool:
    """True if a morning briefing was already saved on the local day of ``now``."""
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    since = midnight.astimezone(pytz.UTC).strftime("%Y-%m-%d %H:%M:%S")
    with get_db() as conn:
        row = conn.execute(
            """SELECT 1 FROM chat_history WHERE user_id=? AND role='model'
               AND content LIKE '[MORNING BRIEFING]%' AND timestamp >= ? LIMIT 1""",
            (str(user_id), since),
        ).fetchone()
    return row is not None


def get_recent_runs_log(user_id: str, limit: int = 10) -> str:
    """Get a formatted string of recent runs for the AI prompt."""
    try:
        conn = get_db_connection()
        c = conn.cursor()
        c.execute(
            """
            SELECT start_date, name, distance_km, trimp_score, gcs_score 
            FROM run_activities 
            WHERE user_id = ? ORDER BY start_date DESC LIMIT ?
        """,
            (str(user_id), limit),
        )
        rows = c.fetchall()
        conn.close()

        if not rows:
            return "No recent runs found in database."
        log_lines = []
        for r in rows:
            date_str = r["start_date"][:10] if r["start_date"] else "N/A"
            gcs_text = (
                f" | GCS: {r['gcs_score']}%" if r["gcs_score"] is not None else ""
            )
            log_lines.append(
                f"- {date_str}: {r['name']} | {r['distance_km']}km | TRIMP Load: {r['trimp_score']}{gcs_text}"
            )
        return "\n".join(log_lines)
    except Exception as e:
        logger.error(f"[DB_ERROR] Failed to get recent runs: {e}")
        return "Error loading recent runs."


def get_runs_in_last_days(user_id: str, days: int = 7) -> str:
    """Fetch accurately bounded running logs from the last N days."""
    try:
        conn = get_db_connection()
        cursor = conn.cursor()

        # Use SQLite date() for relative date filtering
        query = """
            SELECT start_date, name, distance_km, moving_time_min, avg_hr, trimp_score 
            FROM run_activities 
            WHERE user_id = ? AND start_date >= date('now', ?)
            ORDER BY start_date DESC
        """
        cursor.execute(query, (str(user_id), f"-{days} days"))
        rows = cursor.fetchall()
        conn.close()

        if not rows:
            return f"Không có bài chạy nào trong {days} ngày qua."
        log_lines = []
        for r in rows:
            date_str = r["start_date"][:10]

            # Calculate Pace (Min/km) from time and distance
            dist = r["distance_km"]
            mins = r["moving_time_min"]

            if dist > 0:
                pace_min = int(mins // dist)
                pace_sec = int(((mins / dist) % 1) * 60)
                pace_str = f"{pace_min}:{pace_sec:02d}"
            else:
                pace_str = "0:00"

            log_lines.append(
                f"- {date_str}: {r['name']} ({r['distance_km']}km, Pace {pace_str}, HR {r['avg_hr']}, TRIMP {r['trimp_score']})"
            )

        return "\n".join(log_lines)
    except Exception as e:
        logger.error(f"[DB_ERROR] Error fetching log for last {days} days: {e}")
        return "Lỗi đọc dữ liệu."


def get_historical_training_loads(user_id: str, days: int = 30) -> dict:
    """Calculate the time series of Acute, Chronic, and Optimal Range for charting."""
    try:
        conn = get_db_connection()
        c = conn.cursor()
        # Fetch 60 days of data to provide enough baseline for calculating the 28-day Chronic load over the last 30 days
        c.execute(
            """
            SELECT start_date, trimp_score 
            FROM run_activities 
            WHERE user_id = ? AND start_date >= date('now', '-60 days')
        """,
            (str(user_id),),
        )
        rows = c.fetchall()
        conn.close()

        # Group TRIMP by day
        daily_trimp = {}
        for r in rows:
            date_str = r["start_date"][:10]
            daily_trimp[date_str] = daily_trimp.get(date_str, 0) + (
                r["trimp_score"] or 0
            )

        history = {
            "dates": [],
            "acute": [],
            "chronic": [],
            "optimal_min": [],
            "optimal_max": [],
        }
        base_date = datetime.now().date()

        # Iterate backward from N days ago to today
        for i in range(days - 1, -1, -1):
            target_date = base_date - timedelta(days=i)

            # Calculate Acute (Sum of previous 7 days)
            acute = sum(
                daily_trimp.get(
                    (target_date - timedelta(days=j)).strftime("%Y-%m-%d"), 0
                )
                for j in range(7)
            )

            # Calculate TOTAL Chronic (28 days)
            chronic_total = sum(
                daily_trimp.get(
                    (target_date - timedelta(days=j)).strftime("%Y-%m-%d"), 0
                )
                for j in range(28)
            )

            # [FIX BUG] SCALE CHRONIC TO MATCH ACUTE METRICS (AVERAGE OF 1 WEEK)
            chronic_scaled = chronic_total / 4 if chronic_total > 0 else 0

            history["dates"].append(target_date.strftime("%m-%d"))
            history["acute"].append(round(acute, 2))

            # Expose Chronic_Scaled for the chart so it aligns with Acute
            history["chronic"].append(round(chronic_scaled, 2))

            # Gray cloud optimal range centered on Chronic Scaled (ACWR 0.8 - 1.3)
            history["optimal_min"].append(round(chronic_scaled * 0.8, 2))
            history["optimal_max"].append(round(chronic_scaled * 1.3, 2))

        return history
    except Exception as e:
        logger.error(f"[DB_ERROR] get_historical_training_loads Error: {e}")
        return {
            "dates": [],
            "acute": [],
            "chronic": [],
            "optimal_min": [],
            "optimal_max": [],
        }


# ==========================================
# 📅 TRAINING PLAN MANAGEMENT (STATEFUL PLANNING)
# ==========================================


def update_daily_plan(
    user_id: str,
    target_date: str,
    workout_title: str,
    description: str,
    status: str = "Pending",
    workout_type: str | None = None,
    target_distance_km: float | None = None,
    target_pace_range: str | None = None,
    target_hr_zone: int | None = None,
    rpe_target: int | None = None,
) -> str:
    """[TOOL] Update or insert a new training plan for a specific date."""
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO training_plans (
                user_id, date, workout_title, description, status,
                workout_type, target_distance_km, target_pace_range,
                target_hr_zone, rpe_target
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, date) DO UPDATE SET
                workout_title=excluded.workout_title,
                description=excluded.description,
                status=excluded.status,
                workout_type=COALESCE(excluded.workout_type, workout_type),
                target_distance_km=COALESCE(excluded.target_distance_km, target_distance_km),
                target_pace_range=COALESCE(excluded.target_pace_range, target_pace_range),
                target_hr_zone=COALESCE(excluded.target_hr_zone, target_hr_zone),
                rpe_target=COALESCE(excluded.rpe_target, rpe_target)
        """,
            (
                str(user_id),
                target_date,
                workout_title,
                description,
                status,
                workout_type,
                target_distance_km,
                target_pace_range,
                target_hr_zone,
                rpe_target,
            ),
        )
        conn.commit()
        conn.close()
        return f"✅ Đã cập nhật giáo án ngày {target_date}: {workout_title} ({status})"
    except Exception as e:
        logger.error(f"[DB_ERROR] update_daily_plan Error: {e}")
        return f"❌ Lỗi cập nhật giáo án: {e}"


def get_upcoming_plans(user_id: str, limit_days: int = 7) -> str:
    """Get an overview of training plans from today up to N days into the future."""
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT date, workout_title, description, status 
            FROM training_plans 
            WHERE user_id = ? AND date >= date('now', 'localtime') 
            ORDER BY date ASC 
            LIMIT ?
        """,
            (str(user_id), limit_days),
        )
        rows = cursor.fetchall()
        conn.close()

        if not rows:
            return ""
        plan_text = [
            f"- Ngày {r['date']} [{r['status']}]: {r['workout_title']} - {r['description']}"
            for r in rows
        ]
        return "\n".join(plan_text)
    except Exception as e:
        logger.error(f"[DB_ERROR] get_upcoming_plans Error: {e}")
        return "Lỗi đọc giáo án."


def get_plan_for_date(user_id: str, target_date: str) -> dict:
    """Retrieve detailed training plan for an EXACT specific date."""
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT workout_title, description, status FROM training_plans WHERE user_id = ? AND date = ?",
            (str(user_id), target_date),
        )
        row = cursor.fetchone()
        conn.close()
        return dict(row) if row else None
    except Exception as e:
        logger.error(f"[DB_ERROR] get_plan_for_date Error: {e}")
        return None


def get_planned_weekly_volume(user_id: str, week_start_date: str) -> float:
    """Return total planned km from training_plans for the given week (Mon–Sun)."""
    try:
        from datetime import date, timedelta

        week_start = date.fromisoformat(week_start_date)
        week_end = (week_start + timedelta(days=6)).isoformat()
        with get_db() as conn:
            row = conn.execute(
                """
                SELECT COALESCE(SUM(target_distance_km), 0) as total
                FROM training_plans
                WHERE user_id=? AND date>=? AND date<=?
                """,
                (user_id, week_start_date, week_end),
            ).fetchone()
            return float(row[0]) if row else 0.0
    except Exception as e:
        logger.error(f"[DB_ERROR] get_planned_weekly_volume failed: {e}")
        return 0.0


def update_plan_status(user_id: str, target_date: str, status: str):
    """Update the completion status of a training plan."""
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE training_plans SET status = ? WHERE user_id = ? AND date = ?",
            (status, str(user_id), target_date),
        )
        conn.commit()
        conn.close()
    except Exception as e:
        logger.error(f"[DB_ERROR] update_plan_status Error: {e}")


def get_weekly_volume(user_id: str, target_date: datetime = None) -> float:
    """
    [GENERIC FUNCTION] Calculate total kilometers run for any given week.
    - user_id: Athlete ID.
    - target_date: Any date falling within the target week. If None, defaults to today.
    """
    tz = pytz.timezone(os.getenv("TZ", "Asia/Ho_Chi_Minh"))

    if target_date is None:
        target_date = datetime.now(tz)
    elif target_date.tzinfo is None:
        target_date = tz.localize(target_date)

    monday = target_date - timedelta(days=target_date.weekday())
    sunday = monday + timedelta(days=6)

    # [FIX] Chỉ lấy chuỗi ngày (YYYY-MM-DD), bỏ qua giờ phút giây
    start_str = monday.strftime("%Y-%m-%d")
    end_str = sunday.strftime("%Y-%m-%d")

    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        # [FIX] Dùng date(start_date) để SQLite tự chuẩn hóa chữ 'T' của Strava
        cursor.execute(
            """
            SELECT SUM(distance_km) FROM run_activities 
            WHERE user_id = ? AND date(start_date) >= ? AND date(start_date) <= ?
        """,
            (str(user_id), start_str, end_str),
        )

        result = cursor.fetchone()[0]
        return round(result, 2) if result else 0.0
    except Exception as e:
        logger.error(
            f"[DB_ERROR] Error calculating weekly volume for {target_date.strftime('%Y-%m-%d')}: {e}"
        )
        return 0.0
    finally:
        conn.close()


# =====================================================================
# SPRINT A: WEEKLY VOLUME INTELLIGENCE (Weekly Volume Ledger)
# =====================================================================


def get_weekly_target(user_id: str, week_start_date: str) -> dict:
    """
    Retrieve volume target information for a specific week.
    week_start_date MUST be in YYYY-MM-DD format representing a Monday.
    """
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT standard_target_km, actual_target_km, ai_reasoning 
            FROM user_weekly_targets 
            WHERE user_id = ? AND week_start_date = ?
        """,
            (str(user_id), week_start_date),
        )
        row = cursor.fetchone()
        conn.close()

        if row:
            return {
                "standard_target_km": row["standard_target_km"],
                "actual_target_km": row["actual_target_km"],
                "ai_reasoning": row["ai_reasoning"],
            }
        return None
    except Exception as e:
        logger.error(f"[DB_ERROR] get_weekly_target Error: {e}")
        return None


def upsert_weekly_target(
    user_id: str,
    week_start_date: str,
    standard_target_km: float,
    actual_target_km: float,
    ai_reasoning: str,
) -> bool:
    """
    Update or create a new volume target for a week.
    Allows the AI to autonomously document its adjustment reasoning.
    """
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO user_weekly_targets (user_id, week_start_date, standard_target_km, actual_target_km, ai_reasoning, updated_at)
            VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(user_id, week_start_date) DO UPDATE SET
                standard_target_km = excluded.standard_target_km,
                actual_target_km = excluded.actual_target_km,
                ai_reasoning = excluded.ai_reasoning,
                updated_at = CURRENT_TIMESTAMP
        """,
            (
                str(user_id),
                week_start_date,
                standard_target_km,
                actual_target_km,
                ai_reasoning,
            ),
        )
        conn.commit()
        conn.close()
        logger.info(
            f"[DB] Updated weekly target for week {week_start_date} for user {user_id}: Std={standard_target_km}, Actual={actual_target_km}"
        )
        return True
    except Exception as e:
        logger.error(f"[DB_ERROR] upsert_weekly_target Error: {e}")
        return False


# =====================================================================
# PHASE 1: COMPUTED METRICS CRUD (Coach Strava Metrics Upgrade)
# =====================================================================

_COMPUTED_METRIC_COLUMNS = [
    "aerobic_decoupling_pct",
    "cardiac_drift_pct",
    "avg_efficiency_factor",
    "hr_zone_distribution",
    "time_in_hr_zones_sec",
    "avg_cadence_spm",
    "avg_stride_length_m",
    "avg_pace_min_km",
    "pace_variability_cv",
    "positive_split_ratio",
    "time_in_pace_zones_pct",
    "total_elevation_gain_m",
    "grade_adjusted_pace_min_km",
    "avg_power_watts",
    "normalized_power_watts",
    "intensity_factor",
    "training_stress_score",
    "workout_type_detected",
    "interval_reps_count",
    "interval_avg_pace_min_km",
    "interval_pace_consistency_pct",
    "interval_avg_hr_bpm",
    "recovery_hr_quality_bpm",
    "max_velocity_m_s",
    "anaerobic_time_sec",
    "z4_z5_time_pct",
]


def upsert_run_computed_metrics(activity_id: str, user_id: str, metrics: dict) -> bool:
    """
    Upsert pre-computed stream metrics for a run. Creates a placeholder row first
    so metrics are never lost when Harvest hasn't run yet.
    Only updates columns present in metrics dict; other columns are untouched.
    """
    if not metrics:
        return False
    # Filter to only known metric columns to avoid injection
    safe = {k: v for k, v in metrics.items() if k in _COMPUTED_METRIC_COLUMNS}
    if not safe:
        return False
    try:
        with get_db() as conn:
            c = conn.cursor()
            # Ensure placeholder row exists
            c.execute(
                "INSERT OR IGNORE INTO run_activities (activity_id, user_id) VALUES (?, ?)",
                (str(activity_id), str(user_id)),
            )
            set_clause = ", ".join(f"{col} = ?" for col in safe)
            values = list(safe.values()) + [str(activity_id), str(user_id)]
            c.execute(
                f"UPDATE run_activities SET {set_clause} WHERE activity_id = ? AND user_id = ?",  # nosec B608
                values,
            )
        logger.info(
            f"[DB] Upserted computed metrics for activity {activity_id} ({len(safe)} fields)"
        )
        return True
    except Exception as e:
        logger.error(f"[DB_ERROR] upsert_run_computed_metrics: {e}")
        return False


def get_run_metrics_from_db(activity_id: str, user_id: str) -> dict:
    """
    Retrieve computed metrics for a single run.
    Returns dict with only the metric columns (not the base activity columns).
    Returns empty dict if no row found.
    """
    cols = ", ".join(_COMPUTED_METRIC_COLUMNS)
    try:
        with get_db() as conn:
            c = conn.cursor()
            c.execute(
                f"SELECT {cols} FROM run_activities WHERE activity_id = ? AND user_id = ?",  # nosec B608
                (str(activity_id), str(user_id)),
            )
            row = c.fetchone()
        if not row:
            return {}
        return {col: row[col] for col in _COMPUTED_METRIC_COLUMNS}
    except Exception as e:
        logger.error(f"[DB_ERROR] get_run_metrics_from_db: {e}")
        return {}


def get_metric_trend_data(user_id: str, metric_name: str, days: int = 28) -> List[Dict]:
    """
    Retrieve trend data for a specific computed metric over the last N days.
    Returns list of {start_date, activity_id, name, <metric_name>} dicts, newest first.
    Only returns rows where the metric is not NULL.
    """
    if metric_name not in _COMPUTED_METRIC_COLUMNS:
        logger.warning(f"[DB] Unknown metric for trend: {metric_name}")
        return []
    try:
        with get_db() as conn:
            c = conn.cursor()
            c.execute(
                f"""
                SELECT activity_id, name, start_date, {metric_name}
                FROM run_activities
                WHERE user_id = ?
                  AND {metric_name} IS NOT NULL
                  AND start_date >= date('now', ?)
                ORDER BY start_date DESC
                """,  # nosec B608
                (str(user_id), f"-{days} days"),
            )
            rows = c.fetchall()
        return [
            {
                "activity_id": r["activity_id"],
                "name": r["name"],
                "start_date": r["start_date"],
                metric_name: r[metric_name],
            }
            for r in rows
        ]
    except Exception as e:
        logger.error(f"[DB_ERROR] get_metric_trend_data({metric_name}): {e}")
        return []


def get_monthly_volume(user_id: str, year: int, month: int) -> dict:
    """
    Return total km, run count, avg pace, and longest run for a calendar month.
    month: 1-12.
    """
    try:
        start = f"{year:04d}-{month:02d}-01"
        # Last day: first day of next month minus 1
        if month == 12:
            end = f"{year + 1:04d}-01-01"
        else:
            end = f"{year:04d}-{month + 1:02d}-01"
        with get_db() as conn:
            c = conn.cursor()
            c.execute(
                """
                SELECT
                    COUNT(*) AS run_count,
                    ROUND(SUM(distance_km), 2) AS total_km,
                    ROUND(AVG(avg_pace_min_km), 2) AS avg_pace_min_km,
                    ROUND(MAX(distance_km), 2) AS longest_km
                FROM run_activities
                WHERE user_id = ?
                  AND date(start_date) >= ?
                  AND date(start_date) < ?
                """,
                (str(user_id), start, end),
            )
            row = c.fetchone()
        return {
            "year": year,
            "month": month,
            "run_count": row["run_count"] or 0,
            "total_km": row["total_km"] or 0.0,
            "avg_pace_min_km": row["avg_pace_min_km"],
            "longest_km": row["longest_km"] or 0.0,
        }
    except Exception as e:
        logger.error(f"[DB_ERROR] get_monthly_volume({year}-{month}): {e}")
        return {
            "year": year,
            "month": month,
            "run_count": 0,
            "total_km": 0.0,
            "avg_pace_min_km": None,
            "longest_km": 0.0,
        }


def get_yearly_volume(user_id: str, year: int) -> dict:
    """
    Return total km, run count, avg pace, longest run, and monthly breakdown for a year.
    """
    try:
        start = f"{year:04d}-01-01"
        end = f"{year + 1:04d}-01-01"
        with get_db() as conn:
            c = conn.cursor()
            c.execute(
                """
                SELECT
                    COUNT(*) AS run_count,
                    ROUND(SUM(distance_km), 2) AS total_km,
                    ROUND(AVG(avg_pace_min_km), 2) AS avg_pace_min_km,
                    ROUND(MAX(distance_km), 2) AS longest_km
                FROM run_activities
                WHERE user_id = ?
                  AND date(start_date) >= ?
                  AND date(start_date) < ?
                """,
                (str(user_id), start, end),
            )
            row = c.fetchone()
            # Monthly breakdown
            c.execute(
                """
                SELECT
                    strftime('%m', start_date) AS month,
                    COUNT(*) AS run_count,
                    ROUND(SUM(distance_km), 2) AS total_km
                FROM run_activities
                WHERE user_id = ?
                  AND date(start_date) >= ?
                  AND date(start_date) < ?
                GROUP BY strftime('%m', start_date)
                ORDER BY month
                """,
                (str(user_id), start, end),
            )
            monthly_rows = c.fetchall()
        monthly = [
            {
                "month": int(r["month"]),
                "run_count": r["run_count"],
                "total_km": r["total_km"],
            }
            for r in monthly_rows
        ]
        return {
            "year": year,
            "run_count": row["run_count"] or 0,
            "total_km": row["total_km"] or 0.0,
            "avg_pace_min_km": row["avg_pace_min_km"],
            "longest_km": row["longest_km"] or 0.0,
            "monthly_breakdown": monthly,
        }
    except Exception as e:
        logger.error(f"[DB_ERROR] get_yearly_volume({year}): {e}")
        return {
            "year": year,
            "run_count": 0,
            "total_km": 0.0,
            "avg_pace_min_km": None,
            "longest_km": 0.0,
            "monthly_breakdown": [],
        }


# ==========================================
# 🧠 MULTI-AGENT MEMORY MANAGEMENT (PHASE 8 - MULTI-TENANT)
# ==========================================


def insert_memory(
    user_id: str, domain: str, category: str, fact: str, status: str = "active"
):
    """
    [DATABASE] Inserts or mutates a state in 'core_memory'.
    Allows AI to archive obsolete facts by setting status='inactive'.
    Idempotent behavior: if the exact same state already exists, refresh last_accessed
    instead of inserting a duplicate row.
    """
    try:
        conn = get_db_connection()
        c = conn.cursor()
        c.execute(
            """
            SELECT id FROM core_memory
            WHERE user_id = ? AND domain = ? AND category = ? AND fact = ? AND status = ?
            ORDER BY rowid DESC
            LIMIT 1
            """,
            (str(user_id), domain, category, fact, status),
        )
        existing = c.fetchone()

        if existing:
            c.execute(
                """
                UPDATE core_memory
                SET last_accessed = CURRENT_TIMESTAMP
                WHERE id = ? AND user_id = ?
                """,
                (existing["id"], str(user_id)),
            )
            conn.commit()
            conn.close()
            logger.info(
                f"[DATABASE] Memory deduplicated: [{category}] {fact[:30]}... (Status: {status})"
            )
            return

        mem_id = str(uuid.uuid4())
        c.execute(
            """
            INSERT INTO core_memory (id, user_id, domain, category, fact, status)
            VALUES (?, ?, ?, ?, ?, ?)
        """,
            (mem_id, str(user_id), domain, category, fact, status),
        )
        conn.commit()
        conn.close()
        logger.info(
            f"[DATABASE] Memory committed: [{category}] {fact[:30]}... (Status: {status})"
        )
    except Exception as e:
        logger.error(f"[DATABASE] Error inserting memory: {e}")


def get_all_active_memories(user_id: str) -> list:
    """
    [DATABASE] Fetch the absolute latest active state for each category.
    Uses MAX(rowid) to guarantee exactly 1 unique record per category globally,
    eliminating Timestamp Collisions and Domain Drift.
    """
    conn = get_db_connection()
    memories = []
    try:
        cursor = conn.cursor()

        # [ZONE 1] Global Deduplication Subquery
        cursor.execute(
            """
            SELECT m1.id, m1.domain, m1.category, m1.fact 
            FROM core_memory m1
            INNER JOIN (
                SELECT category, MAX(rowid) as max_rowid
                FROM core_memory
                WHERE user_id = ?
                GROUP BY category
            ) m2 ON m1.rowid = m2.max_rowid
            WHERE m1.status = 'active'
        """,
            (str(user_id),),
        )

        rows = cursor.fetchall()

        memory_ids = []
        for row in rows:
            memories.append(
                {"id": row["id"], "category": row["category"], "fact": row["fact"]}
            )
            memory_ids.append(row["id"])

        # Update last_accessed to prevent decay
        if memory_ids:
            placeholders = ",".join("?" * len(memory_ids))
            cursor.execute(
                f"""
                UPDATE core_memory SET last_accessed = CURRENT_TIMESTAMP
                WHERE id IN ({placeholders}) AND user_id = ?
            """,  # nosec B608
                (*memory_ids, str(user_id)),
            )
            conn.commit()

        return memories
    except Exception as e:
        logger.error(f"[DATABASE] Error global memory fetch: {e}")
        return []
    finally:
        conn.close()


def archive_memory(user_id: str, memory_id: str) -> bool:
    """
    [BRAIN] Mark a memory as 'archived'.
    Secured by user_id.
    """
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            UPDATE core_memory SET status = 'archived' WHERE id = ? AND user_id = ?
        """,
            (memory_id, str(user_id)),
        )
        conn.commit()
        logger.info(f"[DB] Archived memory ID: {memory_id} for user {user_id}")
        return True
    except Exception as e:
        logger.error(f"[DB] Error archiving memory: {e}")
        return False
    finally:
        conn.close()


# ==========================================
# NEWS AGENT — PERSISTENT STATE / MEMORY
# ==========================================


def get_news_state(user_id: str, key: str) -> Optional[str]:
    """Return value for a news agent state key, or None if not set."""
    try:
        with get_db() as conn:
            row = conn.execute(
                "SELECT value FROM news_agent_state WHERE user_id = ? AND key = ?",
                (str(user_id), key),
            ).fetchone()
        return row["value"] if row else None
    except Exception as e:
        logger.error(f"[DB_ERROR] Failed to get news state {key}: {e}")
        return None


def set_news_state(user_id: str, key: str, value: str) -> None:
    """Upsert a news agent state key-value pair."""
    try:
        with get_db() as conn:
            conn.execute(
                """
                INSERT INTO news_agent_state (user_id, key, value, updated_at)
                VALUES (?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(user_id, key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (str(user_id), key, value),
            )
        logger.debug(f"[DB] Set news state {key} for user {user_id}")
    except Exception as e:
        logger.error(f"[DB_ERROR] Failed to set news state {key}: {e}")


# ==========================================
# LOG AUDIT CRUD
# ==========================================


def insert_audit_entry(
    user_id: str, severity: str, category: str, message: str, raw_line: str
) -> bool:
    """
    Insert a new audit entry. Returns True if inserted, False if duplicate (UNIQUE constraint).
    raw_line acts as the dedup key per user.
    """
    try:
        with get_db() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO audit_entries (user_id, severity, category, message, raw_line)
                VALUES (?, ?, ?, ?, ?)
                """,
                (user_id, severity, category, message, raw_line),
            )
            return conn.execute("SELECT changes()").fetchone()[0] > 0
    except Exception as e:
        logger.error(f"[DB_ERROR] Failed to insert audit entry: {e}")
        return False


def get_audit_entries(
    user_id: str,
    status: Optional[str] = None,
    category: Optional[str] = None,
    severity: Optional[str] = None,
    limit: int = 100,
) -> List[Dict]:
    """Fetch audit entries filtered by status/category/severity, ordered newest-first."""
    try:
        with get_db() as conn:
            clauses = ["user_id = ?"]
            params: list = [user_id]
            if status:
                clauses.append("status = ?")
                params.append(status)
            if category:
                clauses.append("category = ?")
                params.append(category)
            if severity:
                clauses.append("severity = ?")
                params.append(severity)
            where = " AND ".join(clauses)
            rows = conn.execute(
                f"SELECT * FROM audit_entries WHERE {where} ORDER BY created_at DESC LIMIT ?",  # nosec B608
                params + [limit],
            ).fetchall()
            return [dict(r) for r in rows]
    except Exception as e:
        logger.error(f"[DB_ERROR] Failed to get audit entries: {e}")
        return []


def update_audit_status(entry_id: int, new_status: str) -> bool:
    """Update the status of an audit entry. Returns True on success."""
    try:
        with get_db() as conn:
            conn.execute(
                "UPDATE audit_entries SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (new_status, entry_id),
            )
            return conn.execute("SELECT changes()").fetchone()[0] > 0
    except Exception as e:
        logger.error(f"[DB_ERROR] Failed to update audit status: {e}")
        return False


# ==========================================
# ⌚ GARMIN DAILY METRICS
# ==========================================
# Single source of truth for the garmin_daily_metrics schema. Ordered list of
# (column_name, sql_type) for every wellness metric column. upsert/get/migration
# all derive their column lists from this — adding a metric here is the only edit
# needed. Structural columns (id, user_id, date, raw_json, created_at) are fixed.
_GARMIN_METRIC_COLUMNS: list[tuple[str, str]] = [
    ("training_readiness_score", "INTEGER"),
    ("hrv_status", "TEXT"),
    ("hrv_weekly_avg", "REAL"),
    ("hrv_last_night", "REAL"),
    ("sleep_score", "INTEGER"),
    ("sleep_duration_sec", "INTEGER"),
    ("deep_sleep_sec", "INTEGER"),
    ("body_battery_morning", "INTEGER"),
    ("body_battery_evening", "INTEGER"),
    ("resting_hr", "INTEGER"),
    ("stress_avg", "INTEGER"),
    ("training_status", "TEXT"),
    ("daily_steps", "INTEGER"),
    ("spo2_avg", "REAL"),
    ("hrv_baseline_low", "REAL"),
    ("hrv_baseline_high", "REAL"),
    ("recovery_time_min", "INTEGER"),
    ("garmin_acwr", "REAL"),
    ("garmin_acute_load", "REAL"),
]
_GARMIN_METRIC_NAMES = [name for name, _ in _GARMIN_METRIC_COLUMNS]


def _ensure_garmin_schema(conn) -> None:
    """Create garmin_daily_metrics if absent and reconcile any missing metric column.

    Idempotent: ALTERs in only columns that don't yet exist, so adding a metric to
    _GARMIN_METRIC_COLUMNS auto-migrates live tables on next access.
    """
    metric_defs = ",\n                    ".join(
        f"{name} {sqltype}" for name, sqltype in _GARMIN_METRIC_COLUMNS
    )
    conn.execute(f"""
        CREATE TABLE IF NOT EXISTS garmin_daily_metrics (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            date TEXT NOT NULL,
            {metric_defs},
            raw_json TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(user_id, date)
        )
        """)
    existing = {r[1] for r in conn.execute("PRAGMA table_info(garmin_daily_metrics)")}
    # Reconcile metric columns plus the structural nullable columns. created_at uses
    # a plain type here (no CURRENT_TIMESTAMP default) because SQLite's ALTER ADD COLUMN
    # rejects non-constant defaults; INSERTs set created_at explicitly anyway.
    for name, sqltype in [
        *_GARMIN_METRIC_COLUMNS,
        ("raw_json", "TEXT"),
        ("created_at", "TIMESTAMP"),
    ]:
        if name not in existing:
            logger.info(f"[DATABASE] Migrating garmin_daily_metrics: adding {name}")
            conn.execute(
                f"ALTER TABLE garmin_daily_metrics ADD COLUMN {name} {sqltype}"
            )


def upsert_garmin_daily_metrics(user_id: str, date_str: str, metrics: dict) -> None:
    """Upsert Garmin daily wellness metrics for a given date.

    Raises on DB failure — callers (fetch_and_store) must observe failure rather
    than silently logging a success that never persisted.
    """
    import json as _json

    cols = ["user_id", "date", *_GARMIN_METRIC_NAMES, "raw_json"]
    placeholders = ",".join(["?"] * len(cols)) + ",CURRENT_TIMESTAMP"
    col_list = ",".join([*cols, "created_at"])
    # A later partial sync must not erase values already stored for the day.
    updates = ",".join(
        [f"{n}=COALESCE(excluded.{n},{n})" for n in _GARMIN_METRIC_NAMES]
        + ["raw_json=excluded.raw_json"]
    )
    values = [
        user_id,
        date_str,
        *[metrics.get(name) for name in _GARMIN_METRIC_NAMES],
        _json.dumps(metrics),
    ]

    with get_db() as conn:
        _ensure_garmin_schema(conn)
        conn.execute(
            f"""
            INSERT INTO garmin_daily_metrics ({col_list})
            VALUES ({placeholders})
            ON CONFLICT(user_id, date) DO UPDATE SET
                {updates},
                created_at=CURRENT_TIMESTAMP
            """,
            values,
        )


def get_garmin_daily_metrics(
    user_id: str, date_str: str, max_stale_days: int = 0
) -> Optional[dict]:
    """Retrieve Garmin daily metrics for a given date.

    If max_stale_days > 0, falls back to the most recent row within that many days back.
    Returns None if not found.
    """
    from datetime import date, timedelta

    select_cols = ",".join([*_GARMIN_METRIC_NAMES, "raw_json", "created_at"])
    try:
        with get_db() as conn:
            dates_to_try = [date_str]
            if max_stale_days > 0:
                base = date.fromisoformat(date_str)
                for d in range(1, max_stale_days + 1):
                    dates_to_try.append((base - timedelta(days=d)).isoformat())

            for d in dates_to_try:
                row = conn.execute(
                    f"SELECT {select_cols} FROM garmin_daily_metrics "
                    "WHERE user_id=? AND date=?",
                    (user_id, d),
                ).fetchone()
                if row:
                    return dict(row)
            return None
    except Exception as e:
        logger.error(f"[DB_ERROR] get_garmin_daily_metrics failed: {e}")
        return None


# ==========================================
# 📈 RUNALYZE DAILY LOAD (CTL/ATL/TSB, ACWR, HRV baseline)
# ==========================================
# Single source of truth for runalyze_daily_load, mirroring _GARMIN_METRIC_COLUMNS.
_RUNALYZE_METRIC_COLUMNS: list[tuple[str, str]] = [
    ("effective_vo2max", "REAL"),
    ("ctl", "REAL"),
    ("atl", "REAL"),
    ("tsb", "REAL"),
    ("acwr", "REAL"),
    ("marathon_shape", "REAL"),
    ("rest_days", "REAL"),
    ("monotony", "REAL"),
    ("training_strain", "REAL"),
    ("hrv_baseline", "REAL"),
    ("hrv_range_low", "REAL"),
    ("hrv_range_high", "REAL"),
    ("hrv_last", "REAL"),
    ("resting_hr", "INTEGER"),
    ("sleep_duration_min", "INTEGER"),
    ("sleep_quality", "INTEGER"),
    ("weight_kg", "REAL"),
]
_RUNALYZE_METRIC_NAMES = [name for name, _ in _RUNALYZE_METRIC_COLUMNS]


def _ensure_runalyze_schema(conn) -> None:
    """Create runalyze_daily_load if absent and add any missing metric column."""
    metric_defs = ",\n            ".join(
        f"{name} {sqltype}" for name, sqltype in _RUNALYZE_METRIC_COLUMNS
    )
    conn.execute(f"""
        CREATE TABLE IF NOT EXISTS runalyze_daily_load (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            date TEXT NOT NULL,
            {metric_defs},
            raw_json TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(user_id, date)
        )
        """)
    existing = {r[1] for r in conn.execute("PRAGMA table_info(runalyze_daily_load)")}
    for name, sqltype in _RUNALYZE_METRIC_COLUMNS:
        if name not in existing:
            logger.info(f"[DATABASE] Migrating runalyze_daily_load: adding {name}")
            conn.execute(f"ALTER TABLE runalyze_daily_load ADD COLUMN {name} {sqltype}")


def upsert_runalyze_daily_load(
    user_id: str, date_str: str, metrics: dict, *, sections: Optional[dict] = None
) -> None:
    """Upsert one Runalyze daily load row. Raises on DB failure."""
    names = [name for name in _RUNALYZE_METRIC_NAMES if name in metrics]
    cols = ["user_id", "date", *names, "raw_json"]
    placeholders = ",".join(["?"] * len(cols)) + ",CURRENT_TIMESTAMP"
    col_list = ",".join([*cols, "created_at"])
    assignments = [f"{name}=excluded.{name}" for name in names]
    values = [user_id, date_str, *[metrics[name] for name in names]]
    if sections is None:
        assignments.append("raw_json=excluded.raw_json")
        values.append(metrics.get("raw_json"))
    else:
        values.append(json.dumps(sections))
        pairs = ", ".join("?, json(?)" for _ in sections)
        assignments.append(f"raw_json=json_set(COALESCE(raw_json, '{{}}'), {pairs})")
        for key, payload in sections.items():
            values.extend([f"$.{key}", json.dumps(payload)])
    updates = ",".join(assignments)
    with get_db() as conn:
        _ensure_runalyze_schema(conn)
        conn.execute(
            f"""
            INSERT INTO runalyze_daily_load ({col_list})
            VALUES ({placeholders})
            ON CONFLICT(user_id, date) DO UPDATE SET
                {updates},
                created_at=CURRENT_TIMESTAMP
            """,
            values,
        )


def get_runalyze_daily_load(
    user_id: str, date_str: str, max_stale_days: int = 0
) -> Optional[dict]:
    """Return the Runalyze row for date_str (or latest within max_stale_days back)."""
    from datetime import date, timedelta

    select_cols = ",".join(["date", *_RUNALYZE_METRIC_NAMES, "raw_json", "created_at"])
    base = date.fromisoformat(date_str)
    candidates = [
        (base - timedelta(days=d)).isoformat() for d in range(max_stale_days + 1)
    ]
    try:
        with get_db() as conn:
            _ensure_runalyze_schema(conn)
            for d in candidates:
                row = conn.execute(
                    f"SELECT {select_cols} FROM runalyze_daily_load "
                    "WHERE user_id=? AND date=?",
                    (user_id, d),
                ).fetchone()
                if row:
                    return dict(row)
            return None
    except Exception as e:
        logger.error(f"[DB_ERROR] get_runalyze_daily_load failed: {e}")
        return None


# ==========================================
# 🏃 ATHLETE STATE (sick / healthy / injured)
# ==========================================
def get_athlete_state(user_id: str) -> str:
    """Return the latest athlete state for user_id. Defaults to 'healthy' if no record."""
    try:
        with get_db() as conn:
            row = conn.execute(
                "SELECT state FROM athlete_state WHERE user_id=? ORDER BY id DESC LIMIT 1",
                (user_id,),
            ).fetchone()
            return row["state"] if row else "healthy"
    except Exception as e:
        logger.error(f"[DB_ERROR] get_athlete_state failed: {e}")
        return "healthy"


def set_athlete_state(
    user_id: str, state: str, note: str = "", updated_by: str = "user"
) -> None:
    """Append a new athlete state row (append-only, latest via ORDER BY id DESC)."""
    try:
        with get_db() as conn:
            conn.execute(
                "INSERT INTO athlete_state (user_id, state, note, updated_at, updated_by) VALUES (?,?,?,CURRENT_TIMESTAMP,?)",
                (user_id, state, note, updated_by),
            )
    except Exception as e:
        logger.error(f"[DB_ERROR] set_athlete_state failed: {e}")


# ==========================================
# 📋 WEEKLY PLANS
# ==========================================
def upsert_weekly_plan(user_id: str, week_start_date: str, ai_output: str) -> int:
    """Insert or replace a weekly plan (status='accepted'). Returns the row ID (-1 on error)."""
    try:
        with get_db() as conn:
            conn.execute(_WEEKLY_PLANS_DDL)
            conn.execute(
                """
                INSERT INTO weekly_plans (user_id, week_start_date, status, ai_output)
                VALUES (?,?,'accepted',?)
                ON CONFLICT(user_id, week_start_date) DO UPDATE SET
                    status='accepted', ai_output=excluded.ai_output
                """,
                (user_id, week_start_date, ai_output),
            )
            row = conn.execute(
                "SELECT id FROM weekly_plans WHERE user_id=? AND week_start_date=?",
                (user_id, week_start_date),
            ).fetchone()
            return row[0] if row else -1
    except Exception as e:
        logger.error(f"[DB_ERROR] upsert_weekly_plan failed: {e}")
        return -1


def get_pending_weekly_plan(user_id: str, week_start_date: str) -> Optional[dict]:
    """Return the pending weekly plan row for the given week. None if not found."""
    try:
        with get_db() as conn:
            row = conn.execute(
                "SELECT id, user_id, week_start_date, status, ai_output FROM weekly_plans WHERE user_id=? AND week_start_date=? AND status='pending'",
                (user_id, week_start_date),
            ).fetchone()
            return dict(row) if row else None
    except Exception as e:
        logger.error(f"[DB_ERROR] get_pending_weekly_plan failed: {e}")
        return None


def update_weekly_plan_status(
    user_id: str, week_start_date: str, status: str, rejected_reason: str = ""
) -> None:
    """Update the status of the weekly plan (pending → accepted/rejected/expired)."""
    try:
        with get_db() as conn:
            conn.execute(
                "UPDATE weekly_plans SET status=?, rejected_reason=?, updated_at=CURRENT_TIMESTAMP WHERE user_id=? AND week_start_date=?",
                (status, rejected_reason, user_id, week_start_date),
            )
    except Exception as e:
        logger.error(f"[DB_ERROR] update_weekly_plan_status failed: {e}")


def has_active_plan_this_week(user_id: str, week_start_date: str = "") -> bool:
    """Return True if there is an accepted plan for the given week (defaults to current week Monday).

    Checks two sources:
    1. weekly_plans table (approval flow — AI proposes, user accepts)
    2. training_plans table (direct save via save_bulk_workout_plan)
    """
    if not week_start_date:
        from datetime import date, timedelta

        today = date.today()
        week_start_date = (today - timedelta(days=today.weekday())).strftime("%Y-%m-%d")

    from datetime import date as date_cls, timedelta

    week_end_date = (
        date_cls.fromisoformat(week_start_date) + timedelta(days=6)
    ).strftime("%Y-%m-%d")

    try:
        with get_db() as conn:
            row = conn.execute(
                "SELECT 1 FROM weekly_plans WHERE user_id=? AND week_start_date=? AND status='accepted' LIMIT 1",
                (user_id, week_start_date),
            ).fetchone()
            if row:
                return True

            # Also check training_plans populated directly via save_bulk_workout_plan
            row = conn.execute(
                "SELECT 1 FROM training_plans WHERE user_id=? AND date >= ? AND date <= ? LIMIT 1",
                (user_id, week_start_date, week_end_date),
            ).fetchone()
            return row is not None
    except Exception as e:
        logger.error(f"[DB_ERROR] has_active_plan_this_week failed: {e}")
        return False


# ==========================================
# ⚙️ SETUP SESSIONS (onboarding FSM)
# ==========================================
def get_setup_session(user_id: str) -> Optional[dict]:
    """Return the active setup session row for user_id. None if no session."""
    try:
        with get_db() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS setup_sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL UNIQUE,
                    step INTEGER NOT NULL DEFAULT 1,
                    data TEXT NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
                """)
            row = conn.execute(
                "SELECT id, user_id, step, data, status, updated_at FROM setup_sessions WHERE user_id=? AND status='active'",
                (user_id,),
            ).fetchone()
            return dict(row) if row else None
    except Exception as e:
        logger.error(f"[DB_ERROR] get_setup_session failed: {e}")
        return None


def upsert_setup_session(
    user_id: str, step: int, data: dict, status: str = "active"
) -> None:
    """Create or update the setup session for user_id."""
    import json as _json

    try:
        with get_db() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS setup_sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL UNIQUE,
                    step INTEGER NOT NULL DEFAULT 1,
                    data TEXT NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
                """)
            conn.execute(
                """
                INSERT INTO setup_sessions (user_id, step, data, status, created_at, updated_at)
                VALUES (?,?,?,?,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)
                ON CONFLICT(user_id) DO UPDATE SET
                    step=excluded.step, data=excluded.data, status=excluded.status,
                    updated_at=CURRENT_TIMESTAMP
                """,
                (user_id, step, _json.dumps(data), status),
            )
    except Exception as e:
        logger.error(f"[DB_ERROR] upsert_setup_session failed: {e}")


def complete_setup_session(user_id: str) -> None:
    """Mark setup session as completed."""
    try:
        with get_db() as conn:
            conn.execute(
                "UPDATE setup_sessions SET status='completed', updated_at=CURRENT_TIMESTAMP WHERE user_id=?",
                (user_id,),
            )
    except Exception as e:
        logger.error(f"[DB_ERROR] complete_setup_session failed: {e}")


def abandon_stale_setup_sessions(timeout_hours: int = 24) -> int:
    """Mark active sessions with no activity for > timeout_hours as abandoned. Returns count."""
    try:
        with get_db() as conn:
            result = conn.execute(
                """
                UPDATE setup_sessions SET status='abandoned', updated_at=CURRENT_TIMESTAMP
                WHERE status='active'
                  AND updated_at < datetime('now', ? || ' hours')
                """,
                (f"-{timeout_hours}",),
            )
            return result.rowcount
    except Exception as e:
        logger.error(f"[DB_ERROR] abandon_stale_setup_sessions failed: {e}")
        return 0


def get_audit_stats(user_id: str) -> Dict:
    """Return total count and breakdowns by severity and status for a user's audit entries."""
    try:
        with get_db() as conn:
            rows = conn.execute(
                """
                SELECT severity, status, COUNT(*) as cnt
                FROM audit_entries
                WHERE user_id = ?
                GROUP BY severity, status
                """,
                (user_id,),
            ).fetchall()
            by_severity: Dict = {}
            by_status: Dict = {}
            total = 0
            for row in rows:
                sev, st, cnt = row["severity"], row["status"], row["cnt"]
                by_severity[sev] = by_severity.get(sev, 0) + cnt
                by_status[st] = by_status.get(st, 0) + cnt
                total += cnt
            return {"total": total, "by_severity": by_severity, "by_status": by_status}
    except Exception as e:
        logger.error(f"[DB_ERROR] Failed to get audit stats: {e}")
        return {"total": 0, "by_severity": {}, "by_status": {}}
