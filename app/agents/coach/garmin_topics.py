"""Turn raw Garmin Connect payloads into the values the coach uses.

Pure functions. Field names here were checked against real responses; a missing value
stays None so callers can tell "Garmin has no data" from a real number.
"""

import re
from typing import Any, Optional

_STEP_LABELS = {
    "warmup": "khởi động",
    "cooldown": "thả lỏng",
    "rest": "nghỉ",
    "recovery": "hồi phục",
    "interval": "chạy",
}
# Assumed length of a step that ends when the runner presses the lap button.
_OPEN_STEP_MIN = 10
_TYPE_RULES = (
    ("half marathon", "Race"),
    ("long run", "LongRun"),
    ("interval", "Interval"),
    ("threshold", "Tempo"),
    ("tempo", "Tempo"),
    ("recovery", "Recovery"),
    ("marathon", "Race"),
)
_STATUS_LABELS = {
    "PRODUCTIVE": "đang tiến bộ",
    "PEAKING": "đạt đỉnh",
    "MAINTAINING": "duy trì",
    "RECOVERY": "hồi phục",
    "UNPRODUCTIVE": "tập nhiều nhưng chưa tiến bộ",
    "STRAINED": "căng, cần hồi phục",
    "OVERREACHING": "quá tải",
    "DETRAINING": "giảm thể lực",
}
KEY_TYPES = frozenset({"LongRun", "Interval", "Tempo", "Race"})


def _dig(data: Any, *path: str) -> Any:
    for key in path:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def readiness_metrics(data: Any) -> dict:
    entry = data[0] if isinstance(data, list) and data else data
    return {
        "training_readiness_score": _dig(entry, "score"),
        "recovery_time_min": _dig(entry, "recoveryTime"),
    }


def hrv_metrics(data: Any) -> dict:
    summary = _dig(data, "hrvSummary")
    return {
        "hrv_status": _dig(summary, "status"),
        "hrv_weekly_avg": _dig(summary, "weeklyAvg"),
        "hrv_last_night": _dig(summary, "lastNightAvg"),
        "hrv_baseline_low": _dig(summary, "baseline", "balancedLow"),
        "hrv_baseline_high": _dig(summary, "baseline", "balancedUpper"),
    }


def sleep_metrics(data: Any) -> dict:
    daily = _dig(data, "dailySleepDTO")
    battery = _dig(data, "sleepBodyBattery") or []
    return {
        "sleep_duration_sec": _dig(daily, "sleepTimeSeconds"),
        "deep_sleep_sec": _dig(daily, "deepSleepSeconds"),
        "sleep_score": _dig(daily, "sleepScores", "overall", "value"),
        # Level on waking, not the amount charged overnight.
        "body_battery_morning": _dig(battery[-1], "value") if battery else None,
    }


def body_battery_metrics(data: Any) -> dict:
    day = data[0] if isinstance(data, list) and data else {}
    levels = _dig(day, "bodyBatteryValuesArray") or []
    return {"body_battery_evening": levels[-1][1] if levels else None}


def heart_rate_metrics(data: Any) -> dict:
    return {"resting_hr": _dig(data, "restingHeartRate")}


def stress_metrics(data: Any) -> dict:
    return {"stress_avg": _dig(data, "avgStressLevel")}


def steps_metrics(data: Any) -> dict:
    total = sum((d.get("steps") or 0) for d in data) if isinstance(data, list) else 0
    return {"daily_steps": total or None}


def spo2_metrics(data: Any) -> dict:
    return {"spo2_avg": _dig(data, "averageSpO2")}


def training_status_metrics(data: Any) -> dict:
    devices = _dig(data, "mostRecentTrainingStatus", "latestTrainingStatusData") or {}
    entries = list(devices.values())
    entry = next((e for e in entries if e.get("primaryTrainingDevice")), None) or (
        entries[0] if entries else {}
    )
    phrase = _dig(entry, "trainingStatusFeedbackPhrase")
    load = _dig(entry, "acuteTrainingLoadDTO")
    return {
        "training_status": re.sub(r"_\d+$", "", phrase) if phrase else None,
        "garmin_acwr": _dig(load, "dailyAcuteChronicWorkloadRatio"),
        "garmin_acute_load": _dig(load, "dailyTrainingLoadAcute"),
    }


def running_zone_floors(data: Any) -> Optional[list[int]]:
    """Lowest bpm of running zones 1-5 as set on the watch."""
    zones = data if isinstance(data, list) else []
    chosen = next((z for z in zones if z.get("sport") == "RUNNING"), None) or next(
        (z for z in zones if z.get("sport") == "DEFAULT"), None
    )
    floors = [_dig(chosen, f"zone{n}Floor") for n in range(1, 6)]
    return floors if all(floors) and floors == sorted(floors) else None


def zone_range(floors: list[int], zone: int) -> str:
    if zone >= len(floors):
        return f"từ {floors[-1]} bpm"
    return f"{floors[zone - 1]}-{floors[zone] - 1} bpm"


def format_zone_table(floors: list[int]) -> str:
    return "\n".join(f"  Z{n}: {zone_range(floors, n)}" for n in range(1, 6))


def add_zone_ranges(structure: str, floors: Optional[list[int]]) -> str:
    """Write the watch's heart rate range next to each zone in a workout."""
    if not floors:
        return structure
    return re.sub(
        r"Z([1-5])", lambda m: f"Z{m[1]} ({zone_range(floors, int(m[1]))})", structure
    )


def format_recovery(metrics: Optional[dict], runalyze: Optional[dict] = None) -> str:
    """One line on how the athlete recovered, naming the source when Garmin is missing."""
    m = metrics or {}
    r = runalyze or {}
    parts = []
    if m.get("training_status"):
        status = m["training_status"]
        parts.append(f"Trạng thái tập: {_STATUS_LABELS.get(status, status)}")
    if m.get("training_readiness_score") is not None:
        parts.append(f"Readiness {m['training_readiness_score']}/100")
    if m.get("hrv_last_night") is not None:
        low, high = m.get("hrv_baseline_low"), m.get("hrv_baseline_high")
        base = f" (nền {low:g}-{high:g})" if low and high else ""
        parts.append(f"HRV đêm qua {m['hrv_last_night']:g} ms{base}")
    elif r.get("hrv_last") is not None:
        parts.append(f"HRV đêm qua {r['hrv_last']:g} ms (từ Runalyze)")
    if m.get("sleep_duration_sec"):
        hours, minutes = divmod(int(m["sleep_duration_sec"]) // 60, 60)
        score = f", điểm {m['sleep_score']}" if m.get("sleep_score") else ""
        parts.append(f"Ngủ {hours}g{minutes:02d}{score}")
    elif r.get("sleep_duration_min"):
        hours, minutes = divmod(int(r["sleep_duration_min"]), 60)
        parts.append(f"Ngủ {hours}g{minutes:02d} (từ Runalyze)")
    if m.get("body_battery_morning") is not None:
        parts.append(f"Body Battery lúc dậy {m['body_battery_morning']}")
    if (m.get("recovery_time_min") or 0) >= 60:
        parts.append(f"Cần hồi phục thêm {m['recovery_time_min'] / 60:.0f} giờ")
    return " | ".join(parts)


# --- workouts --------------------------------------------------------------


def _step_text(step: dict) -> tuple[str, float]:
    kind = _dig(step, "stepType", "stepTypeKey") or "interval"
    condition = _dig(step, "endCondition", "conditionTypeKey")
    value = step.get("endConditionValue") or 0
    zone = step.get("zoneNumber")
    zone_text = f" Z{zone}" if zone else ""
    label = _STEP_LABELS.get(kind, kind)
    if condition == "time" and value:
        minutes = value / 60
        length = f"{minutes:g}'" if minutes >= 1 else f"{value:g} giây"
        return f"{length} {label}{zone_text}", minutes
    if condition == "distance" and value:
        length = f"{value / 1000:g} km" if value >= 1000 else f"{value:g} m"
        # Rough duration at 6:00/km, only used to size the session.
        return f"{length} {label}{zone_text}", value / 1000 * 6
    return f"{label}{zone_text} tới khi bấm lap", _OPEN_STEP_MIN


def _describe_steps(steps: list[dict]) -> tuple[str, float]:
    texts, total = [], 0.0
    for step in steps:
        if step.get("workoutSteps"):
            inner, minutes = _describe_steps(step["workoutSteps"])
            times = int(step.get("numberOfIterations") or 1)
            texts.append(f"{times}×({inner.replace(' → ', ' + ')})")
            total += minutes * times
        else:
            text, minutes = _step_text(step)
            texts.append(text)
            total += minutes
    return " → ".join(texts), total


def classify_workout(title: str) -> str:
    lowered = title.lower()
    return next((kind for key, kind in _TYPE_RULES if key in lowered), "Easy")


def normalize_workout(title: str, detail: Optional[dict]) -> dict:
    """Return the structure, duration and type of a Garmin workout."""
    steps = [
        step
        for segment in _dig(detail, "workoutSegments") or []
        for step in segment.get("workoutSteps") or []
    ]
    structure, minutes = _describe_steps(steps)
    return {
        "title": title,
        "workout_type": classify_workout(title),
        "structure": structure,
        "duration_min": round(minutes) or None,
    }
