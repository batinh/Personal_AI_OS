"""Chat tools that let the athlete change races and reshape the training week."""

import html
from datetime import date, timedelta

from app.agents.coach.flows.weekly_plan_generation import (
    format_plan_preview,
    generate_weekly_plan,
)
from app.agents.coach.receipts import record_receipt
from app.core.config import load_config, update_config
from app.core.logging_conf import get_module_logger
from app.core.races import (
    PRIORITIES,
    add_race,
    describe_race,
    drop_race,
    format_countdown,
    parse_race_date,
    upcoming_races,
)
from app.core.user_context import get_primary_user_id

logger = get_module_logger("coach")

MIN_RACE_KM = 1.0
MAX_RACE_KM = 200.0
KEEP_GOAL_TIME = -1


def save_race(
    name: str,
    race_date: str,
    distance_km: float,
    priority: str = "A",
    target_time_min: int = KEEP_GOAL_TIME,
) -> str:
    """
    [TOOL] Save a race to the athlete's calendar, or update the race on the same date.
    Use whenever the athlete mentions a race they will run, changes its details, or
    changes the goal time. Call once per race. This is the ONLY way a race is saved.
    race_date: YYYY-MM-DD. If the athlete gives no year, use the next future occurrence.
    distance_km: 42.2 for FM, 21.1 for HM.
    priority: "A" for the main goal race, "B" or "C" for tune-up races.
    name: event name only, without the distance.
    target_time_min: goal finish time in minutes. 0 clears it when the athlete says they
    have no goal time yet. -1 keeps whatever is saved when they did not mention time.
    Never invent a goal time. To move a race, save the new date, then remove the old one.
    """
    today = date.today()
    race_day = parse_race_date(race_date)
    if race_day is None:
        return "❌ Chưa lưu: ngày giải phải có dạng YYYY-MM-DD."
    if race_day < today:
        return f"❌ Chưa lưu: {race_date} đã qua. Hỏi lại VĐV năm thi đấu."
    if not MIN_RACE_KM <= float(distance_km) <= MAX_RACE_KM:
        return "❌ Chưa lưu: cự ly phải từ 1 đến 200 km."
    if priority.upper() not in PRIORITIES:
        return "❌ Chưa lưu: mức ưu tiên phải là A, B hoặc C."

    previous = next(
        (
            r
            for r in upcoming_races(load_config(), today)
            if r["date"] == race_day.isoformat()
        ),
        {},
    )
    goal_time = (
        previous.get("target_time_min")
        if target_time_min < 0
        else int(target_time_min) or None
    )
    race = {
        "name": name.strip() or "Giải chạy",
        "date": race_day.isoformat(),
        "distance_km": float(distance_km),
        "target_time_min": goal_time,
        "priority": priority.upper(),
    }
    saved = update_config(lambda config: add_race(config, race, today))
    record_receipt(html.escape(describe_race(race)))
    logger.info("[TOOL-USE] Race saved for %s", race["date"])
    return f"✅ Đã lưu. Lịch giải hiện tại: {format_countdown(saved, today)}"


def remove_race(race_date: str) -> str:
    """
    [TOOL] Remove the race on race_date (YYYY-MM-DD) from the calendar.
    Use when the athlete cancels a race, or after saving a moved race on its new date.
    """
    today = date.today()
    known = {r["date"]: r for r in upcoming_races(load_config(), today)}
    if race_date not in known:
        return f"❌ Không có giải nào ngày {race_date}. Các ngày đang lưu: {', '.join(known) or 'không có'}."
    saved = update_config(lambda config: drop_race(config, race_date, today))
    record_receipt(f"Bỏ giải {html.escape(describe_race(known[race_date]))}")
    logger.info("[TOOL-USE] Race removed for %s", race_date)
    return f"✅ Đã bỏ giải. Lịch giải hiện tại: {format_countdown(saved, today)}"


def rebuild_weekly_plan(athlete_request: str, week_start_date: str = "") -> str:
    """
    [TOOL] Rebuild the remaining days of one training week around what the athlete wants.
    Use when a request affects several days: busy days, travel, fatigue, more or less
    volume, a new race, or "cập nhật plan". For one single day use set_workout_plan.
    athlete_request: everything the athlete asked for in this conversation, including
    constraints, preferences and reasons, in Vietnamese.
    week_start_date: Monday as YYYY-MM-DD. Empty means the current week, or next week
    when today is Sunday.
    """
    user_id = str(get_primary_user_id())
    if week_start_date:
        monday = parse_race_date(week_start_date)
        if monday is None or monday.weekday() != 0:
            return "❌ Chưa đổi lịch: week_start_date phải là một ngày thứ Hai."
        if monday + timedelta(days=6) < date.today():
            return "❌ Chưa đổi lịch: tuần này đã qua."
    plan = generate_weekly_plan(
        user_id,
        load_config(),
        week_start=week_start_date or None,
        athlete_request=athlete_request,
        replace=True,
        notify=False,
    )
    if plan is None:
        return "❌ Chưa đổi lịch: không tạo được giáo án. Lịch cũ vẫn giữ nguyên."
    record_receipt(f"Lịch tuần từ {plan.week_start_date}, {plan.week_total_km:g} km")
    return "✅ Đã lưu lịch mới:\n" + format_plan_preview(plan)
