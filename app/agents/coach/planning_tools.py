"""Chat tools that let the athlete change races and reshape the training week."""

import html
from datetime import date, timedelta

from app.agents.coach.flows.weekly_plan_generation import (
    format_plan_preview,
    generate_weekly_plan,
    upcoming_monday,
)
from app.agents.coach.garmin_plan import (
    format_days,
    refresh_weekly_targets,
    restore_original,
)
from app.agents.coach.receipts import record_receipt
from app.core import plan_store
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
    volume, a new race, or "cập nhật plan". To move one workout use move_workout.
    For one single day use set_workout_plan.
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
    week_start = week_start_date or upcoming_monday()
    first = date.fromisoformat(week_start)
    days = plan_store.list_days(first, first + timedelta(days=6))
    with plan_store.track_changes(user_id, days, athlete_request):
        plan = generate_weekly_plan(
            user_id,
            load_config(),
            week_start=week_start,
            athlete_request=athlete_request,
            replace=True,
            notify=False,
        )
    if plan is None:
        return "❌ Chưa đổi lịch: không tạo được giáo án. Lịch cũ vẫn giữ nguyên."
    record_receipt(f"Lịch tuần từ {plan.week_start_date}, {plan.week_total_km:g} km")
    return "✅ Đã lưu lịch mới:\n" + format_plan_preview(plan)


def _parse_range(from_date: str, to_date: str) -> tuple[date, date]:
    start, end = parse_race_date(from_date), parse_race_date(to_date or from_date)
    if start is None or end is None or end < start:
        raise ValueError("Ngày phải có dạng YYYY-MM-DD và đúng thứ tự")
    return start, end


def _effective(user_id: str, start: date, end: date) -> str:
    days = plan_store.get_effective_days(user_id, start.isoformat(), end.isoformat())
    return format_days(days)


def move_workout(from_date: str, to_date: str, reason: str) -> str:
    """
    [TOOL] Move a planned workout to another day. The two days are exchanged, so nothing
    is lost: a rest day or an easier workout moves back to the original day.
    Use when the athlete is busy, tired or travelling on one day. Keep key workouts
    (long run, threshold, intervals) away from each other: at least one easy or rest day.
    from_date, to_date: YYYY-MM-DD, today or later. reason: the athlete's words, Vietnamese.
    """
    user_id = str(get_primary_user_id())
    try:
        first, _ = _parse_range(from_date, from_date)
        second, _ = _parse_range(to_date, to_date)
        if min(first, second) < date.today() or first == second:
            return "❌ Chưa đổi: cần hai ngày khác nhau, từ hôm nay trở đi."
        _, moved = plan_store.swap_days(user_id, from_date, to_date, reason)
    except ValueError as e:
        return f"❌ Chưa đổi: {e}."
    refresh_weekly_targets(user_id, min(first, second), max(first, second))
    title = html.escape(moved["workout_title"])
    record_receipt(f"{title}: {first:%d/%m} → {second:%d/%m} (trong app)")
    return "✅ Đã đổi hai ngày:\n" + _effective(
        user_id, min(first, second), max(first, second)
    )


def undo_last_plan_change() -> str:
    """
    [TOOL] Undo the latest change made to the schedule, whichever tool made it.
    Use for "hoàn tác", "bỏ thay đổi vừa rồi", "quay lại như cũ".
    """
    user_id = str(get_primary_user_id())
    try:
        days = plan_store.undo_last_change(user_id)
    except ValueError as e:
        return f"❌ Chưa hoàn tác: {e}."
    if not days:
        return "❌ Không có thay đổi nào để hoàn tác."
    start, end = date.fromisoformat(days[0]), date.fromisoformat(days[-1])
    refresh_weekly_targets(user_id, start, end)
    record_receipt(f"Hoàn tác lịch: {', '.join(d[8:] + '/' + d[5:7] for d in days)}")
    return "✅ Đã hoàn tác. Lịch hiện tại:\n" + _effective(user_id, start, end)


def restore_garmin_plan(from_date: str, to_date: str) -> str:
    """
    [TOOL] Drop every adjustment between two dates and follow the original Garmin plan.
    Use for "theo lại giáo án gốc" or "bỏ hết chỉnh sửa tuần này". Dates: YYYY-MM-DD.
    """
    user_id = str(get_primary_user_id())
    try:
        start, end = _parse_range(from_date, to_date)
        start = max(start, date.today())
        restore_original(user_id, start, end)
    except ValueError as e:
        return f"❌ Chưa đổi: {e}."
    record_receipt(f"Theo lại giáo án Garmin {start:%d/%m}–{end:%d/%m}")
    return "✅ Đã về giáo án gốc:\n" + _effective(user_id, start, end)


def get_schedule(from_date: str, to_date: str) -> str:
    """
    [TOOL] Read the training schedule between two dates (YYYY-MM-DD): the days to follow
    now, and the original Garmin workouts behind them. Use for any question about the
    plan beyond the coming week, key workouts, or what was changed. ✏️ marks adjustments.
    """
    user_id = str(get_primary_user_id())
    try:
        start, end = _parse_range(from_date, to_date)
    except ValueError as e:
        return f"❌ {e}."
    base = plan_store.get_base_items(user_id, start.isoformat(), end.isoformat())
    original = "\n".join(
        f"- {i['date']}: {i['title']} ({i['structure']})" for i in base
    )
    return (
        f"LỊCH ĐANG THEO:\n{_effective(user_id, start, end) or 'Chưa có'}\n\n"
        f"GIÁO ÁN GARMIN GỐC:\n{original or 'Không có'}"
    )
