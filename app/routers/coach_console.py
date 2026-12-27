"""Console tab "Huấn luyện": races, plan, athlete profile and the Garmin switch.

Races go through the same calendar functions as the chat tools, so the console and
Telegram always show one truth. Values measured by the watch are read-only here.
"""

from datetime import date, datetime, timedelta, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app.agents.coach.garmin_client import get_garmin_client, is_garmin_enabled
from app.agents.coach.garmin_plan import sync_garmin_plan
from app.agents.coach.garmin_topics import KEY_TYPES, format_recovery, zone_range
from app.agents.coach.goal_assessor import assess_goal, format_assessment
from app.agents.coach.setup_validators import validate_time
from app.core import plan_store
from app.core.admin_auth import verify_admin
from app.core.config import load_config, update_config
from app.core.database import get_garmin_daily_metrics, get_runalyze_daily_load
from app.core.form_merge import merge_form
from app.core.logging_conf import get_module_logger
from app.core.races import (
    add_race,
    build_race,
    drop_race,
    format_goal_time,
    has_upcoming_race,
    upcoming_races,
)
from app.core.timezone_utils import get_local_tz
from app.core.user_context import get_primary_user_id

logger = get_module_logger("admin")
router = APIRouter(prefix="/console/coach", dependencies=[Depends(verify_admin)])

_PLAN_DAYS = 14
_THRESHOLDS = (
    "lthr_bpm",
    "rftp_watts",
    "max_hr",
    "rest_hr",
    "gender",
    "threshold_pace_per_km",
)
_HABITS = ("training_days_per_week", "preferred_rest_days", "current_weekly_km")


class RaceForm(BaseModel):
    name: str = Field(default="", max_length=120)
    date: str
    distance_km: float
    goal_time: str = ""
    priority: Literal["A", "B", "C"] = "A"
    original_date: Optional[str] = None


class ProfileFields(BaseModel):
    """Editable profile. Zero means "not set" for the threshold values."""

    lthr_bpm: Optional[int] = Field(default=None, ge=0, le=220)
    rftp_watts: Optional[int] = Field(default=None, ge=0, le=600)
    max_hr: Optional[int] = Field(default=None, ge=120, le=230)
    rest_hr: Optional[int] = Field(default=None, ge=30, le=110)
    gender: Optional[Literal["male", "female"]] = None
    threshold_pace_per_km: Optional[int] = Field(default=None, ge=0, le=900)
    training_days_per_week: Optional[int] = Field(default=None, ge=1, le=7)
    preferred_rest_days: Optional[list[int]] = None
    current_weekly_km: Optional[float] = Field(default=None, ge=0, le=300)
    maintenance_goal: Optional[str] = Field(default=None, max_length=300)


class ProfileForm(BaseModel):
    loaded: ProfileFields
    submitted: ProfileFields


class GarminSwitch(BaseModel):
    enabled: bool


def _profile(config: dict) -> dict:
    setup = config.get("setup") or {}
    is_racing = has_upcoming_race(config, date.today())
    return {
        **{name: config.get(name) for name in _THRESHOLDS},
        **{name: setup.get(name) for name in _HABITS},
        "maintenance_goal": "" if is_racing else config.get("current_goal", ""),
    }


def _apply_profile(config: dict, changes: dict) -> dict:
    thresholds = {k: v for k, v in changes.items() if k in _THRESHOLDS}
    habits = {k: v for k, v in changes.items() if k in _HABITS}
    updated = {
        **config,
        **thresholds,
        "setup": {**(config.get("setup") or {}), **habits},
    }
    if "maintenance_goal" in changes and not has_upcoming_race(config, date.today()):
        updated["current_goal"] = changes["maintenance_goal"]
    return updated


def _local_time(utc_text: Optional[str]) -> Optional[str]:
    if not utc_text:
        return None
    moment = datetime.fromisoformat(utc_text).replace(tzinfo=timezone.utc)
    return moment.astimezone(get_local_tz()).strftime("%H:%M %d/%m/%Y")


def _build_state() -> dict:
    config = load_config()
    today = date.today()
    user_id = str(get_primary_user_id())
    metrics = get_garmin_daily_metrics(user_id, today.isoformat(), max_stale_days=3)
    plan = plan_store.get_effective_days(
        user_id,
        today.isoformat(),
        (today + timedelta(days=_PLAN_DAYS - 1)).isoformat(),
    )
    floors = config.get("garmin_hr_zone_floors")
    return {
        "races": [
            {
                **race,
                "goal_time": format_goal_time(race.get("target_time_min")),
                "days_left": (date.fromisoformat(race["date"]) - today).days,
                "is_target": race["date"] == config.get("race_date"),
            }
            for race in upcoming_races(config, today)
        ],
        "plan": [
            {
                "date": day["date"],
                "title": day["workout_title"],
                "detail": day["description"] or "",
                "is_rest": day["workout_type"] == "Rest",
                "is_key": day["workout_type"] in KEY_TYPES,
                "is_done": (day["status"] or "").lower() == "completed",
                "is_adjusted": bool(day["is_adjusted"]),
            }
            for day in plan
        ],
        "assessment": format_assessment(assess_goal(config, user_id)),
        "zones": [zone_range(floors, n) for n in range(1, 6)] if floors else [],
        "recovery": format_recovery(
            metrics, get_runalyze_daily_load(user_id, today.isoformat())
        ),
        "garmin": {
            "enabled": is_garmin_enabled(),
            "last_sync": _local_time((metrics or {}).get("created_at")),
        },
        "profile": _profile(config),
    }


@router.get("/state")
async def get_state() -> dict:
    return await run_in_threadpool(_build_state)


@router.put("/races")
async def put_race(form: RaceForm) -> dict:
    today = date.today()
    goal_minutes = None
    if form.goal_time.strip():
        ok, goal_minutes, error = validate_time(form.goal_time, form.distance_km)
        if not ok:
            raise HTTPException(422, error)
    try:
        race = build_race(
            form.name, form.date, form.distance_km, form.priority, goal_minutes, today
        )
    except ValueError as e:
        raise HTTPException(422, f"Chưa lưu: {e}.") from e

    taken = {r["date"] for r in upcoming_races(load_config(), today)}
    if race["date"] in taken and race["date"] != form.original_date:
        raise HTTPException(409, "Ngày này đã có một giải khác. Hãy sửa giải đó.")

    def apply(config: dict) -> dict:
        is_moved = form.original_date and form.original_date != race["date"]
        base = drop_race(config, form.original_date, today) if is_moved else config
        return add_race(base, race, today)

    update_config(apply)
    logger.info("[CONSOLE] Race saved for %s", race["date"])
    return await run_in_threadpool(_build_state)


@router.delete("/races/{race_date}")
async def delete_race(race_date: str) -> dict:
    today = date.today()
    if race_date not in {r["date"] for r in upcoming_races(load_config(), today)}:
        raise HTTPException(404, "Không tìm thấy giải này. Hãy tải lại trang.")
    update_config(lambda config: drop_race(config, race_date, today))
    logger.info("[CONSOLE] Race removed for %s", race_date)
    return await run_in_threadpool(_build_state)


@router.put("/profile")
async def put_profile(form: ProfileForm) -> dict:
    rest_days = form.submitted.preferred_rest_days or []
    if any(not 0 <= day <= 6 for day in rest_days):
        raise HTTPException(422, "Ngày nghỉ không hợp lệ")
    submitted = form.submitted.model_dump(exclude_unset=True)
    loaded = form.loaded.model_dump()
    conflicts: list[str] = []

    def apply(config: dict) -> dict:
        result = merge_form(loaded, submitted, _profile(config))
        conflicts.extend(result.conflicts)
        return _apply_profile(config, result.changes)

    update_config(apply)
    return {**await run_in_threadpool(_build_state), "conflicts": conflicts}


@router.put("/garmin")
async def put_garmin_switch(form: GarminSwitch) -> dict:
    update_config(
        lambda config: {
            **config,
            "garmin": {**(config.get("garmin") or {}), "enabled": form.enabled},
        }
    )
    logger.info("[CONSOLE] Garmin sync enabled=%s", form.enabled)
    return await run_in_threadpool(_build_state)


def _sync_now() -> None:
    user_id = str(get_primary_user_id())
    client = get_garmin_client()
    if not client.fetch_and_store_daily_metrics(user_id):
        raise RuntimeError("wellness sync failed")
    sync_garmin_plan(user_id, client)


@router.post("/garmin/sync")
async def sync_garmin() -> dict:
    if not is_garmin_enabled():
        raise HTTPException(409, "Đồng bộ Garmin đang tắt.")
    try:
        await run_in_threadpool(_sync_now)
    except Exception as e:
        logger.error("[CONSOLE] Garmin sync failed: %s", e)
        raise HTTPException(
            502, "Chưa đọc được Garmin. Coach đang dùng dữ liệu đã lưu."
        ) from e
    return await run_in_threadpool(_build_state)
