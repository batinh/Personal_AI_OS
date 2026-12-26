"""Race calendar stored in config.json.

``config["races"]`` holds every race the athlete mentions. The top-level ``race_*``
fields hold the race being trained for, which is what the coaching flows read.
All functions are pure: they return new dicts and never mutate their input.
"""

from datetime import date
from typing import Optional

MARATHON_KM = 42.0
HALF_MARATHON_KM = 21.0
TARGET_PRIORITY = "A"
DEFAULT_RACE_NAME = "Giải mục tiêu"
PRIORITIES = ("A", "B", "C")
MIN_RACE_KM = 1.0
MAX_RACE_KM = 200.0


def parse_race_date(value: object) -> Optional[date]:
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None


def recovery_days_after(distance_km: float) -> int:
    """Days of easy running after a race before normal training resumes."""
    if distance_km >= MARATHON_KM:
        return 21
    if distance_km >= HALF_MARATHON_KM:
        return 10
    return 5


def format_goal_time(minutes: Optional[int]) -> str:
    return f"{minutes // 60}:{minutes % 60:02d}" if minutes else ""


def has_upcoming_race(config: dict, today: date) -> bool:
    race_day = parse_race_date(config.get("race_date"))
    return race_day is not None and race_day >= today


def upcoming_races(config: dict, today: date) -> list[dict]:
    """Future races sorted by date, including the race currently trained for."""
    races = [dict(r) for r in config.get("races") or []]
    if has_upcoming_race(config, today) and not any(
        r["date"] == config["race_date"] for r in races
    ):
        races.append(
            {
                "name": DEFAULT_RACE_NAME,
                "date": config["race_date"],
                "distance_km": float(config.get("race_distance_km") or 21.1),
                "target_time_min": config.get("race_target_time_min"),
                "priority": TARGET_PRIORITY,
            }
        )
    future = [r for r in races if (parse_race_date(r["date"]) or date.min) >= today]
    return sorted(future, key=lambda r: r["date"])


def select_target_race(races: list[dict]) -> Optional[dict]:
    """The nearest A race, or the nearest race of any priority."""
    main = [r for r in races if r.get("priority") == TARGET_PRIORITY]
    return min(main or races, key=lambda r: r["date"], default=None)


def describe_race(race: dict) -> str:
    goal = format_goal_time(race.get("target_time_min"))
    race_day = parse_race_date(race["date"])
    day_text = race_day.strftime("%d/%m/%Y") if race_day else race["date"]
    goal_text = f"mục tiêu {goal}" if goal else "chưa chốt mục tiêu thời gian"
    return f"{race['name']} ({race['distance_km']:g} km) ngày {day_text}, {goal_text}"


def build_race(
    name: str,
    race_date: str,
    distance_km: float,
    priority: str,
    target_time_min: Optional[int],
    today: date,
) -> dict:
    """Validate race details from any surface. Raises ValueError in Vietnamese."""
    race_day = parse_race_date(race_date)
    if race_day is None:
        raise ValueError("ngày giải phải có dạng YYYY-MM-DD")
    if race_day < today:
        raise ValueError(f"ngày {race_day:%d/%m/%Y} đã qua")
    if not MIN_RACE_KM <= float(distance_km) <= MAX_RACE_KM:
        raise ValueError("cự ly phải từ 1 đến 200 km")
    if priority.upper() not in PRIORITIES:
        raise ValueError("mức ưu tiên phải là A, B hoặc C")
    return {
        "name": name.strip() or DEFAULT_RACE_NAME,
        "date": race_day.isoformat(),
        "distance_km": float(distance_km),
        "target_time_min": target_time_min or None,
        "priority": priority.upper(),
    }


def _with_target(config: dict, race: Optional[dict]) -> dict:
    if race is None:
        return {
            **config,
            "race_date": "",
            "race_target_time_min": None,
            "current_goal": "",
        }
    return {
        **config,
        "race_date": race["date"],
        "race_distance_km": race["distance_km"],
        "race_target_time_min": race.get("target_time_min"),
        "current_goal": describe_race(race),
    }


def add_race(config: dict, race: dict, today: date) -> dict:
    """Add a race, or replace the one on the same date, and pick the target again."""
    others = [r for r in upcoming_races(config, today) if r["date"] != race["date"]]
    races = sorted([*others, dict(race)], key=lambda r: r["date"])
    return _with_target({**config, "races": races}, select_target_race(races))


def drop_race(config: dict, race_date: str, today: date) -> dict:
    """Remove the race on ``race_date`` and pick the target again."""
    races = [r for r in upcoming_races(config, today) if r["date"] != race_date]
    return _with_target({**config, "races": races}, select_target_race(races))


def set_main_race(config: dict, race: dict, today: date) -> dict:
    """Make ``race`` the only A race. Other A races stay on the calendar as B."""
    races = [
        {**r, "priority": "B"} if r.get("priority") == TARGET_PRIORITY else r
        for r in upcoming_races(config, today)
    ]
    main = {**race, "priority": TARGET_PRIORITY}
    others = {**config, "races": races, "race_date": ""}
    return add_race(others, main, today)


def roll_to_next_race(config: dict, today: date) -> dict:
    """Once the target race has passed, train for the next one on the calendar."""
    if has_upcoming_race(config, today):
        return config
    next_race = select_target_race(upcoming_races(config, today))
    return _with_target(config, next_race) if next_race else config


def format_countdown(config: dict, today: date) -> str:
    """Vietnamese goal line for prompts. Never counts down to a past race."""
    races = upcoming_races(config, today)
    if not races:
        return (
            "Chưa có giải sắp tới. Duy trì thể lực; khi hợp ngữ cảnh, "
            "hỏi VĐV muốn hướng tới điều gì tiếp theo."
        )
    lines = []
    for race in races:
        days = (date.fromisoformat(race["date"]) - today).days
        role = "GIẢI CHÍNH" if race["date"] == config.get("race_date") else "giải phụ"
        when = "hôm nay" if days == 0 else f"còn {days} ngày"
        lines.append(f"[{role}] {describe_race(race)} ({when})")
    return "; ".join(lines)
