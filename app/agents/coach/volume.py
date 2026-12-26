"""Weekly volume guidance from what the athlete really ran. Pure functions, no I/O."""

from datetime import date
from typing import NamedTuple, Optional

from app.core.races import HALF_MARATHON_KM, MARATHON_KM, recovery_days_after

# Share of peak volume by full weeks between the plan week and race week.
_TAPER_FACTORS = {0: 0.25, 1: 0.50, 2: 0.75}
_HIGH_ACWR = 1.4
_RECOVERY_FACTOR = 0.5
_PEAK_WEEKS = 2
_RECENT_WEEKS = 4


class VolumeGuide(NamedTuple):
    km: float
    reason: str
    is_taper: bool


def _taper_weeks(distance_km: float) -> int:
    if distance_km >= MARATHON_KM:
        return 3
    return 2 if distance_km >= HALF_MARATHON_KM else 1


def suggest_weekly_volume(
    weekly_totals: list[float],
    acwr: float,
    week_start: date,
    race_date: Optional[date],
    race_distance_km: float,
    fallback_km: float,
) -> VolumeGuide:
    """Suggest a starting point for the week, to be adjusted to the athlete.

    weekly_totals: km of the latest completed weeks, newest first.
    """
    ran = [km for km in weekly_totals if km > 0]
    recent_weeks = ran[:_RECENT_WEEKS] or [fallback_km]
    recent = sum(recent_weeks) / len(recent_weeks)
    peak_weeks = sorted(ran, reverse=True)[:_PEAK_WEEKS] or [fallback_km]
    peak = sum(peak_weeks) / len(peak_weeks)

    if race_date is not None:
        days_to_race = (race_date - week_start).days
        weeks_out = days_to_race // 7
        if 0 <= weeks_out < _taper_weeks(race_distance_km):
            factor = _TAPER_FACTORS[weeks_out]
            note = ", chưa tính cự ly giải" if weeks_out == 0 else ""
            return VolumeGuide(
                round(peak * factor, 1),
                f"taper {factor:.0%} của mức đỉnh gần đây {peak:.0f} km{note}",
                True,
            )
        if -recovery_days_after(race_distance_km) <= days_to_race < 0:
            return VolumeGuide(
                round(peak * _RECOVERY_FACTOR, 1), "hồi phục sau giải", False
            )
    if acwr > _HIGH_ACWR:
        return VolumeGuide(
            round(recent * 0.9, 1),
            f"giảm nhẹ so với trung bình {recent:.0f} km vì tải đang tăng nhanh",
            False,
        )
    return VolumeGuide(
        round(recent * 1.1, 1), f"trung bình các tuần gần đây {recent:.0f} km", False
    )
