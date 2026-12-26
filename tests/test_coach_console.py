"""The console and Telegram must show the coach the same athlete."""

import json
import re
from datetime import date, timedelta
from html import unescape
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.agents.coach import garmin_client, planning_tools, setup_flow
from app.agents.coach.utils import describe_habits
from app.core import config as config_module
from app.core import database
from app.core.admin_auth import verify_admin
from app.core.form_merge import merge_form
from app.core.races import format_countdown
from app.main import app
from app.routers import coach_console, console

TODAY = date.today()
RACE_DAY = (TODAY + timedelta(days=22)).isoformat()
LATER = (TODAY + timedelta(days=78)).isoformat()
RACE = {
    "name": "HCMC Marathon",
    "date": RACE_DAY,
    "distance_km": 42.2,
    "target_time_min": 255,
    "priority": "A",
}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "ui.db"))
    monkeypatch.setattr(config_module, "CONFIG_PATH", str(tmp_path / "config.json"))
    monkeypatch.setattr(config_module, "_config_cache", {})
    database.init_db()
    config_module.save_config(
        {
            "race_date": RACE_DAY,
            "race_distance_km": 42.2,
            "race_target_time_min": 255,
            "races": [RACE],
            "current_goal": "HCMC Marathon",
            "system_instruction": "Dòng 1\r\nDòng 2",
            "lthr_bpm": 164,
            "max_hr": 185,
            "rest_hr": 49,
            "gender": "male",
            "model_name": "m",
            "email_config": {"enabled": True, "smtp_port": 587},
            "scheduler": {"briefing_time": "05:00"},
            "setup": {"training_days_per_week": 5, "preferred_rest_days": [0]},
            "garmin": {"enabled": True},
        }
    )
    monkeypatch.setattr(coach_console, "get_primary_user_id", lambda: "u1")
    monkeypatch.setattr(console, "reload_scheduler", lambda: None)
    app.dependency_overrides[verify_admin] = lambda: "admin"
    yield TestClient(app)
    app.dependency_overrides.pop(verify_admin)


def _seen_by_coach() -> str:
    return format_countdown(config_module.load_config(), TODAY)


def _race(**changes) -> dict:
    form = {
        "name": "HCMC Marathon",
        "date": RACE_DAY,
        "distance_km": 42.2,
        "goal_time": "4:15",
        "priority": "A",
        "original_date": RACE_DAY,
    }
    return {**form, **changes}


def _settings_form(client) -> dict:
    page = client.get("/console?tab=settings").text
    loaded = unescape(re.search(r'name="loaded_json" value="([^"]*)"', page)[1])
    values = json.loads(loaded)
    is_email_on = values.pop("email_enabled")
    return {
        **values,
        "loaded_json": loaded,
        **({"email_enabled": "on"} if is_email_on else {}),
    }


# --- races -----------------------------------------------------------------


def test_goal_changed_in_the_console_reaches_the_coach(client):
    state = client.put("/console/coach/races", json=_race(goal_time="4:35")).json()
    assert state["races"][0]["goal_time"] == "4:35"
    assert "mục tiêu 4:35" in _seen_by_coach() and "4:15" not in _seen_by_coach()
    assert config_module.load_config()["race_target_time_min"] == 275


def test_goal_can_be_cleared(client):
    client.put("/console/coach/races", json=_race(goal_time=""))
    assert "chưa chốt" in _seen_by_coach()


def test_moved_race_leaves_nothing_behind_and_survives_chat(client):
    client.put("/console/coach/races", json=_race(date=LATER))
    planning_tools.save_race(
        "Giải phụ", (TODAY + timedelta(days=43)).isoformat(), 21.1, "B"
    )
    config = config_module.load_config()
    assert config["race_date"] == LATER
    assert RACE_DAY not in {r["date"] for r in config["races"]}


def test_deleted_race_does_not_come_back(client):
    assert client.delete(f"/console/coach/races/{RACE_DAY}").json()["races"] == []
    assert config_module.load_config()["race_date"] == ""
    assert client.delete(f"/console/coach/races/{RACE_DAY}").status_code == 404


@pytest.mark.parametrize(
    "changes,status",
    [
        ({"date": "2020-01-01"}, 422),
        ({"distance_km": 0}, 422),
        ({"goal_time": "abc"}, 422),
        ({"priority": "Z"}, 422),
        ({"original_date": None}, 409),
    ],
)
def test_bad_race_changes_nothing(client, changes, status):
    before = _seen_by_coach()
    response = client.put("/console/coach/races", json=_race(**changes))
    assert response.status_code == status and _seen_by_coach() == before


def test_telegram_setup_updates_the_same_calendar(client):
    setup_flow.finalize_setup(
        "u1",
        {
            "race_date": LATER,
            "race_distance_km": 21.1,
            "race_target_time_min": 120,
            "training_days_per_week": 4,
            "preferred_rest_days": [4],
        },
    )
    config = config_module.load_config()
    assert config["race_date"] == LATER and config["race_target_time_min"] == 120
    assert "[giải phụ] HCMC Marathon" in _seen_by_coach()
    assert describe_habits(config) == "khoảng 4 buổi mỗi tuần; thích nghỉ thứ Sáu"


# --- profile and settings --------------------------------------------------


def test_profile_saves_only_edited_fields_and_reports_conflicts(client):
    loaded = client.get("/console/coach/state").json()["profile"]
    config_module.update_config(lambda c: {**c, "lthr_bpm": 170, "rest_hr": 50})
    submitted = {**loaded, "lthr_bpm": 160, "max_hr": 188, "preferred_rest_days": [2]}
    reply = client.put(
        "/console/coach/profile", json={"loaded": loaded, "submitted": submitted}
    ).json()
    config = config_module.load_config()
    assert reply["conflicts"] == ["lthr_bpm"] and config["lthr_bpm"] == 170
    assert config["max_hr"] == 188 and config["rest_hr"] == 50
    assert config["setup"]["preferred_rest_days"] == [2]


def test_maintenance_goal_applies_only_without_a_race(client):
    def save(goal):
        loaded = client.get("/console/coach/state").json()["profile"]
        client.put(
            "/console/coach/profile",
            json={"loaded": loaded, "submitted": {"maintenance_goal": goal}},
        )
        return config_module.load_config()["current_goal"]

    assert save("Chạy cho khỏe") == "HCMC Marathon"
    client.delete(f"/console/coach/races/{RACE_DAY}")
    assert save("Chạy cho khỏe") == "Chạy cho khỏe"


def test_saving_untouched_settings_changes_nothing(client):
    before = config_module.load_config()
    response = client.post(
        "/console/save", data=_settings_form(client), follow_redirects=False
    )
    assert "saved=1" in response.headers["location"]
    assert config_module.load_config() == before


def test_stale_settings_page_cannot_undo_chat_changes(client):
    stale = _settings_form(client)
    planning_tools.save_race("HCMC Marathon", RACE_DAY, 42.2, "A", 275)
    client.post("/console/save", data={**stale, "backup_time": "03:00"})
    config = config_module.load_config()
    assert "4:35" in config["current_goal"] and "4:35" in _seen_by_coach()
    assert config["scheduler"]["backup_time"] == "03:00"


def test_settings_conflict_is_named_on_the_page(client):
    stale = _settings_form(client)
    config_module.update_config(lambda c: {**c, "user_profile": "mới"})
    page = client.post("/console/save", data={**stale, "user_profile": "cũ"}).text
    assert "Chưa lưu: Giới thiệu về bạn" in page
    assert config_module.load_config()["user_profile"] == "mới"


def test_email_can_be_turned_off_without_losing_smtp(client):
    form = _settings_form(client)
    del form["email_enabled"]
    client.post("/console/save", data=form)
    assert config_module.load_config()["email_config"] == {
        "enabled": False,
        "smtp_port": 587,
    }


def test_merge_ignores_browser_line_endings():
    result = merge_form({"t": "a\nb"}, {"t": "a\r\nb"}, {"t": "a\nb"})
    assert result.changes == {} and result.conflicts == []


# --- Garmin switch ---------------------------------------------------------


def test_garmin_switch_really_stops_the_sync(client):
    state = client.put("/console/coach/garmin", json={"enabled": False}).json()
    assert state["garmin"]["enabled"] is False
    garmin = garmin_client.GarminClient()
    with patch.object(garmin, "_get_client") as login:
        assert garmin.fetch_and_store_daily_metrics("u1") is False
        with pytest.raises(RuntimeError):
            garmin.read("get_training_plans")
    login.assert_not_called()
    assert client.post("/console/coach/garmin/sync").status_code == 409


def test_failed_sync_is_reported(client):
    with patch.object(coach_console, "_sync_now", side_effect=RuntimeError("x")):
        response = client.post("/console/coach/garmin/sync")
    assert response.status_code == 502 and "dữ liệu đã lưu" in response.json()["detail"]


def test_coach_tab_requires_login(client):
    app.dependency_overrides.pop(verify_admin)
    try:
        for method, path in (("GET", "state"), ("PUT", "races"), ("PUT", "garmin")):
            assert client.request(method, f"/console/coach/{path}").status_code == 401
    finally:
        app.dependency_overrides[verify_admin] = lambda: "admin"


def test_page_shows_one_place_for_races(client):
    page = client.get("/console?tab=coach").text
    assert 'id="raceForm"' in page and 'name="race_date"' not in page
    assert "Sub 1:45 HM" not in page
