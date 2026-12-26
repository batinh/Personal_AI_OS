import sqlite3
from datetime import date, datetime, timedelta
from typing import Optional, get_args

from app.core.plan_store import get_base_items
from app.core.races import format_countdown, parse_race_date
from app.core.timezone_utils import get_local_tz
from app.core.gemini_utils import DEFAULT_MODEL, GEMINI_API_VERSION
from app.core.logging_conf import get_module_logger
from app.core.user_context import get_primary_user_id
from app.core.notification import send_telegram_msg
from app.core.database import (
    get_all_active_memories,
    get_athlete_state,
    get_coaching_review,
    get_garmin_daily_metrics,
    get_runalyze_daily_load,
    get_runs_in_last_days,
    upsert_weekly_plan,
    upsert_weekly_target,
    get_pending_weekly_plan,
    update_weekly_plan_status,
    get_db,
)
from app.agents.coach.garmin_plan import format_week_overview
from app.agents.coach.load_source import prefer_garmin_acwr
from app.agents.coach.runalyze_context import (
    RUNALYZE_MAX_STALE_DAYS,
    format_runalyze_prognosis,
    format_runalyze_races,
)
from app.agents.coach.schemas import WeeklyPlanResult, WorkoutDay
from app.agents.coach.volume import suggest_weekly_volume
from app.agents.coach.utils import build_agent_context
from app.agents._prompt_telemetry import log_prompt_metrics

logger = get_module_logger("weekly_plan_gen")

_QUALITY_TYPES = {"Tempo", "Interval"}
_MAX_QUALITY_PER_WEEK = 2
_HISTORY_WEEKS = 6
_DEFAULT_WEEKLY_KM = 40.0


def _current_week_monday() -> str:
    today = date.today()
    return (today - timedelta(days=today.weekday())).strftime("%Y-%m-%d")


def upcoming_monday() -> str:
    """Return the Monday of the week that is about to start.

    On Sunday the scheduler generates next week's plan, so we return next Monday.
    Any other day of the week we return this week's Monday (plan is for the current week).
    """
    today = date.today()
    if today.weekday() == 6:  # Sunday → next Monday is tomorrow
        return (today + timedelta(days=1)).strftime("%Y-%m-%d")
    return (today - timedelta(days=today.weekday())).strftime("%Y-%m-%d")


def _calculate_acwr(user_id: str) -> float:
    """Compute ACWR (7-day / 28-day load ratio) from run_activities."""
    try:
        with get_db() as conn:
            acute = conn.execute(
                "SELECT COALESCE(SUM(trimp_score), 0) FROM run_activities WHERE user_id=? AND start_date >= date('now','-7 days')",
                (user_id,),
            ).fetchone()[0]
            chronic_28 = conn.execute(
                "SELECT COALESCE(SUM(trimp_score), 0) FROM run_activities WHERE user_id=? AND start_date >= date('now','-28 days')",
                (user_id,),
            ).fetchone()[0]
        chronic_weekly = chronic_28 / 4 if chronic_28 > 0 else 1.0
        own = round(acute / chronic_weekly, 3) if chronic_weekly > 0 else 1.0
        return prefer_garmin_acwr(user_id, {"acwr": own})["acwr"]
    except Exception as e:
        logger.warning(f"[WEEKLY_PLAN] ACWR calc error: {e}")
        return 1.0


def _compute_max_weekly_km(acwr: float, current_weekly_km: float) -> float:
    """Volume above which accepting a plan shows a load warning."""
    if acwr > 1.4:
        return round(current_weekly_km * 0.85, 1)
    if acwr > 1.3:
        return round(current_weekly_km * 1.0, 1)
    return round(current_weekly_km * 1.10, 1)


def _recent_weekly_totals(user_id: str, week_start: date) -> list[float]:
    """Km run in each of the six weeks before ``week_start``, newest first."""
    totals = []
    with get_db() as conn:
        for weeks_ago in range(1, _HISTORY_WEEKS + 1):
            start = week_start - timedelta(weeks=weeks_ago)
            row = conn.execute(
                """SELECT COALESCE(SUM(distance_km), 0) AS km FROM run_activities
                   WHERE user_id=? AND substr(start_date,1,10) BETWEEN ? AND ?""",
                (user_id, start.isoformat(), (start + timedelta(days=6)).isoformat()),
            ).fetchone()
            totals.append(float(row["km"]))
    return totals


def _locked_days(user_id: str, week_start: date, replace: bool) -> dict[str, dict]:
    """Days this generation must not change, keyed by date.

    Past and completed days are history. Days the athlete arranged through chat
    (no weekly_plan_id) are kept too, unless they asked for the week to be rebuilt.
    """
    today = date.today().isoformat()
    week_end = (week_start + timedelta(days=6)).isoformat()
    with get_db() as conn:
        plans = conn.execute(
            """SELECT date, workout_title, description, status, workout_type,
                      target_distance_km, weekly_plan_id
               FROM training_plans WHERE user_id=? AND date BETWEEN ? AND ?""",
            (user_id, week_start.isoformat(), week_end),
        ).fetchall()
        runs = conn.execute(
            """SELECT substr(start_date,1,10) AS day, SUM(distance_km) AS km
               FROM run_activities WHERE user_id=? AND substr(start_date,1,10) BETWEEN ? AND ?
               GROUP BY day""",
            (user_id, week_start.isoformat(), week_end),
        ).fetchall()
    ran = {r["day"]: round(r["km"] or 0.0, 1) for r in runs}
    planned = {p["date"]: dict(p) for p in plans}

    locked = {}
    for offset in range(7):
        day = (week_start + timedelta(days=offset)).isoformat()
        plan = planned.get(day)
        is_done = day < today or (
            plan is not None and (plan["status"] or "").lower() == "completed"
        )
        if is_done:
            km = ran.get(day, 0.0)
            title = (plan or {}).get("workout_title") or "Không có lịch"
            locked[day] = {
                "title": f"{title} (đã chạy {km:g} km)" if km else title,
                "description": (plan or {}).get("description") or "",
                "km": km,
                "type": (plan or {}).get("workout_type"),
            }
        elif plan is not None and not replace and plan["weekly_plan_id"] is None:
            locked[day] = {
                "title": plan["workout_title"],
                "description": plan["description"] or "",
                "km": plan["target_distance_km"],
                "type": plan["workout_type"],
            }
    return locked


def _keep_locked_days(
    plan: WeeklyPlanResult, week_start: date, locked: dict[str, dict]
) -> WeeklyPlanResult:
    """Return the plan with calendar dates enforced and locked days restored."""
    days = []
    for offset, day in enumerate(plan.days):
        day_date = (week_start + timedelta(days=offset)).isoformat()
        kept = locked.get(day_date)
        update: dict = {"date": day_date}
        if kept is not None:
            is_known_type = kept["type"] in get_args(
                WorkoutDay.model_fields["workout_type"].annotation
            )
            update |= {
                "title": kept["title"],
                "description": kept["description"],
                "target_distance_km": kept["km"],
                "workout_type": kept["type"] if is_known_type else "Easy",
                "target_pace_range": None,
                "rpe_target": None,
                "nutrition_alert": None,
            }
        days.append(day.model_copy(update=update))
    total = round(sum(d.target_distance_km or 0.0 for d in days), 1)
    return plan.model_copy(
        update={
            "week_start_date": week_start.isoformat(),
            "days": days,
            "week_total_km": total,
        }
    )


def _build_weekly_plan_prompt(config: dict, context: dict) -> str:
    week_start = context.get("week_start_date") or _current_week_monday()
    locked = context.get("locked_days") or {}
    locked_text = (
        "\n".join(f"- {day}: {d['title']}" for day, d in sorted(locked.items()))
        or "- Không có"
    )
    request = context.get("athlete_request") or "Không có yêu cầu riêng cho tuần này."
    optional_lines = "".join(
        f"\n- {label}: {context[key]}"
        for key, label in (
            ("runalyze_prognosis", "Dự báo thành tích"),
            ("runalyze_races", "Giải chạy kế hoạch (Runalyze)"),
        )
        if context.get(key)
    )
    recovery_line = (
        "\n- Đã vài tuần tăng tải: cân nhắc một tuần nhẹ hơn nếu VĐV có dấu hiệu mệt."
        if context.get("recovery_week_due")
        else ""
    )
    setup = config.get("setup") or {}

    return f"""
Bạn là HLV chạy bộ đang xếp tuần tập cho một người cụ thể, không phải máy áp công thức.
Tuần bắt đầu {week_start}. Hôm nay là {date.today().isoformat()}.

## VĐV MUỐN GÌ (ƯU TIÊN CAO NHẤT)
{request}

## GIẢI SẮP TỚI
{context.get("races", "")}
Giai đoạn: {context.get("phase", "")}

## VĐV ĐANG TẬP THẾ NÀO
{context.get("review", "")}

14 ngày gần nhất:
{context.get("recent_runs", "")}

Điều đã biết về VĐV:
{context.get("memories", "")}

## THỂ TRẠNG
- Trạng thái: {context.get("athlete_state", "healthy")}
- ACWR: {context.get("acwr", "chưa rõ")}{optional_lines}
- HRV: {context.get("hrv_status") or "chưa rõ"} | Ngủ tối qua: {context.get("sleep_last_night_hours", "chưa rõ")} giờ
- HR max {config.get("max_hr", 185)} | HR nghỉ {config.get("rest_hr", 55)} | LTHR {config.get("lthr_bpm", 160)}
{_readiness_gate_instruction(context.get("readiness_score"))}{recovery_line}

## GIÁO ÁN GARMIN GỐC CỦA TUẦN
{context.get("garmin_plan") or "Không có"}
Nếu có giáo án gốc: giữ tên bài, cấu trúc và zone của nó, chỉ đổi phần cần đổi theo yêu cầu.

## NGÀY ĐÃ CHỐT, GIỮ NGUYÊN
{locked_text}

## CÁCH XẾP LỊCH
- Khối lượng tham khảo: khoảng {context.get("guide_km")} km ({context.get("guide_reason", "")}). Đây là điểm xuất phát; lệch đi khi yêu cầu, thể trạng hoặc bài đã chạy cho thấy nên khác, và nói rõ lý do.
- Thói quen: khoảng {setup.get("training_days_per_week") or "4-5"} buổi mỗi tuần. Giữ nhịp tuần mà VĐV đang chạy thật.
- Thường có tối đa {_MAX_QUALITY_PER_WEEK} bài chất lượng, xen ngày nhẹ, có ít nhất một ngày nghỉ. Long Run đặt vào ngày VĐV tiện.
- Nếu trong tuần có ngày thi đấu, đặt workout_type là "Race" đúng ngày đó.
- Khi yêu cầu có rủi ro, vẫn tìm phương án gần nhất với điều VĐV muốn và nêu đánh đổi trong recovery_warning. Chỉ không xếp bài nặng khi VĐV đang ốm, đau hoặc chấn thương.

## ĐẦU RA
JSON theo schema WeeklyPlanResult, đúng 7 ngày từ thứ Hai đến Chủ Nhật.
title và description bằng tiếng Việt, giọng gần gũi, cụ thể.
training_rationale: 2-3 câu giải thích vì sao tuần này hợp với VĐV.
adaptations_made: những gì đã chỉnh theo yêu cầu hoặc thể trạng.
""".strip()


def _readiness_gate_instruction(readiness) -> str:
    if readiness == "unknown" or readiness is None:
        return "- Training Readiness: không có dữ liệu, dựa vào bài chạy và lời VĐV"
    score = int(readiness)
    if score >= 60:
        hint = "tốt"
    elif score >= 40:
        hint = "hơi thấp, một hai ngày đầu nên nhẹ"
    else:
        hint = "thấp, ngày đầu nên nghỉ hoặc chạy hồi phục rồi xem lại"
    return f"- Training Readiness hôm nay: {score}/100 ({hint}). Đây là số của một ngày, không quyết định cả tuần."


def _has_generated_plan(user_id: str, week_start: str) -> bool:
    with get_db() as conn:
        row = conn.execute(
            "SELECT 1 FROM weekly_plans WHERE user_id=? AND week_start_date=? AND status='accepted'",
            (user_id, week_start),
        ).fetchone()
    return row is not None


def _gather_plan_context(
    user_id: str,
    config: dict,
    monday: date,
    locked: dict[str, dict],
    athlete_request: str,
) -> dict:
    today = date.today()
    today_str = today.isoformat()
    acwr = _calculate_acwr(user_id)
    garmin = get_garmin_daily_metrics(user_id, today_str) or {}
    runalyze_row = get_runalyze_daily_load(
        user_id, today_str, max_stale_days=RUNALYZE_MAX_STALE_DAYS
    )
    guide = suggest_weekly_volume(
        _recent_weekly_totals(user_id, monday),
        acwr,
        monday,
        parse_race_date(config.get("race_date")),
        float(config.get("race_distance_km") or 21.1),
        (config.get("setup") or {}).get("current_weekly_km") or _DEFAULT_WEEKLY_KM,
    )
    memories = get_all_active_memories(user_id)
    sleep_hours = round((garmin.get("sleep_duration_sec") or 0) / 3600, 1)
    return {
        "week_start_date": monday.isoformat(),
        "athlete_request": athlete_request,
        "locked_days": locked,
        "garmin_plan": "\n".join(
            f"- {i['date']}: {i['title']} ({i['structure']})"
            for i in get_base_items(
                user_id,
                monday.isoformat(),
                (monday + timedelta(days=6)).isoformat(),
            )
        ),
        "races": format_countdown(config, today),
        "phase": build_agent_context(user_id, config).phase_text,
        "review": get_coaching_review(user_id, datetime.now(get_local_tz())),
        "recent_runs": get_runs_in_last_days(user_id, days=14),
        "memories": "\n".join(f"- {m['fact']}" for m in memories) or "- Chưa có",
        "athlete_state": get_athlete_state(user_id),
        "acwr": acwr,
        "readiness_score": garmin.get("training_readiness_score"),
        "hrv_status": garmin.get("hrv_status"),
        "sleep_last_night_hours": sleep_hours or "chưa rõ",
        "recovery_week_due": today.isocalendar().week % 4 == 0 and not guide.is_taper,
        "guide_km": guide.km,
        "guide_reason": guide.reason,
        "runalyze_prognosis": format_runalyze_prognosis(runalyze_row),
        "runalyze_races": format_runalyze_races(runalyze_row),
    }


def generate_weekly_plan(
    user_id: str,
    config: dict,
    week_start: Optional[str] = None,
    athlete_request: str = "",
    replace: bool = False,
    notify: bool = True,
) -> Optional[WeeklyPlanResult]:
    """
    Generate and save a weekly plan using Gemini structured output.

    replace=True rebuilds an existing week around ``athlete_request``; past and
    completed days always stay as they are. Returns None when nothing was saved.
    """
    week_start = week_start or upcoming_monday()
    monday = date.fromisoformat(week_start)

    # The athlete's Garmin plan is the plan. The job only shows the week ahead.
    if not replace and get_base_items(
        user_id, week_start, (monday + timedelta(days=6)).isoformat()
    ):
        if notify:
            send_telegram_msg(
                get_primary_user_id(), format_week_overview(user_id, monday)
            )
        logger.info(f"[WEEKLY_PLAN] Following the Garmin plan for {week_start}")
        return None

    if not replace and (
        get_pending_weekly_plan(user_id, week_start)
        or _has_generated_plan(user_id, week_start)
    ):
        logger.info(
            f"[WEEKLY_PLAN] Plan already exists for {user_id}/{week_start}, skipping"
        )
        return None

    # An athlete who asks for a new week while sick or injured still gets one;
    # the prompt carries their state. Only the unattended job stays silent.
    athlete_state = get_athlete_state(user_id)
    if not replace and athlete_state in ("sick", "injured"):
        send_telegram_msg(
            get_primary_user_id(),
            f"⚠️ Không tạo giáo án tuần này — trạng thái VĐV: <b>{athlete_state}</b>.\n"
            "Dùng /recover khi anh đã khỏe lại, hoặc nhắn mình tình hình để xếp lịch phù hợp.",
        )
        logger.info(
            f"[WEEKLY_PLAN] Skipping plan gen for {user_id}: state={athlete_state}"
        )
        return None

    locked = _locked_days(user_id, monday, replace)
    if len(locked) == 7:
        logger.info(f"[WEEKLY_PLAN] Every day of {week_start} is already set, skipping")
        return None

    context = _gather_plan_context(user_id, config, monday, locked, athlete_request)
    logger.info(
        f"[WEEKLY_PLAN] Generating plan for {user_id}, week {week_start}, "
        f"ACWR={context['acwr']}, guide={context['guide_km']}km, replace={replace}"
    )
    draft = _call_gemini_for_plan(config, _build_weekly_plan_prompt(config, context))
    if not draft:
        return None
    if len(draft.days) != 7:
        logger.error(f"[WEEKLY_PLAN] Expected 7 days, got {len(draft.days)}")
        return None

    result = _keep_locked_days(draft, monday, locked)
    _validate_plan_constraints(result)

    plan_id = upsert_weekly_plan(user_id, week_start, result.model_dump_json(indent=2))
    try:
        _write_plan_to_training_plans(user_id, result, plan_id, skip_dates=set(locked))
    except sqlite3.Error as e:
        logger.error(f"[WEEKLY_PLAN] Plan was not saved: {e}")
        return None

    # The weekly target follows the schedule so the briefing never contradicts it.
    upsert_weekly_target(
        user_id,
        week_start,
        standard_target_km=result.week_total_km,
        actual_target_km=result.week_total_km,
        ai_reasoning=f"Plan generation: {context['guide_reason']}",
    )
    if notify:
        send_telegram_msg(get_primary_user_id(), format_plan_preview(result))
    logger.info(f"[WEEKLY_PLAN] Plan saved for {user_id}/{week_start}")
    return result


def _call_gemini_for_plan(config: dict, prompt: str) -> Optional[WeeklyPlanResult]:
    """Call Gemini with structured output schema. Retries once on schema error."""
    try:
        from google import genai
        from google.genai import types

        client = genai.Client(
            http_options=types.HttpOptions(
                api_version=GEMINI_API_VERSION, timeout=120000
            )
        )  # 120s in ms
        model = config.get("model_name", DEFAULT_MODEL)

        log_prompt_metrics(
            flow="coach.flows.weekly_plan",
            system_inst="",
            user_prompt=prompt,
            model=model,
        )
        response = client.models.generate_content(
            model=model,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=WeeklyPlanResult,
                thinking_config=types.ThinkingConfig(thinking_budget=0),
            ),
        )
        result = WeeklyPlanResult.model_validate_json(response.text)
        return result

    except Exception as e:
        logger.error(f"[WEEKLY_PLAN] Gemini call failed: {e}")
        return None


def _validate_plan_constraints(plan: WeeklyPlanResult, max_km: float = 0.0) -> None:
    """Log warnings if the AI violated hard constraints — doesn't raise."""
    quality_count = sum(1 for d in plan.days if d.workout_type in _QUALITY_TYPES)
    if quality_count > _MAX_QUALITY_PER_WEEK:
        logger.warning(
            f"[WEEKLY_PLAN] Constraint violation: {quality_count} quality sessions > max {_MAX_QUALITY_PER_WEEK}"
        )

    rest_count = sum(1 for d in plan.days if d.workout_type == "Rest")
    if rest_count < 1:
        logger.warning("[WEEKLY_PLAN] Constraint violation: no rest day in the week")

    for i in range(len(plan.days) - 1):
        if (
            plan.days[i].workout_type in _QUALITY_TYPES
            and plan.days[i + 1].workout_type in _QUALITY_TYPES
        ):
            logger.warning(
                f"[WEEKLY_PLAN] Constraint violation: back-to-back quality sessions on days {i+1} and {i+2}"
            )

    # Fix 1: Validate that individual day targets match the week_total_km summary.
    # LLMs often satisfy the summary field while generating per-day values that sum to
    # far more — e.g. week_total_km=19 but days include a 32km long run.
    actual_sum = round(sum(d.target_distance_km or 0.0 for d in plan.days), 1)
    if abs(actual_sum - plan.week_total_km) > 3.0:
        logger.warning(
            f"[WEEKLY_PLAN] week_total_km mismatch: declared={plan.week_total_km}km "
            f"actual_sum={actual_sum}km — using actual sum as source of truth"
        )
        # Correct the summary field to match reality so downstream code is consistent.
        plan.week_total_km = actual_sum

    if max_km > 0 and actual_sum > max_km * 1.1:
        logger.warning(
            f"[WEEKLY_PLAN] Volume constraint violated: actual_sum={actual_sum}km "
            f"exceeds max_km={max_km}km (ACWR ceiling)"
        )


def format_plan_preview(plan: WeeklyPlanResult) -> str:
    """Format compact plan preview for Telegram (< 3500 chars)."""
    from datetime import datetime as dt

    week_start = dt.strptime(plan.week_start_date, "%Y-%m-%d")
    week_end = week_start + timedelta(days=6)
    header = (
        f"🗓 <b>Giáo án tuần {week_start.strftime('%d/%m')}–{week_end.strftime('%d/%m')}</b>\n"
        f"📊 Tổng: {plan.week_total_km}km | ACWR dự kiến: {plan.acwr_projection}\n\n"
    )

    day_names_vi = [
        "Thứ Hai",
        "Thứ Ba",
        "Thứ Tư",
        "Thứ Năm",
        "Thứ Sáu",
        "Thứ Bảy",
        "Chủ Nhật",
    ]
    lines = [header]
    for i, day in enumerate(plan.days):
        day_label = day_names_vi[i] if i < len(day_names_vi) else f"Ngày {i+1}"
        if day.workout_type == "Rest" and not day.target_distance_km:
            lines.append(f"📅 <b>{day_label}</b>: Nghỉ\n")
        else:
            details = []
            if day.target_distance_km:
                details.append(f"{day.target_distance_km}km")
            if day.target_pace_range:
                details.append(day.target_pace_range)
            if day.rpe_target:
                details.append(f"RPE{day.rpe_target}")
            detail_str = " | ".join(details)
            line = f"📅 <b>{day_label}</b>: {day.workout_type} {detail_str}\n   {day.title}"
            if day.nutrition_alert:
                line += f"\n   ⚡ {day.nutrition_alert}"
            lines.append(line + "\n")

    if plan.adaptations_made:
        lines.append("⚡ <i>Điều chỉnh:</i> " + "; ".join(plan.adaptations_made[:2]))

    lines.append(
        "\n✅ <i>Giáo án đã được lưu. Chat với coach để điều chỉnh nếu cần.</i>"
    )
    preview = "\n".join(lines)

    if len(preview) > 3400:
        preview = preview[:3400] + "\n..."
    return preview


def accept_weekly_plan(user_id: str, week_start: Optional[str] = None) -> str:
    """
    Accept the pending plan for the current week.
    Writes 7 rows to training_plans. Returns status message.
    """
    if week_start is None:
        week_start = _current_week_monday()

    plan_row = get_pending_weekly_plan(user_id, week_start)
    if not plan_row:
        return "⚠️ Không tìm thấy giáo án đang chờ duyệt. Dùng /plan để tạo mới."

    try:
        result = WeeklyPlanResult.model_validate_json(plan_row["ai_output"])
    except Exception as e:
        logger.error(f"[WEEKLY_PLAN] Failed to parse plan for accept: {e}")
        return "❌ Dữ liệu giáo án bị lỗi. Dùng /plan để tạo lại."

    # Validate plan volume against current ACWR ceiling before writing
    current_acwr = _calculate_acwr(user_id)
    try:
        with get_db() as conn:
            weekly_km_row = conn.execute(
                "SELECT COALESCE(SUM(distance_km), 0) FROM run_activities WHERE user_id=? AND start_date >= date('now','-7 days')",
                (user_id,),
            ).fetchone()
        current_weekly_km = float(weekly_km_row[0]) if weekly_km_row else 0.0
    except Exception:
        current_weekly_km = 0.0

    max_allowed_km = _compute_max_weekly_km(current_acwr, current_weekly_km)
    acwr_warning = ""
    if result.week_total_km > max_allowed_km and max_allowed_km > 0:
        acwr_warning = (
            f"\n\n⚠️ <b>Cảnh báo ACWR:</b> Giáo án {result.week_total_km}km vượt ngưỡng an toàn "
            f"({max_allowed_km:.0f}km dựa trên ACWR={current_acwr:.2f}). "
            "Chat với coach để điều chỉnh nếu cảm giác mệt."
        )

    # Fix 1: re-validate so week_total_km reflects actual day sums.
    _validate_plan_constraints(result, max_km=max_allowed_km)

    _write_plan_to_training_plans(user_id, result, plan_row["id"])
    update_weekly_plan_status(user_id, week_start, "accepted")

    # Fix 2: sync standard_target_km so morning briefing target = actual plan total.
    upsert_weekly_target(
        user_id,
        week_start,
        standard_target_km=result.week_total_km,
        actual_target_km=result.week_total_km,
        ai_reasoning=f"Auto-set at plan acceptance (ACWR={current_acwr:.2f})",
    )

    logger.info(f"[WEEKLY_PLAN] Plan accepted for {user_id}/{week_start}")
    return (
        f"✅ <b>Giáo án tuần đã được xác nhận!</b>\n"
        f"📊 {result.week_total_km}km trong 7 ngày. Chúc anh tập tốt! 💪"
        f"{acwr_warning}"
    )


def reject_weekly_plan(
    user_id: str, reason: str = "", week_start: Optional[str] = None
) -> str:
    """
    Reject the pending plan. Stores reason and triggers regeneration.
    """
    if week_start is None:
        week_start = _current_week_monday()

    plan_row = get_pending_weekly_plan(user_id, week_start)
    if not plan_row:
        return "⚠️ Không tìm thấy giáo án đang chờ duyệt."

    update_weekly_plan_status(user_id, week_start, "rejected", rejected_reason=reason)
    logger.info(f"[WEEKLY_PLAN] Plan rejected for {user_id}/{week_start}: {reason}")

    # Trigger regeneration on next Sunday scheduler run (delete the weekly_plan row so dedup guard allows it)
    try:
        with get_db() as conn:
            conn.execute(
                "DELETE FROM weekly_plans WHERE user_id=? AND week_start_date=? AND status='rejected'",
                (user_id, week_start),
            )
    except Exception:
        pass

    return (
        "🔄 Đã ghi nhận. Giáo án mới sẽ được tạo lại vào Chủ Nhật 20:30.\n"
        "Hoặc dùng /plan để tạo ngay."
    )


def _write_plan_to_training_plans(
    user_id: str,
    result: WeeklyPlanResult,
    weekly_plan_id: int,
    skip_dates: frozenset[str] | set[str] = frozenset(),
) -> None:
    """Write the plan to training_plans in one transaction. Raises if it fails."""
    try:
        with get_db() as conn:
            for day in result.days:
                if day.date in skip_dates:
                    continue
                conn.execute(
                    """
                    INSERT INTO training_plans
                        (user_id, date, workout_title, description, status,
                         workout_type, target_distance_km, target_duration_min,
                         target_pace_range, target_hr_zone, target_hr_range,
                         rpe_target, nutrition_alert, weekly_plan_id, created_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,CURRENT_TIMESTAMP)
                    ON CONFLICT(user_id, date) DO UPDATE SET
                        workout_title=excluded.workout_title,
                        description=excluded.description,
                        status=excluded.status,
                        workout_type=excluded.workout_type,
                        target_distance_km=excluded.target_distance_km,
                        target_duration_min=excluded.target_duration_min,
                        target_pace_range=excluded.target_pace_range,
                        target_hr_zone=excluded.target_hr_zone,
                        target_hr_range=excluded.target_hr_range,
                        rpe_target=excluded.rpe_target,
                        nutrition_alert=excluded.nutrition_alert,
                        weekly_plan_id=excluded.weekly_plan_id,
                        updated_at=CURRENT_TIMESTAMP
                    """,
                    (
                        user_id,
                        day.date,
                        day.title,
                        day.description,
                        "planned",
                        day.workout_type,
                        day.target_distance_km,
                        day.target_duration_min,
                        day.target_pace_range,
                        day.target_hr_zone,
                        day.target_hr_range,
                        day.rpe_target,
                        day.nutrition_alert,
                        weekly_plan_id,
                    ),
                )
    except Exception as e:
        logger.error(f"[WEEKLY_PLAN] Failed to write plan to training_plans: {e}")
        raise
