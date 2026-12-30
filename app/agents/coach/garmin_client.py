import concurrent.futures
import json
import os
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

from app.agents.coach import garmin_topics as topics
from app.core.logging_conf import get_module_logger
from app.core.database import upsert_garmin_daily_metrics, get_garmin_daily_metrics
from app.core.config import load_config
from app.core.secrets import decrypt_garmin_credentials

logger = get_module_logger("garmin_client")

# Repo root: garmin_client.py is at app/agents/coach/, so four parents up.
# Must match app/core/database.py and app/core/secrets.py so all runtime state
# lives under a single data/ directory (not a split app/data/).
_BASE_DIR = Path(__file__).resolve().parent.parent.parent.parent
_TOKEN_FILE = _BASE_DIR / "data" / "garmin_tokens.json"
_CIRCUIT_STATE_FILE = _BASE_DIR / "data" / "garmin_circuit.json"

_OAUTH_TOKEN_FILE = _BASE_DIR / "data" / "garmin_oauth_token.json"

_CIRCUIT_FAILURE_THRESHOLD = 3
_CIRCUIT_COOLDOWN_HOURS = 6

_DAILY_TOPIC_COUNT = 9
# Everything the coach may call. Nothing here changes the athlete's Garmin account.
_READ_METHODS = frozenset(
    {
        "get_training_plans",
        "get_scheduled_workouts",
        "get_workout_by_id",
        "get_race_predictions",
    }
)
# Fields a worn watch fills every day; several empty days mean the payload changed.
_EXPECTED_DAILY = ("sleep_score", "hrv_last_night", "training_status", "garmin_acwr")
_SILENT_DAYS = 3


def save_oauth_token(token_json: str) -> None:
    """Persist OAuth token exported from garminconnect (client.dumps())."""
    _OAUTH_TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    _OAUTH_TOKEN_FILE.touch(mode=0o600, exist_ok=True)
    _OAUTH_TOKEN_FILE.chmod(0o600)
    _OAUTH_TOKEN_FILE.write_text(token_json)
    logger.info("[GARMIN] OAuth token saved")


def load_oauth_token() -> Optional[str]:
    if _OAUTH_TOKEN_FILE.exists():
        return _OAUTH_TOKEN_FILE.read_text().strip()
    return None


def has_oauth_token() -> bool:
    return _OAUTH_TOKEN_FILE.exists() and _OAUTH_TOKEN_FILE.stat().st_size > 10


def _load_circuit_state() -> dict:
    if _CIRCUIT_STATE_FILE.exists():
        try:
            return json.loads(_CIRCUIT_STATE_FILE.read_text())
        except Exception:
            pass
    return {"failures": 0, "open_until": None}


def _save_circuit_state(state: dict) -> None:
    _CIRCUIT_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    _CIRCUIT_STATE_FILE.write_text(json.dumps(state, default=str))


def _is_circuit_open() -> bool:
    state = _load_circuit_state()
    if state.get("open_until"):
        try:
            open_until = datetime.fromisoformat(state["open_until"])
            if datetime.utcnow() < open_until:
                return True
            # cooldown expired — reset
            _save_circuit_state({"failures": 0, "open_until": None})
        except ValueError:
            pass
    return False


def _record_failure() -> bool:
    """Record a failure. Returns True if circuit just opened."""
    state = _load_circuit_state()
    state["failures"] = state.get("failures", 0) + 1
    if state["failures"] >= _CIRCUIT_FAILURE_THRESHOLD:
        open_until = datetime.utcnow() + timedelta(hours=_CIRCUIT_COOLDOWN_HOURS)
        state["open_until"] = open_until.isoformat()
        _save_circuit_state(state)
        logger.warning(f"[GARMIN] Circuit breaker OPEN until {open_until.isoformat()}")
        return True
    _save_circuit_state(state)
    return False


def is_garmin_enabled() -> bool:
    """The athlete's switch for Garmin sync. On unless they turned it off."""
    return bool((load_config().get("garmin") or {}).get("enabled", True))


def _reset_circuit() -> None:
    _save_circuit_state({"failures": 0, "open_until": None})


class GarminClient:
    """
    Thin wrapper around garminconnect for authenticated Garmin Connect access.
    Handles token persistence, MFA, circuit breaker, and 3-day fallback.
    """

    def __init__(self) -> None:
        self._client = None
        # Priority: encrypted secrets file → env vars
        creds = decrypt_garmin_credentials()
        if creds:
            self._email, self._password = creds
        else:
            self._email = os.environ.get("GARMIN_EMAIL", "")
            self._password = os.environ.get("GARMIN_PASSWORD", "")

    def _get_client(self):
        """Lazy-initialize the garminconnect client, reusing saved tokens."""
        if self._client is not None:
            return self._client

        try:
            from garminconnect import Garmin
        except ImportError:
            logger.error(
                "[GARMIN] garminconnect package not installed. Run: pip install garminconnect"
            )
            raise

        # Priority 1: OAuth token (works from any IP — no SSO needed)
        if has_oauth_token():
            token_str = load_oauth_token()
            try:
                client = Garmin(self._email or "", self._password or "")
                client.login(tokenstore=token_str)
                self._client = client
                logger.info("[GARMIN] Session restored from OAuth token (no SSO)")
                return client
            except Exception as e:
                logger.warning(
                    f"[GARMIN] OAuth token restore failed ({e}), trying other methods"
                )

        client = Garmin(self._email, self._password)

        # Priority 2: Legacy session tokens
        if _TOKEN_FILE.exists():
            try:
                token_data = json.loads(_TOKEN_FILE.read_text())
                client.set_tokens(**token_data)
                client.login()
                self._client = client
                logger.info("[GARMIN] Resumed session from saved tokens")
                return client
            except Exception as e:
                logger.warning(
                    f"[GARMIN] Token resume failed ({e}), falling back to full login"
                )

        # Priority 3: Full SSO login (may fail from server IPs due to Garmin blocking)
        client.login()
        self._save_tokens(client)
        self._client = client
        logger.info("[GARMIN] Full login succeeded, tokens saved")
        return client

    def _save_tokens(self, client) -> None:
        # Use garth's dumps() to persist the OAuth session so future logins skip SSO.
        # The token is saved to _OAUTH_TOKEN_FILE (same format as the upload-token path).
        try:
            token_json = client.client.dumps()
            save_oauth_token(token_json)
            logger.info("[GARMIN] OAuth session persisted after SSO login")
        except Exception as e:
            logger.warning(f"[GARMIN] Could not persist OAuth token after SSO: {e}")

    def fetch_and_store_daily_metrics(
        self, user_id: str, target_date: Optional[date] = None
    ) -> bool:
        """
        Fetch daily wellness metrics from Garmin Connect and store in DB.
        Returns True on success, False on failure.
        """
        if not is_garmin_enabled():
            logger.info("[GARMIN] Sync is turned off, skipping")
            return False
        if _is_circuit_open():
            logger.info("[GARMIN] Circuit open — skipping sync, using cached values")
            return False

        if not self._email or not self._password:
            logger.error(
                "[GARMIN] Credentials not configured — set GARMIN_EMAIL and GARMIN_PASSWORD "
                "env vars or store encrypted credentials via admin UI. Sync skipped."
            )
            return False

        if target_date is None:
            target_date = date.today()
        date_str = target_date.strftime("%Y-%m-%d")

        try:
            client = self._get_client()
            metrics = self._collect_metrics(client, target_date)
            upsert_garmin_daily_metrics(user_id, date_str, metrics)

            # Verify the row actually persisted — never report a sync that didn't store.
            stored = get_garmin_daily_metrics(user_id, date_str)
            if not stored:
                raise RuntimeError("metrics upsert did not persist (read-back empty)")

            _reset_circuit()
            self._report_silent_fields(user_id, target_date)
            logger.info(
                f"[GARMIN] Synced metrics for {user_id}/{date_str}: "
                f"readiness={metrics.get('training_readiness_score')} "
                f"fields={sum(1 for v in metrics.values() if v is not None)}"
            )
            return True

        except Exception as e:
            self._client = None  # log in again next time
            just_opened = _record_failure()
            logger.error(f"[GARMIN] Sync failed for {user_id}/{date_str}: {e}")
            if just_opened:
                self._notify_circuit_open(user_id)
            return False

    def _report_silent_fields(self, user_id: str, day: date) -> None:
        rows = [
            get_garmin_daily_metrics(user_id, (day - timedelta(days=i)).isoformat())
            for i in range(_SILENT_DAYS)
        ]
        if not all(rows):
            return
        silent = [f for f in _EXPECTED_DAILY if all(r.get(f) is None for r in rows)]
        if silent:
            logger.error(f"[GARMIN] No value for {_SILENT_DAYS} days: {silent}")

    def read(self, method: str, *args):
        """Call one allowlisted read-only Garmin method. Errors propagate."""
        if method not in _READ_METHODS:
            raise PermissionError(f"Garmin method not allowed: {method}")
        self._ensure_available()
        return getattr(self._get_client(), method)(*args)

    @staticmethod
    def _ensure_available() -> None:
        if not is_garmin_enabled():
            raise RuntimeError("Garmin sync is turned off")
        if _is_circuit_open():
            raise RuntimeError("Garmin circuit breaker is open")

    def read_heart_rate_zones(self) -> list:
        """Zones configured on the athlete's watch. Read-only."""
        self._ensure_available()
        return self._get_client().connectapi("/biometric-service/heartRateZones")

    def _collect_metrics(self, client, target_date: date) -> dict:
        """Read each wellness topic. One failing topic is logged, not hidden."""
        day = target_date.strftime("%Y-%m-%d")
        metrics: dict = {}
        failed = []
        for method, args, normalize in (
            ("get_morning_training_readiness", (day,), topics.readiness_metrics),
            ("get_hrv_data", (day,), topics.hrv_metrics),
            ("get_sleep_data", (day,), topics.sleep_metrics),
            ("get_body_battery", (day, day), topics.body_battery_metrics),
            ("get_heart_rates", (day,), topics.heart_rate_metrics),
            ("get_stress_data", (day,), topics.stress_metrics),
            ("get_steps_data", (day,), topics.steps_metrics),
            ("get_spo2_data", (day,), topics.spo2_metrics),
            ("get_training_status", (day,), topics.training_status_metrics),
        ):
            try:
                metrics.update(normalize(getattr(client, method)(*args)))
            except Exception as e:
                failed.append(method)
                logger.warning(f"[GARMIN] {method} failed: {type(e).__name__}: {e}")
        if len(failed) == _DAILY_TOPIC_COUNT:
            raise RuntimeError("every Garmin wellness topic failed")
        return metrics

    def get_daily_metrics(
        self, user_id: str, target_date: Optional[date] = None
    ) -> Optional[dict]:
        """
        Return cached Garmin metrics for user/date (up to 3-day fallback).
        Does NOT trigger a live sync — use fetch_and_store_daily_metrics() for that.
        """
        if target_date is None:
            target_date = date.today()
        return get_garmin_daily_metrics(
            user_id, target_date.strftime("%Y-%m-%d"), max_stale_days=3
        )

    def fetch_gear_stats(self, user_id: str) -> list[dict]:
        """Fetch gear (shoe) list with total mileage from Garmin."""
        if _is_circuit_open():
            return []
        try:
            client = self._get_client()
            gear_list = client.get_gear(user_id) or []
            result = []
            for item in gear_list:
                gear_id = item.get("gearPk") or item.get("uuid")
                if gear_id:
                    try:
                        stats = client.get_gear_stats(gear_id)
                        total_km = (stats.get("totalDistance") or 0) / 1000
                    except Exception:
                        total_km = 0
                    result.append(
                        {
                            "name": item.get("displayName", "Unknown"),
                            "total_km": round(total_km, 1),
                            "gear_id": gear_id,
                        }
                    )
            return result
        except Exception as e:
            _record_failure()
            logger.error(f"[GARMIN] Failed to fetch gear stats: {e}")
            return []

    def test_connection(self, timeout_sec: int = 30) -> tuple[bool, str]:
        """Test Garmin connection with hard timeout. Uses OAuth token fast path if available."""
        # Fast path: OAuth token exists — verify without SSO
        if has_oauth_token():
            logger.info("[GARMIN] test_connection — using OAuth token fast path")
            timeout_sec = min(timeout_sec, 15)  # token path is fast; cap at 15s

        if not has_oauth_token() and not self._email:
            return (
                False,
                "Chưa có OAuth token hoặc credentials. Tải token từ script local.",
            )

        logger.info(
            f"[GARMIN] test_connection start — has_token={has_oauth_token()} email={self._email[:3] if self._email else '(none)'}*** timeout={timeout_sec}s"
        )

        def _do_connect() -> str:
            client = self._get_client()
            name = client.get_full_name()
            return name or "OK"

        executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        future = executor.submit(_do_connect)
        executor.shutdown(wait=False)  # don't block on thread after timeout
        try:
            name = future.result(timeout=timeout_sec)
            logger.info(f"[GARMIN] test_connection success — user={name}")
            return True, ""
        except concurrent.futures.TimeoutError:
            logger.warning(
                f"[GARMIN] test_connection timed out after {timeout_sec}s — Garmin is blocking server IP"
            )
            return (
                False,
                f"Kết nối timeout sau {timeout_sec}s — Garmin đang giới hạn server IP. Dùng env vars GARMIN_EMAIL/GARMIN_PASSWORD hoặc thử lại sau.",
            )
        except Exception as e:
            logger.error(f"[GARMIN] test_connection failed: {e}")
            return False, str(e)

    def clear_tokens(self) -> None:
        """Delete all saved tokens, forcing full re-login on next use."""
        if _TOKEN_FILE.exists():
            _TOKEN_FILE.unlink()
        if _OAUTH_TOKEN_FILE.exists():
            _OAUTH_TOKEN_FILE.unlink()
        self._client = None
        logger.info("[GARMIN] All tokens cleared")

    def _notify_circuit_open(self, user_id: str) -> None:
        """Send one Telegram alert when circuit breaker opens."""
        try:
            from app.core.notification import send_telegram_msg
            from app.core.user_context import get_primary_user_id

            chat_id = get_primary_user_id()
            send_telegram_msg(
                chat_id,
                "⚠️ Garmin Connect tạm thời không kết nối được (3 lần thất bại liên tiếp).\n"
                f"Mình dùng dữ liệu đã lưu và Runalyze, thử lại sau {_CIRCUIT_COOLDOWN_HOURS} giờ. Anh không cần làm gì.",
            )
        except Exception:
            pass


_garmin_client_instance: Optional[GarminClient] = None


def get_garmin_client() -> GarminClient:
    """Singleton accessor for GarminClient."""
    global _garmin_client_instance
    if _garmin_client_instance is None:
        _garmin_client_instance = GarminClient()
    return _garmin_client_instance


def _sync_plan_line(user_id: str) -> str:
    from app.agents.coach.garmin_plan import sync_garmin_plan

    try:
        result = sync_garmin_plan(user_id)
    except Exception as e:
        logger.error(f"[GARMIN] Plan sync failed: {e}")
        return "• Giáo án: chưa đọc được, đang dùng bản đã lưu"
    if not result["plan"]:
        return "• Giáo án: Garmin chưa có giáo án đang chạy"
    return f"• Giáo án: <b>{result['workouts']}</b> bài sắp tới"


def execute_garmin_sync(chat_id: str) -> None:
    """Manual Garmin sync triggered by /garmin Telegram command. Sends result back to chat."""
    global _garmin_client_instance
    from datetime import date

    from app.core.notification import send_telegram_msg
    from app.core.user_context import get_primary_user_id

    if not is_garmin_enabled():
        send_telegram_msg(
            chat_id, "Đồng bộ Garmin đang tắt. Bật lại ở Console, tab Huấn luyện."
        )
        return

    # Reset singleton so fresh credentials are read from disk (credentials may have been
    # saved after the singleton was first created at startup).
    _garmin_client_instance = None

    user_id = str(get_primary_user_id())
    garmin = get_garmin_client()
    success = garmin.fetch_and_store_daily_metrics(user_id)

    if not success:
        if _is_circuit_open():
            send_telegram_msg(
                chat_id,
                "⚠️ Garmin sync bị bỏ qua — circuit breaker đang mở (quá nhiều lỗi liên tiếp). Thử lại sau vài giờ.",
            )
        else:
            send_telegram_msg(
                chat_id,
                "❌ Garmin sync thất bại. Kiểm tra kết nối hoặc thông tin đăng nhập tại Console.",
            )
        return

    plan_line = _sync_plan_line(user_id)
    metrics = garmin.get_daily_metrics(user_id, date.today()) or {}
    readiness = metrics.get("training_readiness_score") or "—"
    sleep_score = metrics.get("sleep_score") or "—"
    hrv = metrics.get("hrv_last_night") or "—"
    body_battery = metrics.get("body_battery_morning") or "—"
    resting_hr = metrics.get("resting_hr") or "—"

    send_telegram_msg(
        chat_id,
        f"✅ <b>Garmin sync thành công!</b>\n\n"
        f"📊 Dữ liệu hôm nay:\n"
        f"• Training Readiness: <b>{readiness}</b>\n"
        f"• Sleep Score: <b>{sleep_score}</b>\n"
        f"• HRV đêm qua: <b>{hrv}</b> ms\n"
        f"• Body Battery sáng: <b>{body_battery}</b>\n"
        f"• Resting HR: <b>{resting_hr}</b> bpm\n{plan_line}",
    )
