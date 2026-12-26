"""Run totals must come from the activity, and laps must not look like kilometres."""

from app.agents.coach.run_facts import format_laps, format_pace, format_run_facts

_EASY_RUN = {
    "distance": 5010.0,
    "moving_time": 1801,
    "average_heartrate": 143,
    "max_heartrate": 171,
    "splits": [
        {"km": 1, "pace": 2.577, "hr": 125},
        {"km": 7, "distance_km": 0.05, "pace": 6.0, "hr": 171},
    ],
}


def test_pace_uses_minutes_and_seconds():
    assert format_pace(5.995) == "6:00"
    assert format_pace(4.76) == "4:46"


def test_totals_state_real_distance_and_average_hr():
    text = format_run_facts(_EASY_RUN)
    assert text.startswith(
        "TỔNG BUỔI CHẠY: 5.01 km | thời gian 30:01 | Pace TB 5:59/km"
        " | HR TB 143 bpm | HR max 171 bpm"
    )


def test_laps_are_not_called_kilometres():
    lines = format_laps(_EASY_RUN).splitlines()
    assert lines[0] == "Lap 1: Pace 6:28/km | HR 125"
    assert lines[1] == "Lap 7: 0.05 km | Pace 2:47/km | HR 171"


def test_empty_when_nothing_is_known():
    assert format_run_facts({}) == ""
