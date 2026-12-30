from app.core.races import format_countdown
from app.core.gemini_utils import DEFAULT_MODEL, GEMINI_API_VERSION, GeminiFailure
from app.core.user_context import get_primary_user_id
from datetime import date, datetime, timedelta
from app.core.timezone_utils import get_local_tz

from google import genai
from google.genai import types

from app.core.database import (
    get_plan_for_date,
    update_run_gcs_score,
    save_message,
    update_plan_status,
    get_run_metrics_from_db,
)
from app.core.plan_store import get_effective_days
from app.agents.coach.goal_assessor import (
    format_gcs_line,
    place_gcs_line,
    record_assessment,
)
from app.agents.coach.load_source import prefer_garmin_acwr
from app.agents.coach.utils import (
    build_zone_texts,
    calculate_acwr,
    calculate_training_phase,
    debug_log_prompt,
    get_formatted_weekly_context,
    send_message_with_retry,
)
from app.agents.coach.prompts import (
    build_system_instruction,
    get_shared_context_block,
    build_universal_run_analysis_prompt,
    DEFAULT_ANALYSIS_TASK,
    DEFAULT_ANALYSIS_REQUIREMENTS,
    DEFAULT_REPORT_STRUCTURE,
    UNIVERSAL_FORMAT_RULES,
)
from app.agents.coach.tools import update_todays_plan, set_actual_weekly_target
from app.agents.coach.metrics_engine import build_run_metrics_block
from app.agents.coach.run_facts import format_run_facts
from app.agents._prompt_telemetry import log_prompt_metrics
from app.core.schemas import RunAnalysisResult
from app.core.database import get_training_loads, get_weekly_volume

from app.core.logging_conf import get_module_logger

logger = get_module_logger("coach")
client = genai.Client(
    http_options=types.HttpOptions(api_version=GEMINI_API_VERSION, timeout=120000)
)  # 120s in ms


NEXT_DAYS_IN_REPORT = 3


def _describe_next_days(user_id: str, run_date: str) -> str:
    """Workouts scheduled after the run, so the report quotes them, not guesses."""
    start = date.fromisoformat(run_date) + timedelta(days=1)
    end = start + timedelta(days=NEXT_DAYS_IN_REPORT - 1)
    days = get_effective_days(user_id, start.isoformat(), end.isoformat())
    if not days:
        return "Chưa có lịch cho các ngày sau buổi này. Không tự đặt ra bài."
    return "\n".join(
        f"- {day['date']}: {day['workout_title']}. {day['description'] or ''}".rstrip()
        for day in days
    )


def _assess_quietly(config: dict, user_id: str):
    """A failed assessment must not cost the athlete the whole report."""
    try:
        return record_assessment(config, user_id)
    except Exception as e:
        logger.error("[GCS] Assessment failed: %s", e, exc_info=True)
        return None


def analyze_run_with_gemini(
    activity_id: str,
    activity_name: str,
    meta_data: dict,
    config: dict,
    *,
    historical: bool = False,
):
    logger.info(f"[COACH AGENT] Analyzing run: {activity_name}")
    tz = get_local_tz()
    now = datetime.now(tz)
    chat_id = get_primary_user_id()
    user_id_str = str(chat_id)

    # 1. Prepare Context data
    start_date_raw = meta_data.get("start_date_local", "")
    run_date_str = start_date_raw[:10] if start_date_raw else now.strftime("%Y-%m-%d")
    race_date_str = config.get("race_date", "")

    phase_info = calculate_training_phase(
        race_date_str, float(config.get("race_distance_km", 21.1))
    )
    phase_text = f"{phase_info['phase']} | Cycle: {phase_info['microcycle']}"
    countdown_text = format_countdown(config, now.date())

    loads = get_training_loads(user_id_str)
    acwr_data = calculate_acwr(
        loads.get("acute_load_7d", 0), loads.get("chronic_load_28d", 0)
    )
    acwr_data = prefer_garmin_acwr(user_id_str, acwr_data)
    actual_volume = get_weekly_volume(user_id_str, now)
    weekly_decision_context = get_formatted_weekly_context(user_id_str)

    today_plan = get_plan_for_date(user_id_str, run_date_str)
    plan_context = (
        f"Tên bài: {today_plan['workout_title']}\nChi tiết: {today_plan['description']}"
        if today_plan
        else "Chạy tự do."
    )

    # Compute plan-vs-actual deviation for coach awareness
    actual_km = meta_data.get("distance_km") or meta_data.get("distance", 0) / 1000
    plan_deviation_note = ""
    if today_plan:
        planned_km = today_plan.get("target_distance_km")
        planned_type = today_plan.get("workout_type", "")
        actual_type = meta_data.get("workout_type_detected", "")
        if planned_km and actual_km:
            delta_pct = (actual_km - planned_km) / planned_km * 100
            if abs(delta_pct) >= 15:
                direction = "vượt" if delta_pct > 0 else "thiếu"
                plan_deviation_note = (
                    f"\n⚠️ [SO SÁNH KẾ HOẠCH VS THỰC TẾ] "
                    f"Kế hoạch {planned_km}km, thực tế {actual_km:.1f}km "
                    f"({direction} {abs(delta_pct):.0f}%). "
                    "Hãy đánh giá tác động đến ACWR và đề xuất điều chỉnh nếu cần."
                )
        if planned_type and actual_type and planned_type.lower() != actual_type.lower():
            plan_deviation_note += (
                f"\n📋 Loại bài: kế hoạch '{planned_type}', thực tế '{actual_type}'."
            )
    if plan_deviation_note:
        plan_context += plan_deviation_note
    plan_context += (
        "\n\n[LỊCH NGAY SAU BUỔI NÀY]\n"
        f"{_describe_next_days(user_id_str, run_date_str)}"
    )

    # 2. BUILD PROMPT (Lego Architecture)
    max_hr = int(config.get("max_hr", 185))
    rest_hr = int(config.get("rest_hr", 55))
    gender = config.get("gender", "male")
    taper_factor = phase_info.get("taper_factor", 1.0)
    hr_text, hr_label, power_text, pace_text = build_zone_texts(config)
    system_inst = build_system_instruction(
        config.get("system_instruction", ""),
        config.get("user_profile", ""),
        max_hr,
        rest_hr,
        gender=gender,
        taper_factor=taper_factor,
        hr_zones_text=hr_text,
        hr_zones_label=hr_label,
        power_zones_text=power_text,
        pace_zones_text=pace_text,
        rftp_watts=int(config.get("rftp_watts", 0)),
        lthr_bpm=int(config.get("lthr_bpm", 0)),
    )

    shared_context = get_shared_context_block(
        now.strftime("%Y-%m-%d %H:%M"),
        user_id_str,
        phase_text,
        countdown_text,
        f"{acwr_data['acwr']} ({acwr_data['status']})",
        actual_volume,
        weekly_decision_context,
    )

    meta_text = format_run_facts(meta_data)

    # Load pre-computed metrics block (computed at webhook time, stored in DB)
    raw_metrics = get_run_metrics_from_db(activity_id, user_id_str)
    metrics_block = build_run_metrics_block(raw_metrics, config)

    # USE OMNICHANNEL BUILDER, OUTPUT FORMAT FOR STRAVA
    prompt = build_universal_run_analysis_prompt(
        shared_context=shared_context,
        run_name=activity_name,
        meta_text=meta_text,
        today_plan=plan_context,
        # Fetching from Admin Config
        task_desc=config.get("task_description", DEFAULT_ANALYSIS_TASK),
        analysis_req=config.get("analysis_requirements", DEFAULT_ANALYSIS_REQUIREMENTS),
        report_structure=config.get("report_structure", DEFAULT_REPORT_STRUCTURE),
        format_rules=config.get("output_format", UNIVERSAL_FORMAT_RULES),
        metrics_block=metrics_block,
    )

    debug_log_prompt(
        "DEBUG STRAVA PROMPT", f"[SYSTEM]:\n{system_inst}\n[USER]:\n{prompt}"
    )
    log_prompt_metrics(
        flow="coach.flows.run_analysis",
        system_inst=system_inst,
        user_prompt=prompt,
        model=config.get("model_name", DEFAULT_MODEL),
    )

    # 3. Call Gemini with Native Schema
    try:
        chat_session = client.chats.create(
            model=config.get("model_name", DEFAULT_MODEL),
            config=types.GenerateContentConfig(
                system_instruction=system_inst,  # Explicit System Instruction separation
                temperature=0.7,
                response_mime_type="application/json",
                response_schema=RunAnalysisResult,
                tools=(
                    None
                    if historical
                    else [
                        update_todays_plan,
                        set_actual_weekly_target,
                    ]
                ),  # Grant AI permission to adjust schedule post-run
                thinking_config=types.ThinkingConfig(thinking_budget=0),
            ),
        )
        response = send_message_with_retry(chat_session, prompt)
        if not response.text:
            logger.warning(
                "[RUN-ANALYSIS] Gemini returned empty response (MALFORMED_RESPONSE or blocked)"
            )
            return None
        result = RunAnalysisResult.model_validate_json(response.text)
        analysis_text = result.analysis_text.strip()
        if not analysis_text:
            return None
        assessment = _assess_quietly(config, user_id_str)
        analysis_text = place_gcs_line(analysis_text, format_gcs_line(assessment))
        update_run_gcs_score(
            activity_id, user_id_str, assessment.gcs if assessment else None
        )

        if chat_id:
            save_message(
                user_id_str, "model", f"[ANALYSIS] {activity_name}: {analysis_text}"
            )
            if today_plan and not historical:
                update_plan_status(user_id_str, run_date_str, "Completed")

        return analysis_text
    except Exception as e:
        logger.error(f"[COACH AGENT] Analysis Error: {e}")
        raise GeminiFailure.from_error(e) from e
