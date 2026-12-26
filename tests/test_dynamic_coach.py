"""Race calendar, chat planning tools and athlete-led weekly plans."""

import json
import sqlite3
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.agents.coach import planning_tools, tools
from app.agents.coach.flows import weekly_plan_generation as wpg
from app.agents.coach.receipts import (
    format_receipts,
    start_receipts,
    strip_claimed_receipts,
)
from app.agents.coach.schemas import WeeklyPlanResult, WorkoutDay
from app.agents.coach.volume import suggest_weekly_volume
from app.core import config as config_module
from app.core import database
from app.core.races import add_race, drop_race, format_countdown, roll_to_next_race

TODAY = date(2026, 12, 26)
FM = {
    "name": "FM",
    "date": "2027-01-17",
    "distance_km": 42.2,
    "target_time_min": None,
    "priority": "A",
}
TUNE_UP = {**FM, "name": "Tune-up", "date": "2027-01-03", "priority": "B"}
USER = "u1"


@pytest.fixture
def coach_env(tmp_path, monkeypatch):
    """Real SQLite and config files, no Telegram and no Gemini."""
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "coach.db"))
    monkeypatch.setattr(config_module, "CONFIG_PATH", str(tmp_path / "config.json"))
    monkeypatch.setattr(config_module, "_config_cache", {})
    database.init_db()
    config_module.save_config(
        {"race_date": "2026-07-19", "race_distance_km": 42.2, "max_hr": 185}
    )
    monkeypatch.setattr(planning_tools, "get_primary_user_id", lambda: USER)
    monkeypatch.setattr(wpg, "get_primary_user_id", lambda: USER)
    with patch.object(wpg, "send_telegram_msg") as send:
        yield SimpleNamespace(send=send)


def _next_monday() -> date:
    today = date.today()
    return today + timedelta(days=7 - today.weekday())


def _draft(monday: date, km: float = 8.0) -> WeeklyPlanResult:
    days = [
        WorkoutDay(
            date=(monday + timedelta(days=i)).isoformat(),
            workout_type="Easy",
            title=f"AI {i}",
            description="",
            target_distance_km=km,
        )
        for i in range(7)
    ]
    return WeeklyPlanResult(
        week_start_date=monday.isoformat(),
        week_total_km=1,
        training_rationale="",
        acwr_projection=1.0,
        days=days,
        adaptations_made=[],
    )


def _titles(monday: date) -> dict[str, str]:
    with database.get_db() as db:
        rows = db.execute(
            "SELECT date, workout_title FROM training_plans WHERE date >= ?",
            (monday.isoformat(),),
        ).fetchall()
    return {r["date"]: r["workout_title"] for r in rows}


# --- race calendar ---------------------------------------------------------


def test_past_race_is_replaced_by_the_new_one():
    config = add_race({"race_date": "2026-07-19"}, FM, TODAY)
    assert config["race_date"] == "2027-01-17"
    assert [r["date"] for r in config["races"]] == ["2027-01-17"]


def test_tune_up_race_does_not_replace_the_main_race():
    config = add_race(add_race({}, FM, TODAY), TUNE_UP, TODAY)
    assert config["race_date"] == "2027-01-17"
    assert "Tune-up" in format_countdown(config, TODAY)


def test_target_rolls_over_once_the_race_has_passed():
    later = {**FM, "name": "Next", "date": "2027-04-11"}
    config = add_race(add_race({}, FM, TODAY), later, TODAY)
    assert roll_to_next_race(config, date(2027, 1, 17))["race_date"] == "2027-01-17"
    assert roll_to_next_race(config, date(2027, 1, 18))["race_date"] == "2027-04-11"


def test_removing_the_only_race_leaves_no_countdown():
    config = drop_race(add_race({}, FM, TODAY), "2027-01-17", TODAY)
    assert config["race_date"] == ""
    assert "Chưa có giải" in format_countdown(config, TODAY)


def test_countdown_never_counts_to_a_past_race():
    text = format_countdown({"race_date": "2026-07-19"}, TODAY)
    assert "Chưa có giải" in text and "còn" not in text


def test_race_changes_do_not_mutate_the_input():
    original = {"race_date": "2027-01-17", "races": [dict(FM)]}
    snapshot = json.dumps(original)
    add_race(original, TUNE_UP, TODAY)
    drop_race(original, "2027-01-17", TODAY)
    assert json.dumps(original) == snapshot


# --- race tools ------------------------------------------------------------


def test_save_race_persists_and_leaves_a_receipt(coach_env):
    race_day = (date.today() + timedelta(days=22)).isoformat()
    receipts = start_receipts()
    reply = planning_tools.save_race("FM", race_day, 42.2)
    assert reply.startswith("✅") and len(receipts) == 1
    assert config_module.load_config()["race_date"] == race_day


def test_changing_only_the_goal_time_keeps_the_race(coach_env):
    race_day = (date.today() + timedelta(days=22)).isoformat()
    planning_tools.save_race("FM", race_day, 42.2)
    planning_tools.save_race("FM", race_day, 42.2, target_time_min=275)
    config = config_module.load_config()
    assert config["race_target_time_min"] == 275 and len(config["races"]) == 1
    planning_tools.save_race("FM", race_day, 42.2)
    assert config_module.load_config()["race_target_time_min"] == 275
    planning_tools.save_race("FM", race_day, 42.2, target_time_min=0)
    assert config_module.load_config()["race_target_time_min"] is None


@pytest.mark.parametrize(
    "race_day,km,priority",
    [("2020-01-17", 42.2, "A"), ("17/01", 42.2, "A"), ("2999-01-17", 0, "A")],
)
def test_invalid_race_is_not_saved_and_has_no_receipt(
    coach_env, race_day, km, priority
):
    receipts = start_receipts()
    assert planning_tools.save_race("FM", race_day, km, priority).startswith("❌")
    assert receipts == []
    assert config_module.load_config()["race_date"] == "2026-07-19"


def test_remove_unknown_race_is_refused(coach_env):
    receipts = start_receipts()
    assert planning_tools.remove_race("2999-01-01").startswith("❌")
    assert receipts == []


# --- volume guide ----------------------------------------------------------


@pytest.mark.parametrize(
    "monday,factor",
    [
        (date(2026, 12, 28), 0.75),
        (date(2027, 1, 4), 0.50),
        (date(2027, 1, 11), 0.25),
    ],
)
def test_marathon_taper_follows_real_peak_volume(monday, factor):
    guide = suggest_weekly_volume(
        [46, 19, 55, 25], 1.0, monday, date(2027, 1, 17), 42.2, 40
    )
    assert guide.is_taper and guide.km == round(50.5 * factor, 1)


def test_week_after_the_race_is_recovery():
    guide = suggest_weekly_volume(
        [50, 50], 1.6, date(2027, 1, 18), date(2027, 1, 17), 42.2, 40
    )
    assert guide.km == 25 and "hồi phục" in guide.reason


def test_volume_uses_fallback_without_history():
    assert suggest_weekly_volume([], 1.0, TODAY, None, 21.1, 40).km == 44


# --- weekly plan -----------------------------------------------------------


def test_request_reaches_the_prompt_and_replaces_the_week(coach_env):
    monday = _next_monday()
    with patch.object(
        wpg, "_call_gemini_for_plan", return_value=_draft(monday)
    ) as call:
        assert wpg.generate_weekly_plan(USER, {}, week_start=monday.isoformat())
        assert not wpg.generate_weekly_plan(USER, {}, week_start=monday.isoformat())
        receipts = start_receipts()
        reply = planning_tools.rebuild_weekly_plan(
            "thứ Tư đi công tác", monday.isoformat()
        )
    assert reply.startswith("✅") and "56" in receipts[0]
    assert "thứ Tư đi công tác" in call.call_args.args[1]
    assert call.call_count == 2


def test_scheduled_plan_keeps_days_arranged_in_chat(coach_env):
    monday = _next_monday()
    wednesday = (monday + timedelta(days=2)).isoformat()
    tools.set_workout_plan(USER, wednesday, "Bơi với con", "", "CrossTraining", 0)
    with patch.object(wpg, "_call_gemini_for_plan", return_value=_draft(monday)):
        plan = wpg.generate_weekly_plan(USER, {}, week_start=monday.isoformat())
    assert _titles(monday)[wednesday] == "Bơi với con"
    assert len(_titles(monday)) == 7 and plan.week_total_km == 48


def test_rebuild_does_not_rewrite_completed_days(coach_env):
    monday = _next_monday()
    database.update_daily_plan(USER, monday.isoformat(), "Đã xong", "", "Completed")
    with patch.object(wpg, "_call_gemini_for_plan", return_value=_draft(monday)):
        planning_tools.rebuild_weekly_plan("nhẹ hơn", monday.isoformat())
    assert _titles(monday)[monday.isoformat()] == "Đã xong"


@pytest.mark.parametrize("failure", ["model", "database"])
def test_failed_rebuild_reports_failure_and_keeps_old_days(coach_env, failure):
    monday = _next_monday()
    day = monday.isoformat()
    tools.set_workout_plan(USER, day, "Lịch cũ", "")
    receipts = start_receipts()
    draft = None if failure == "model" else _draft(monday)
    write = patch.object(
        wpg, "_write_plan_to_training_plans", side_effect=sqlite3.OperationalError
    )
    with patch.object(wpg, "_call_gemini_for_plan", return_value=draft), write:
        reply = planning_tools.rebuild_weekly_plan("đổi", day)
    assert reply.startswith("❌") and receipts == []
    assert _titles(monday)[day] == "Lịch cũ"


def test_rest_day_clears_the_old_distance(coach_env):
    day = _next_monday().isoformat()
    tools.set_workout_plan(USER, day, "Long run", "", "LongRun", 21.0)
    tools.set_workout_plan(USER, day, "Nghỉ", "", "Rest", 0)
    assert database.get_planned_weekly_volume(USER, day) == 0


# --- chat ------------------------------------------------------------------


@pytest.mark.parametrize(
    "text", ["Cập nhật plan mới nhất dựa vào garmin data", "doi lich giup toi", "ok"]
)
def test_every_request_can_change_the_plan(coach_env, text):
    """Regression: 'Cập nhật plan' used to reach the model without write tools."""
    from app.agents.coach import agent

    with patch.object(agent, "client") as client, patch.object(
        agent, "_run_agentic_loop", return_value="Rồi nhé 💾 Đã lưu: bịa"
    ), patch.object(agent, "types") as types, patch.object(
        agent, "send_telegram_msg"
    ) as send, patch.object(
        agent, "send_typing_action"
    ):
        agent.handle_telegram_chat(USER, text, config_module.load_config())
    assert client.chats.create.called
    offered = types.GenerateContentConfig.call_args.kwargs["tools"]
    assert {
        planning_tools.save_race,
        planning_tools.rebuild_weekly_plan,
        tools.set_workout_plan,
    } <= set(offered)
    assert send.call_args.args[1] == "Rồi nhé"


def test_receipts_are_shown_only_for_real_changes():
    assert format_receipts([]) == ""
    assert "- A" in format_receipts(["A"])
    assert strip_claimed_receipts("Xong 💾 Đã lưu: X") == "Xong"
