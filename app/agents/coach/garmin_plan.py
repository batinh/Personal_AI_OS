"""Bring the athlete's Garmin training plan into the coach's calendar."""

from datetime import date, timedelta
from statistics import median
from typing import Optional

from app.agents.coach.garmin_client import GarminClient, get_garmin_client
from app.agents.coach.garmin_topics import (
    KEY_TYPES,
    add_zone_ranges,
    normalize_workout,
    running_zone_floors,
)
from app.core import plan_store
from app.core.config import load_config, update_config
from app.core.database import get_db, upsert_weekly_target
from app.core.logging_conf import get_module_logger
from app.core.races import DEFAULT_RACE_NAME, add_race, upcoming_races

logger = get_module_logger("garmin_plan")

_RACE_KM = {"half": 21.1, "full": 42.2}
_DEFAULT_PACE = 6.25
_SLOWEST_RUN_PACE = 9.0
_WEEKDAYS = ("T2", "T3", "T4", "T5", "T6", "T7", "CN")


def choose_active_plan(
    plans: list[dict], today: date, race_date: str
) -> Optional[dict]:
    """The plan still running, preferring the one that ends on race day."""
    running = [p for p in plans if (p.get("endDate") or "")[:10] >= today.isoformat()]
    on_race = [p for p in running if p["endDate"][:10] == race_date]
    return max(
        on_race or running, key=lambda p: p.get("createDate") or "", default=None
    )


def _recent_pace(user_id: str, today: date) -> float:
    """Median minutes per km of the last four weeks, ignoring walks and hikes."""
    since = (today - timedelta(days=28)).isoformat()
    with get_db() as conn:
        rows = conn.execute(
            """SELECT moving_time_min / distance_km AS pace FROM run_activities
               WHERE user_id=? AND start_date >= ? AND distance_km > 3""",
            (user_id, since),
        ).fetchall()
    paces = [r["pace"] for r in rows if r["pace"] and r["pace"] <= _SLOWEST_RUN_PACE]
    return median(paces) if paces else _DEFAULT_PACE


def _estimate_km(item: dict, pace: float) -> Optional[float]:
    if item["workout_type"] == "Race":
        return _RACE_KM["half" if "half" in item["title"].lower() else "full"]
    return round(item["duration_min"] / pace, 1) if item["duration_min"] else None


def build_base_day(
    items: list[dict], pace: float, zone_floors: Optional[list[int]] = None
) -> dict:
    """Effective-day content for what Garmin schedules on one date."""
    if not items:
        return {
            "workout_title": "Nghỉ",
            "description": "Ngày nghỉ trong giáo án Garmin.",
            "workout_type": "Rest",
            "target_distance_km": 0.0,
        }
    main = next((i for i in items if i["workout_type"] in KEY_TYPES), items[0])
    km = round(sum(_estimate_km(i, pace) or 0 for i in items), 1)
    notes = [
        add_zone_ranges(i["structure"], zone_floors) for i in items if i["structure"]
    ]
    if main["workout_type"] in KEY_TYPES:
        notes.append("Bài khóa của tuần")
    if main["workout_type"] != "Race" and km:
        notes.append(f"Ước tính khoảng {km:g} km theo pace gần đây")
    notes.append("Nguồn: giáo án Garmin")
    return {
        "workout_title": " + ".join(i["title"] for i in items),
        "description": ". ".join(notes) + ".",
        "workout_type": main["workout_type"],
        "target_distance_km": km or None,
        "target_duration_min": sum(i["duration_min"] or 0 for i in items) or None,
    }


def _months(start: date, end: date) -> list[tuple[int, int]]:
    first = start.year * 12 + start.month - 1
    last = end.year * 12 + end.month - 1
    return [(m // 12, m % 12 + 1) for m in range(first, last + 1)]


def _calendar_items(client: GarminClient, start: date, end: date) -> list[dict]:
    seen: dict = {}
    for year, month in _months(start, end):
        page = client.read("get_scheduled_workouts", year, month) or {}
        for item in page.get("calendarItems") or []:
            if start.isoformat() <= (item.get("date") or "") <= end.isoformat():
                seen[(item.get("itemType"), item.get("id"), item["date"])] = item
    return list(seen.values())


def _load_items(
    client: GarminClient, user_id: str, calendar: list[dict], plan_id: int
) -> list[dict]:
    """Scheduled workouts of the active plan plus ones the athlete scheduled alone."""
    dates = [c["date"] for c in calendar]
    known = (
        {
            i["garmin_workout_id"]: i
            for i in plan_store.get_base_items(user_id, min(dates), max(dates))
        }
        if dates
        else {}
    )
    items = []
    for entry in calendar:
        if entry.get("itemType") != "workout" or not entry.get("workoutId"):
            continue
        if entry.get("trainingPlanId") not in (None, plan_id):
            continue
        workout_id = entry["workoutId"]
        cached = known.get(workout_id)
        content = (
            {
                k: cached[k]
                for k in ("title", "workout_type", "structure", "duration_min")
            }
            if cached
            else normalize_workout(
                entry["title"], client.read("get_workout_by_id", workout_id)
            )
        )
        items.append(
            {
                **content,
                "date": entry["date"],
                "garmin_workout_id": workout_id,
                "garmin_plan_id": entry.get("trainingPlanId"),
            }
        )
    return items


def _name_target_race(calendar: list[dict], today: date) -> None:
    """Give the saved race its real name when Garmin has an event on the same day."""
    events = {
        e["date"]: e["title"]
        for e in calendar
        if e.get("itemType") == "event" and e.get("isRace") and e.get("title")
    }
    for race in upcoming_races(load_config(), today):
        name = events.get(race["date"])
        if name and race["name"].startswith(DEFAULT_RACE_NAME):
            named = {**race, "name": name}
            update_config(lambda config, r=named: add_race(config, r, today))
            logger.info("[GARMIN] Race on %s named from the calendar", race["date"])


def _sync_zones(client: GarminClient) -> None:
    """Coach by the zones on the watch, since the plan's targets are set in them."""
    try:
        floors = running_zone_floors(client.read_heart_rate_zones())
    except Exception as e:
        logger.warning(f"[GARMIN] Heart rate zones not read: {type(e).__name__}: {e}")
        return
    if floors and floors != load_config().get("garmin_hr_zone_floors"):
        update_config(lambda config: {**config, "garmin_hr_zone_floors": floors})
        logger.info(f"[GARMIN] Heart rate zones updated: {floors}")


def refresh_weekly_targets(user_id: str, start: date, end: date) -> None:
    """Keep weekly targets equal to what was run plus what is still planned."""
    today = date.today().isoformat()
    monday = start - timedelta(days=start.weekday())
    while monday <= end:
        week_end = (monday + timedelta(days=6)).isoformat()
        with get_db() as conn:
            row = conn.execute(
                """SELECT
                     (SELECT COALESCE(SUM(distance_km),0) FROM run_activities
                      WHERE user_id=:u AND substr(start_date,1,10) BETWEEN :a AND :b) +
                     (SELECT COALESCE(SUM(target_distance_km),0) FROM training_plans
                      WHERE user_id=:u AND date BETWEEN :a AND :b AND date >= :t
                      AND lower(COALESCE(status,'')) != 'completed') AS km""",
                {"u": user_id, "a": monday.isoformat(), "b": week_end, "t": today},
            ).fetchone()
        km = round(row["km"], 1)
        upsert_weekly_target(
            user_id,
            monday.isoformat(),
            standard_target_km=km,
            actual_target_km=km,
            ai_reasoning="Đã chạy + phần còn lại của lịch (km ước tính từ thời lượng)",
        )
        monday += timedelta(days=7)


def sync_garmin_plan(user_id: str, client: Optional[GarminClient] = None) -> dict:
    """Refresh the calendar from Garmin. Returns what was found and changed.

    Raises when Garmin cannot be read, leaving the stored calendar as it was.
    """
    client = client or get_garmin_client()
    today = date.today()
    found = client.read("get_training_plans") or {}
    race_date = str(load_config().get("race_date") or "")
    plan = choose_active_plan(found.get("trainingPlanList") or [], today, race_date)
    if plan is None:
        logger.info("[GARMIN] No active training plan")
        return {"plan": None, "workouts": 0, "updated": []}

    end = date.fromisoformat(plan["endDate"][:10])
    calendar = _calendar_items(client, today, end)
    items = _load_items(client, user_id, calendar, plan["trainingPlanId"])
    if not items:
        raise RuntimeError("active Garmin plan has no scheduled workouts")

    _sync_zones(client)
    updated = _save(user_id, today, end, items)
    _name_target_race(calendar, today)
    logger.info(
        f"[GARMIN] Plan synced: {len(items)} workouts to {end}, {len(updated)} days updated"
    )
    return {"plan": plan.get("name"), "workouts": len(items), "updated": updated}


def _save(
    user_id: str, start: date, end: date, items: list[dict], restore: bool = False
) -> list[str]:
    pace = _recent_pace(user_id, date.today())
    floors = load_config().get("garmin_hr_zone_floors")
    days = {
        day: build_base_day([i for i in items if i["date"] == day], pace, floors)
        for day in plan_store.list_days(start, end)
    }
    updated = plan_store.save_base_plan(
        user_id, start.isoformat(), end.isoformat(), items, days, restore=restore
    )
    refresh_weekly_targets(user_id, start, end)
    return updated


def restore_original(user_id: str, start: date, end: date) -> list[str]:
    """Drop adjustments in the range and return to the stored Garmin plan."""
    items = plan_store.get_base_items(user_id, start.isoformat(), end.isoformat())
    if not items:
        raise ValueError("Không có giáo án Garmin trong khoảng này")
    return _save(user_id, start, end, items, restore=True)


def format_days(days: list[dict]) -> str:
    """Vietnamese Telegram text for a run of effective days."""
    lines = []
    for day in days:
        when = date.fromisoformat(day["date"])
        mark = " ✏️" if day.get("is_adjusted") else ""
        head = f"<b>{_WEEKDAYS[when.weekday()]} {when:%d/%m}</b>: {day['workout_title']}{mark}"
        detail = (day.get("description") or "").replace("Nguồn: giáo án Garmin.", "")
        is_rest = day.get("workout_type") == "Rest"
        lines.append(head if is_rest or not detail else f"{head}\n   {detail.strip()}")
    return "\n".join(lines)


def format_week_overview(user_id: str, monday: date) -> str:
    sunday = monday + timedelta(days=6)
    days = plan_store.get_effective_days(
        user_id, monday.isoformat(), sunday.isoformat()
    )
    return (
        f"🗓 <b>Tuần {monday:%d/%m}–{sunday:%d/%m} theo giáo án Garmin</b>\n\n"
        f"{format_days(days)}\n\n"
        "Tuần này anh vướng ngày nào, hay thấy mệt chỗ nào, cứ nhắn để mình chỉnh."
    )
