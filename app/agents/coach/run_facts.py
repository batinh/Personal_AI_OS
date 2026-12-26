"""Plain facts of one run for prompts and tools: totals first, then laps.

A lap can be any length (warm-up, one repetition, a pause), so it is never called a
kilometre and the totals always come from the activity itself.
"""

METERS_PER_KM = 1000


def format_pace(min_per_km: float) -> str:
    """5.995 -> '6:00'."""
    minutes, seconds = divmod(round(min_per_km * 60), 60)
    return f"{minutes}:{seconds:02d}"


def _format_duration(seconds: float) -> str:
    hours, rest = divmod(round(seconds), 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def format_totals(meta: dict) -> str:
    distance_km = (meta.get("distance") or 0) / METERS_PER_KM
    seconds = meta.get("moving_time") or 0
    parts = []
    if distance_km:
        parts.append(f"{distance_km:.2f} km")
    if seconds:
        parts.append(f"thời gian {_format_duration(seconds)}")
    if distance_km and seconds:
        parts.append(f"Pace TB {format_pace(seconds / 60 / distance_km)}/km")
    if meta.get("average_heartrate"):
        parts.append(f"HR TB {round(meta['average_heartrate'])} bpm")
    if meta.get("max_heartrate"):
        parts.append(f"HR max {round(meta['max_heartrate'])} bpm")
    return " | ".join(parts)


def format_laps(meta: dict) -> str:
    lines = []
    for lap in meta.get("splits") or []:
        parts = []
        if lap.get("distance_km"):
            parts.append(f"{lap['distance_km']:.2f} km")
        if lap.get("pace"):
            parts.append(f"Pace {format_pace(METERS_PER_KM / lap['pace'] / 60)}/km")
        if lap.get("hr"):
            parts.append(f"HR {int(lap['hr'])}")
        lines.append(f"Lap {lap.get('km', '?')}: {' | '.join(parts)}")
    return "\n".join(lines)


def format_run_facts(meta: dict) -> str:
    laps = format_laps(meta)
    lap_block = (
        f"Các lap (dài ngắn khác nhau, không phải từng km):\n{laps}" if laps else ""
    )
    totals = format_totals(meta)
    total_line = f"TỔNG BUỔI CHẠY: {totals}" if totals else ""
    return "\n".join(part for part in (total_line, lap_block) if part)
