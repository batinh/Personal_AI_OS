"""Independent goal assessor: gathers evidence, scores the goal, explains the result.

The coach quotes this result and cannot change it.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Optional

from app.agents.coach.goal_confidence import (
    Forecast,
    PastRace,
    calibrate,
    combine,
    probability_within,
    time_for_probability,
    to_gcs,
)
from app.agents.coach.runalyze_context import read_prognosis_seconds
from app.core import goal_store
from app.core.config import load_config
from app.core.database import get_garmin_daily_metrics, get_runalyze_daily_load
from app.core.logging_conf import get_module_logger
from app.core.races import format_goal_time, select_target_race, upcoming_races
from app.core.user_context import get_primary_user_id

logger = get_module_logger("coach")

# Race distances the watch predicts: label, distance in km, accepted range.
_DISTANCES = {"half": (21.0975, 20.0, 22.5), "full": (42.195, 41.0, 43.5)}
_CALIBRATION_DAYS = 730
_BEFORE_RACE_DAYS = 7
_PREDICTION_MAX_AGE_DAYS = 14
_RUNALYZE_MAX_AGE_DAYS = 3
# Runalyze stores its marathon forecast only since late 2026, too few races to calibrate.
_RUNALYZE_SPREAD = 0.07
_LONG_RUN_SHARE = 0.6
_LONG_RUN_DAYS = 70
_LONG_RUNS_WANTED = 3
_BUILD_UP_WEEKS = 8
_VOLUME_DROP = 0.9


@dataclass(frozen=True)
class Assessment:
    race_name: str
    race_date: str
    days_left: int
    goal_min: Optional[int]
    gcs: Optional[int]
    forecast: Forecast
    even_time: float
    safe_time: float
    evidence: tuple[str, ...]
    conditions: tuple[str, ...]


def _distance_key(km: float) -> Optional[str]:
    for key, (_, low, high) in _DISTANCES.items():
        if low <= km <= high:
            return key
    return None


def _clock(seconds: float) -> str:
    minutes = round(seconds / 60)
    return f"{minutes // 60}:{minutes % 60:02d}"


def _past_races(user_id: str, key: str, today: date) -> list[PastRace]:
    since = (today - timedelta(days=_CALIBRATION_DAYS)).isoformat()
    standard_km = _DISTANCES[key][0]
    races = []
    for race in goal_store.get_race_results(user_id):
        if (
            race["date"] < since
            or race["date"] >= today.isoformat()
            or _distance_key(race["distance_km"]) != key
        ):
            continue
        before = date.fromisoformat(race["date"]) - timedelta(days=1)
        predicted = goal_store.get_garmin_prediction(
            user_id, before, key, _BEFORE_RACE_DAYS
        )
        if predicted:
            seconds = race["seconds"] * standard_km / race["distance_km"]
            races.append(PastRace(race["date"], seconds, predicted))
    return races


def _garmin_forecast(
    user_id: str, key: str, today: date
) -> tuple[Optional[Forecast], str]:
    predicted = goal_store.get_garmin_prediction(
        user_id, today, key, _PREDICTION_MAX_AGE_DAYS
    )
    calibration = calibrate(_past_races(user_id, key, today))
    # Uncorrected, the watch is far too optimistic to be used as evidence.
    if not predicted or not calibration:
        return None, ""
    seconds = predicted * calibration.ratio
    note = (
        f"Garmin dự báo {_clock(predicted)}, nhưng các giải gần đây bạn về chậm hơn "
        f"dự báo {round((calibration.ratio - 1) * 100)}%, nên hiệu chỉnh thành "
        f"{_clock(seconds)}"
    )
    return Forecast("Garmin đã hiệu chỉnh", seconds, calibration.spread), note


def _runalyze_forecast(
    user_id: str, key: str, today: date
) -> tuple[Optional[Forecast], str]:
    row = get_runalyze_daily_load(
        user_id, today.isoformat(), max_stale_days=_RUNALYZE_MAX_AGE_DAYS
    )
    seconds = read_prognosis_seconds(row).get("HM" if key == "half" else "FM")
    if not seconds:
        return None, ""
    return (
        Forecast("Runalyze", seconds, _RUNALYZE_SPREAD),
        f"Runalyze dự báo {_clock(seconds)}",
    )


def _latest_result(user_id: str, key: str, today: date) -> str:
    past = [
        race
        for race in goal_store.get_race_results(user_id)
        if race["date"] < today.isoformat()
        and _distance_key(race["distance_km"]) == key
    ]
    if not past:
        return ""
    last = past[-1]
    best = min(past, key=lambda race: race["seconds"] / race["distance_km"])
    text = f"Gần nhất: {_clock(last['seconds'])} ({_day(last['date'])})"
    if best is not last:
        text += f". Tốt nhất: {_clock(best['seconds'])} ({_day(best['date'])})"
    return text


def _day(iso: str) -> str:
    return date.fromisoformat(iso).strftime("%d/%m/%Y")


def _conditions(user_id: str, key: str, race_km: float, today: date) -> tuple[str, ...]:
    """Current preparation. Context only: none of it has a proven effect in minutes."""
    lines = []
    min_km = race_km * _LONG_RUN_SHARE
    since = (today - timedelta(days=_LONG_RUN_DAYS)).isoformat()
    long_runs = goal_store.get_long_runs(user_id, since, min_km)
    mark = "✅" if len(long_runs) >= _LONG_RUNS_WANTED else "⚠️"
    lines.append(
        f"{mark} {len(long_runs)} buổi từ {round(min_km)} km trong 10 tuần, kể cả giải"
    )
    best = min(
        (
            race
            for race in goal_store.get_race_results(user_id)
            if _distance_key(race["distance_km"]) == key
        ),
        key=lambda race: race["seconds"] / race["distance_km"],
        default=None,
    )
    current = goal_store.get_average_weekly_km(user_id, today, _BUILD_UP_WEEKS)
    if best:
        then = goal_store.get_average_weekly_km(
            user_id, date.fromisoformat(best["date"]), _BUILD_UP_WEEKS
        )
        if then:
            mark = "✅" if current >= then * _VOLUME_DROP else "⚠️"
            lines.append(
                f"{mark} {current:.0f} km/tuần trong 8 tuần qua, "
                f"trước giải tốt nhất là {then:.0f}"
            )
    metrics = get_garmin_daily_metrics(user_id, today.isoformat(), max_stale_days=2)
    status = (metrics or {}).get("hrv_status")
    if status:
        is_balanced = status.upper() == "BALANCED"
        lines.append(
            "✅ HRV cân bằng"
            if is_balanced
            else "⚠️ HRV đang lệch khỏi mức thường ngày"
        )
    return tuple(lines)


def assess_goal(
    config: dict, user_id: str, today: Optional[date] = None
) -> Optional[Assessment]:
    """Score the main race from stored evidence, or None when that is not possible."""
    today = today or date.today()
    race = select_target_race(upcoming_races(config, today))
    key = _distance_key(float(race["distance_km"])) if race else None
    if not race or not key:
        return None
    sourced = [
        _garmin_forecast(user_id, key, today),
        _runalyze_forecast(user_id, key, today),
    ]
    forecasts = [forecast for forecast, _ in sourced if forecast]
    if not forecasts:
        return None
    forecast = combine(forecasts)
    goal_min = race.get("target_time_min")
    gcs = to_gcs(probability_within(goal_min * 60, forecast)) if goal_min else None
    notes = [note for _, note in sourced if note]
    latest = _latest_result(user_id, key, today)
    return Assessment(
        race_name=race["name"],
        race_date=race["date"],
        days_left=(date.fromisoformat(race["date"]) - today).days,
        goal_min=goal_min,
        gcs=gcs,
        forecast=forecast,
        even_time=time_for_probability(0.5, forecast),
        safe_time=time_for_probability(0.8, forecast),
        evidence=tuple([*notes, latest] if latest else notes),
        conditions=_conditions(user_id, key, float(race["distance_km"]), today),
    )


def format_gcs_line(assessment: Optional[Assessment]) -> str:
    """The one line that reports and messages carry."""
    if not assessment:
        return ""
    predicted = f"dự báo về đích {_clock(assessment.even_time)}"
    if assessment.gcs is None:
        return f"🎯 GCS: chưa chốt mục tiêu, {predicted}"
    goal = format_goal_time(assessment.goal_min)
    return f"🎯 GCS (mục tiêu {goal}): {assessment.gcs}%, {predicted}"


def format_assessment(assessment: Optional[Assessment]) -> str:
    if not assessment:
        return (
            "🎯 Chưa đánh giá được mục tiêu. Cần một giải chính HM hoặc FM sắp tới, "
            "cùng dự báo từ Garmin hoặc Runalyze."
        )
    low = time_for_probability(0.1, assessment.forecast)
    high = time_for_probability(0.9, assessment.forecast)
    evidence = "\n".join(f"- {line}" for line in assessment.evidence)
    conditions = "\n".join(assessment.conditions)
    return (
        f"{format_gcs_line(assessment)}\n"
        f"{assessment.race_name}, còn {assessment.days_left} ngày\n\n"
        f"⏱️ MỐC THEO KHẢ NĂNG HIỆN TẠI\n"
        f"- 50%: {_clock(assessment.even_time)}\n"
        f"- 80%, mốc chắc tay: {_clock(assessment.safe_time)}\n"
        f"- Khoảng dao động (8/10 lần): {_clock(low)} đến {_clock(high)}\n\n"
        f"📊 CĂN CỨ\n{evidence}\n\n"
        f"🔎 ĐIỀU KIỆN HIỆN TẠI (để tham khảo, không cộng trừ vào điểm)\n{conditions}\n\n"
        "GCS là xác suất đạt mục tiêu, tính từ giải thật và dự báo, không do AI chấm."
    )


def get_goal_confidence() -> str:
    """
    [TOOL] Read the independent assessment of the athlete's race goal: GCS (probability of
    reaching the goal time), predicted finish, evidence and current conditions.
    Use for any question about GCS, whether a goal is realistic, or which time to aim for.
    Quote its numbers exactly and never estimate your own.
    """
    return format_assessment(assess_goal(load_config(), str(get_primary_user_id())))


def record_assessment(config: dict, user_id: str) -> Optional[Assessment]:
    """Assess now and keep the result as today's point in the history."""
    assessment = assess_goal(config, user_id)
    if assessment:
        goal_store.save_goal_confidence(
            user_id,
            date.today().isoformat(),
            assessment.race_date,
            assessment.goal_min,
            assessment.gcs,
            assessment.forecast.seconds,
        )
    return assessment


def _sync_races(user_id: str, runalyze, today: date) -> None:
    payload = runalyze.call_tool(
        "get_historical_races",
        {"start_date": (today - timedelta(days=_CALIBRATION_DAYS)).isoformat()},
    )
    goal_store.save_race_results(
        user_id,
        [
            {
                "date": item["date"],
                "name": item["name"],
                "distance_km": item["official_distance"],
                "seconds": item["official_time"],
            }
            for item in payload.get("items", [])
            if item.get("official_time") and item.get("official_distance")
        ],
    )


def _sync_predictions(user_id: str, garmin, end: date, days: int) -> None:
    payload = garmin.read(
        "get_race_predictions",
        (end - timedelta(days=days)).isoformat(),
        end.isoformat(),
        "daily",
    )
    goal_store.save_garmin_predictions(
        user_id,
        [
            {
                "date": item["calendarDate"],
                "half": item.get("timeHalfMarathon"),
                "full": item.get("timeMarathon"),
            }
            for item in payload or []
            if item.get("calendarDate")
        ],
    )


def refresh_goal_evidence(user_id: str, garmin, runalyze) -> None:
    """Update races and predictions. One failing source leaves the other usable."""
    today = date.today()
    try:
        _sync_races(user_id, runalyze, today)
    except Exception as e:
        logger.warning("[GCS] Race results not updated: %s", e)
    try:
        _sync_predictions(user_id, garmin, today, _PREDICTION_MAX_AGE_DAYS)
        for race in goal_store.get_race_results(user_id):
            key = _distance_key(race["distance_km"])
            before = date.fromisoformat(race["date"]) - timedelta(days=1)
            if key and not goal_store.get_garmin_prediction(
                user_id, before, key, _BEFORE_RACE_DAYS
            ):
                _sync_predictions(user_id, garmin, before, _BEFORE_RACE_DAYS)
    except Exception as e:
        logger.warning("[GCS] Garmin predictions not updated: %s", e)


def place_gcs_line(report: str, line: str) -> str:
    """Put the assessor's line in a report, replacing any score the model wrote."""
    lines = report.splitlines()
    kept = [text for text in lines if "GCS" not in text]
    if not line:
        return "\n".join(kept).strip()
    positions = [i for i, text in enumerate(kept) if text.lstrip().startswith("👉")]
    at = positions[0] if positions else len(kept)
    return "\n".join([*kept[:at], line, *kept[at:]]).strip()
