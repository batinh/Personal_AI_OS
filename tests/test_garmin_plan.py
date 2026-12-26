"""Garmin payloads, the two-layer calendar and the chat tools that change it."""

from datetime import date, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
import pytz

from app.agents.coach import garmin_client, garmin_plan, planning_tools, tools
from app.agents.coach import garmin_topics as topics
from app.agents.coach.flows import weekly_plan_generation as wpg
from app.agents.coach.load_source import prefer_garmin_acwr
from app.agents.coach.receipts import start_receipts
from app.agents.coach.utils import build_hr_zones
from app.core import config as config_module
from app.core import database, plan_store
from app.services import scheduler

USER = "u1"
PLAN_ID = 49
ZONES = [103, 138, 147, 155, 166]
TODAY = date.today()
RACE = TODAY + timedelta(days=22)


def _step(kind, seconds, zone=None):
    return {
        "stepType": {"stepTypeKey": kind},
        "endCondition": {"conditionTypeKey": "time"},
        "endConditionValue": seconds,
        "zoneNumber": zone,
    }


LONG_RUN = {
    "workoutSegments": [
        {
            "workoutSteps": [
                _step("interval", 5400, 2),
                _step("interval", 3600, 3),
                {
                    "stepType": {"stepTypeKey": "cooldown"},
                    "endCondition": {"conditionTypeKey": "lap.button"},
                },
            ]
        }
    ]
}
INTERVALS = {
    "workoutSegments": [
        {
            "workoutSteps": [
                _step("warmup", 600),
                {
                    "numberOfIterations": 4,
                    "workoutSteps": [_step("interval", 480, 4), _step("rest", 90)],
                },
            ]
        }
    ]
}


class FakeGarmin:
    """Answers the three plan methods the way Garmin Connect does."""

    def __init__(self):
        self.workouts = {
            1: ("W13D7-Long Run", 1, LONG_RUN),
            2: ("W14D3-Intervals", 3, INTERVALS),
            3: ("W14D6-Easy Run", 6, {}),
            4: ("W16D7-Marathon", 22, {}),
        }
        self.calls = []

    def read_heart_rate_zones(self):
        floors = dict(zip([f"zone{n}Floor" for n in range(1, 6)], ZONES))
        return [{"sport": "DEFAULT"}, {"sport": "RUNNING", **floors}]

    def read(self, method, *args):
        self.calls.append(method)
        if method == "get_training_plans":
            return {
                "trainingPlanList": [
                    {
                        "trainingPlanId": PLAN_ID,
                        "name": "Marathon",
                        "endDate": f"{RACE}T00:00:00.0",
                        "createDate": "2026-12-12",
                    }
                ]
            }
        if method == "get_workout_by_id":
            return self.workouts[args[0]][2]
        items = [
            {
                "id": 100 + i,
                "itemType": "workout",
                "workoutId": i,
                "title": title,
                "trainingPlanId": PLAN_ID,
                "date": (TODAY + timedelta(days=offset)).isoformat(),
            }
            for i, (title, offset, _) in self.workouts.items()
        ]
        return {
            "calendarItems": [
                *items,
                {**items[0], "id": 9, "trainingPlanId": 1, "title": "Old plan"},
                {
                    "id": 10,
                    "itemType": "event",
                    "isRace": True,
                    "title": "HCMC Marathon",
                    "date": RACE.isoformat(),
                },
            ]
        }


def _day(offset: int) -> str:
    return (TODAY + timedelta(days=offset)).isoformat()


def _title(offset: int) -> str:
    row = database.get_plan_for_date(USER, _day(offset))
    return row["workout_title"] if row else ""


@pytest.fixture
def garmin(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "plan.db"))
    monkeypatch.setattr(config_module, "CONFIG_PATH", str(tmp_path / "config.json"))
    monkeypatch.setattr(config_module, "_config_cache", {})
    database.init_db()
    config_module.save_config(
        {
            "race_date": RACE.isoformat(),
            "race_distance_km": 42.2,
            "race_target_time_min": 255,
        }
    )
    for module in (planning_tools, wpg):
        monkeypatch.setattr(module, "get_primary_user_id", lambda: USER)
    return FakeGarmin()


# --- payloads --------------------------------------------------------------


def test_wellness_fields_are_read_from_where_garmin_puts_them():
    assert topics.hrv_metrics(
        {
            "hrvSummary": {
                "lastNightAvg": 48,
                "weeklyAvg": 46,
                "status": "UNBALANCED",
                "baseline": {"balancedLow": 47, "balancedUpper": 62},
            }
        }
    ) == {
        "hrv_status": "UNBALANCED",
        "hrv_weekly_avg": 46,
        "hrv_last_night": 48,
        "hrv_baseline_low": 47,
        "hrv_baseline_high": 62,
    }
    sleep = topics.sleep_metrics(
        {
            "dailySleepDTO": {
                "sleepTimeSeconds": 24780,
                "deepSleepSeconds": 6000,
                "sleepScores": {"overall": {"value": 77}},
            },
            "sleepBodyBattery": [{"value": 28}, {"value": 92}],
        }
    )
    assert sleep["sleep_score"] == 77 and sleep["body_battery_morning"] == 92
    assert topics.stress_metrics({"avgStressLevel": 27}) == {"stress_avg": 27}
    assert topics.body_battery_metrics(
        [{"charged": 73, "bodyBatteryValuesArray": [[1, 93], [2, 50]]}]
    ) == {"body_battery_evening": 50}


def test_training_status_uses_the_primary_watch():
    def device(primary, phrase, ratio):
        return {
            "primaryTrainingDevice": primary,
            "trainingStatusFeedbackPhrase": phrase,
            "acuteTrainingLoadDTO": {"dailyAcuteChronicWorkloadRatio": ratio},
        }

    data = {
        "mostRecentTrainingStatus": {
            "latestTrainingStatusData": {
                "1": device(False, "DETRAINING_1", 0.4),
                "2": device(True, "MAINTAINING_2", 1.0),
            }
        }
    }
    result = topics.training_status_metrics(data)
    assert result["training_status"] == "MAINTAINING" and result["garmin_acwr"] == 1.0


@pytest.mark.parametrize(
    "normalize",
    [
        topics.readiness_metrics,
        topics.hrv_metrics,
        topics.sleep_metrics,
        topics.body_battery_metrics,
        topics.heart_rate_metrics,
        topics.stress_metrics,
        topics.steps_metrics,
        topics.spo2_metrics,
        topics.training_status_metrics,
    ],
)
def test_empty_payloads_give_none_instead_of_crashing(normalize):
    for empty in (None, {}, []):
        assert set(normalize(empty).values()) == {None}


def test_workout_structure_is_readable():
    long_run = topics.normalize_workout("W13D7-Long Run", LONG_RUN)
    assert long_run["structure"].startswith("90' chạy Z2 → 60' chạy Z3")
    assert long_run["workout_type"] == "LongRun" and long_run["duration_min"] == 160
    intervals = topics.normalize_workout("W14D3-Intervals", INTERVALS)
    assert "4×(8' chạy Z4 + 1.5' nghỉ)" in intervals["structure"]


def test_recovery_line_names_runalyze_when_garmin_is_missing():
    text = topics.format_recovery(None, {"hrv_last": 48, "sleep_duration_min": 413})
    assert "HRV đêm qua 48 ms (từ Runalyze)" in text
    assert "Ngủ 6g53 (từ Runalyze)" in text


def test_one_failing_topic_does_not_hide_or_erase_the_rest(garmin):
    api = MagicMock()
    api.get_hrv_data.side_effect = RuntimeError("boom")
    api.get_heart_rates.return_value = {"restingHeartRate": 48}
    for name in ("get_sleep_data", "get_training_status", "get_stress_data"):
        getattr(api, name).return_value = {}
    api.get_morning_training_readiness.return_value = {"score": 69}
    api.get_body_battery.return_value = api.get_steps_data.return_value = []
    api.get_spo2_data.return_value = None
    database.upsert_garmin_daily_metrics(USER, _day(0), {"hrv_last_night": 48})
    metrics = garmin_client.GarminClient()._collect_metrics(api, TODAY)
    database.upsert_garmin_daily_metrics(USER, _day(0), metrics)
    row = database.get_garmin_daily_metrics(USER, _day(0))
    assert row["resting_hr"] == 48 and row["hrv_last_night"] == 48


def test_only_allowlisted_garmin_methods_can_be_called():
    with pytest.raises(PermissionError):
        garmin_client.GarminClient().read("delete_activity", 1)


def test_garmin_acwr_wins_and_the_app_value_is_the_fallback(garmin):
    own = {"acwr": 1.6, "status": "x"}
    assert prefer_garmin_acwr(USER, own) == own
    database.upsert_garmin_daily_metrics(USER, _day(0), {"garmin_acwr": 1.0})
    assert prefer_garmin_acwr(USER, own)["acwr"] == 1.0


# --- plan sync -------------------------------------------------------------


def test_sync_replaces_invented_days_and_marks_rest_days(garmin):
    database.update_daily_plan(USER, _day(1), "Chạy nhẹ 7km", "", "planned")
    result = garmin_plan.sync_garmin_plan(USER, garmin)
    assert result["workouts"] == 4
    assert _title(1) == "W13D7-Long Run" and _title(2) == "Nghỉ"
    assert _title(22) == "W16D7-Marathon"


def test_sync_reads_details_once_and_is_idempotent(garmin):
    garmin_plan.sync_garmin_plan(USER, garmin)
    garmin.calls.clear()
    assert garmin_plan.sync_garmin_plan(USER, garmin)["updated"] == []
    assert "get_workout_by_id" not in garmin.calls


def test_sync_names_the_race_and_keeps_the_goal(garmin):
    garmin_plan.sync_garmin_plan(USER, garmin)
    config = config_module.load_config()
    assert config["races"][0]["name"] == "HCMC Marathon"
    assert config["race_target_time_min"] == 255


def test_sync_keeps_completed_and_adjusted_days(garmin):
    garmin_plan.sync_garmin_plan(USER, garmin)
    database.update_daily_plan(USER, _day(1), "Đã chạy", "", "Completed")
    planning_tools.move_workout(_day(3), _day(4), "bận")
    garmin_plan.sync_garmin_plan(USER, garmin)
    assert _title(1) == "Đã chạy"
    assert _title(3) == "Nghỉ" and _title(4) == "W14D3-Intervals"


def test_unreadable_garmin_leaves_the_calendar_alone(garmin):
    garmin_plan.sync_garmin_plan(USER, garmin)
    broken = MagicMock()
    broken.read.side_effect = RuntimeError("down")
    with pytest.raises(RuntimeError):
        garmin_plan.sync_garmin_plan(USER, broken)
    assert _title(1) == "W13D7-Long Run"


def test_coach_uses_the_zones_on_the_watch(garmin):
    garmin_plan.sync_garmin_plan(USER, garmin)
    description = database.get_plan_for_date(USER, _day(1))["description"]
    assert "Z2 (138-146 bpm)" in description and "Z3 (147-154 bpm)" in description
    table, label = build_hr_zones({**config_module.load_config(), "lthr_bpm": 164})
    assert "Z2: 138-146 bpm" in table and "GARMIN" in label


@pytest.mark.parametrize(
    "payload", [None, [], [{"sport": "RUNNING", "zone1Floor": 100}]]
)
def test_unusable_zones_are_ignored(payload):
    assert topics.running_zone_floors(payload) is None


# --- adjusting by chat -----------------------------------------------------


def test_move_then_undo_returns_to_the_garmin_day(garmin):
    garmin_plan.sync_garmin_plan(USER, garmin)
    receipts = start_receipts()
    assert planning_tools.move_workout(_day(3), _day(4), "bận").startswith("✅")
    assert planning_tools.undo_last_plan_change().startswith("✅")
    assert _title(3) == "W14D3-Intervals" and _title(4) == "Nghỉ"
    assert len(receipts) == 2
    assert planning_tools.undo_last_plan_change().startswith("❌")


def test_repeating_a_move_does_not_swap_it_back(garmin):
    garmin_plan.sync_garmin_plan(USER, garmin)
    planning_tools.move_workout(_day(3), _day(4), "bận")
    assert planning_tools.move_workout(_day(3), _day(4), "bận").startswith("❌")
    assert _title(4) == "W14D3-Intervals"


def test_every_write_tool_can_be_undone(garmin):
    garmin_plan.sync_garmin_plan(USER, garmin)
    tools.set_workout_plan(USER, _day(3), "Nghỉ", "", "Rest", 0)
    tools.save_bulk_workout_plan(
        USER, f'[{{"date":"{_day(1)}","workout_title":"Bơi"}}]'
    )
    assert _title(1) == "Bơi"
    planning_tools.undo_last_plan_change()
    planning_tools.undo_last_plan_change()
    assert _title(1) == "W13D7-Long Run" and _title(3) == "W14D3-Intervals"


def test_undo_refuses_once_the_day_was_run(garmin):
    garmin_plan.sync_garmin_plan(USER, garmin)
    planning_tools.move_workout(_day(3), _day(4), "bận")
    database.update_plan_status(USER, _day(4), "Completed")
    assert planning_tools.undo_last_plan_change().startswith("❌")
    assert _title(4) == "W14D3-Intervals"


def test_restore_drops_all_adjustments(garmin):
    garmin_plan.sync_garmin_plan(USER, garmin)
    tools.set_workout_plan(USER, _day(1), "Đi bộ", "", "Easy", 3)
    planning_tools.move_workout(_day(3), _day(4), "bận")
    assert planning_tools.restore_garmin_plan(_day(0), _day(6)).startswith("✅")
    assert _title(1) == "W13D7-Long Run" and _title(3) == "W14D3-Intervals"


@pytest.mark.parametrize("source,target", [(-1, 2), (3, 3), (90, 91)])
def test_impossible_moves_change_nothing(garmin, source, target):
    garmin_plan.sync_garmin_plan(USER, garmin)
    receipts = start_receipts()
    reply = planning_tools.move_workout(_day(source), _day(target), "x")
    assert reply.startswith("❌") and receipts == []


def test_schedule_shows_both_layers(garmin):
    garmin_plan.sync_garmin_plan(USER, garmin)
    planning_tools.move_workout(_day(3), _day(4), "bận")
    text = planning_tools.get_schedule(_day(3), _day(4))
    assert "✏️" in text and f"- {_day(3)}: W14D3-Intervals" in text


def test_sunday_job_follows_garmin_instead_of_inventing(garmin):
    garmin_plan.sync_garmin_plan(USER, garmin)
    monday = TODAY + timedelta(days=7 - TODAY.weekday())
    with patch.object(wpg, "send_telegram_msg") as send, patch.object(
        wpg, "_call_gemini_for_plan"
    ) as gemini:
        days = plan_store.list_days(monday, monday + timedelta(days=6))
        plan_store.save_base_plan(
            USER,
            days[0],
            days[-1],
            [
                {
                    **topics.normalize_workout("W14D3-Intervals", INTERVALS),
                    "date": days[2],
                    "garmin_workout_id": 2,
                    "garmin_plan_id": PLAN_ID,
                }
            ],
            {},
        )
        wpg.generate_weekly_plan(USER, {}, week_start=days[0])
    gemini.assert_not_called()
    assert "theo giáo án Garmin" in send.call_args.args[1]


# --- briefing time ---------------------------------------------------------


def _run_briefing(monkeypatch, clock: str, sleep: bool, sent: bool = False):
    tz = pytz.timezone("Asia/Ho_Chi_Minh")
    hour, minute = map(int, clock.split(":"))
    now = tz.localize(datetime(TODAY.year, TODAY.month, TODAY.day, hour, minute))
    with patch.object(scheduler, "datetime") as clock_mock, patch.object(
        scheduler, "get_primary_user_id", return_value=USER
    ), patch.object(scheduler, "has_morning_briefing", return_value=sent), patch.object(
        scheduler,
        "get_garmin_daily_metrics",
        return_value={"sleep_duration_sec": 100} if sleep else None,
    ), patch.object(
        scheduler, "get_garmin_client"
    ), patch.object(
        scheduler, "sync_garmin_plan", side_effect=RuntimeError("down")
    ), patch.object(
        scheduler, "get_runalyze_daily_load", return_value={"x": 1}
    ), patch.object(
        scheduler, "load_config", return_value={}
    ), patch.object(
        scheduler, "task_morning_briefing"
    ) as briefing:
        clock_mock.now.return_value = now
        scheduler.task_briefing_when_awake()
    return briefing.called


@pytest.mark.parametrize(
    "clock,sleep,sent,expected",
    [
        ("05:10", False, False, False),
        ("05:40", True, False, True),
        ("06:30", False, False, True),
        ("06:40", True, True, False),
        ("04:50", True, False, False),
    ],
)
def test_briefing_waits_for_sleep_then_sends_once(
    monkeypatch, clock, sleep, sent, expected
):
    assert _run_briefing(monkeypatch, clock, sleep, sent) is expected


def test_briefing_is_remembered_for_the_local_day(garmin):
    now = datetime.now(pytz.timezone("Asia/Ho_Chi_Minh"))
    assert not database.has_morning_briefing(USER, now)
    database.save_message(USER, "model", "[MORNING BRIEFING] Chào")
    assert database.has_morning_briefing(USER, now)
    assert not database.has_morning_briefing(USER, now + timedelta(days=1))
