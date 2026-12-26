"""
test_scheduler.py — Tests for app/services/scheduler.py
=========================================================
Covers scheduled task functions:
  - task_morning_briefing: no chat_id → early return; with chat_id → calls generate_morning_briefing
  - task_weekly_reflection: calls extract_implicit_memory (if chat_id) then generate_weekly_reflection
  - task_proactive_coach_check: ACWR>1.5 critical alert; ACWR>1.3 warning; taper reminder; no chat_id silent
  - task_log_audit: no user_id or "None" → skips; valid user_id → calls run_audit
  - setup_jobs: news jobs added only when news_agent.enabled=True; non-news jobs always added;
                cron time fallback on invalid format
"""

import unittest

import pytest
from unittest.mock import patch, MagicMock


def _make_config(
    news_enabled=False,
    briefing_time="06:00",
    backup_time="02:00",
    morning_news_time="07:00",
    afternoon_news_time="17:00",
    watch_interval=30,
):
    return {
        "model_name": "models/gemini-2.0-flash",
        "race_date": "2026-06-01",
        "race_distance_km": 21.1,
        "scheduler": {
            "briefing_time": briefing_time,
            "backup_time": backup_time,
            "harvest_hours": "0,6,12,18",
            "harvest_minute": "15",
        },
        "news_agent": {
            "enabled": news_enabled,
            "morning_time": morning_news_time,
            "afternoon_time": afternoon_news_time,
            "watch_interval_minutes": watch_interval,
        },
    }


# ==========================================
# task_morning_briefing
# ==========================================
class TestTaskMorningBriefing(unittest.TestCase):

    def test_no_chat_id_skips_briefing(self):
        with patch(
            "app.services.scheduler.get_primary_user_id", return_value=None
        ), patch("app.services.scheduler.load_config") as mock_cfg, patch(
            "app.services.scheduler.generate_morning_briefing"
        ) as mock_gen:
            from app.services.scheduler import task_morning_briefing

            task_morning_briefing()
            mock_gen.assert_not_called()
            mock_cfg.assert_not_called()

    def test_with_chat_id_calls_generate_morning_briefing(self):
        cfg = _make_config()
        with patch(
            "app.services.scheduler.get_primary_user_id", return_value="123456"
        ), patch("app.services.scheduler.load_config", return_value=cfg), patch(
            "app.services.scheduler.get_today_weather", return_value="Sunny 30°C"
        ), patch(
            "app.services.scheduler.generate_morning_briefing"
        ) as mock_gen:
            from app.services.scheduler import task_morning_briefing

            task_morning_briefing()
            mock_gen.assert_called_once_with(cfg, "Sunny 30°C")

    def test_with_chat_id_calls_get_today_weather(self):
        cfg = _make_config()
        with patch(
            "app.services.scheduler.get_primary_user_id", return_value="123456"
        ), patch("app.services.scheduler.load_config", return_value=cfg), patch(
            "app.services.scheduler.get_today_weather"
        ) as mock_weather, patch(
            "app.services.scheduler.generate_morning_briefing"
        ):
            from app.services.scheduler import task_morning_briefing

            task_morning_briefing()
            mock_weather.assert_called_once()


# ==========================================
# task_weekly_reflection
# ==========================================
class TestTaskWeeklyReflection(unittest.TestCase):

    def test_with_chat_id_calls_extract_implicit_memory(self):
        cfg = _make_config()
        with patch("app.services.scheduler.load_config", return_value=cfg), patch(
            "app.services.scheduler.get_primary_user_id", return_value="123456"
        ), patch(
            "app.services.scheduler.extract_implicit_memory"
        ) as mock_extract, patch(
            "app.services.scheduler.generate_weekly_reflection"
        ):
            from app.services.scheduler import task_weekly_reflection

            task_weekly_reflection()
            mock_extract.assert_called_once_with("123456")

    def test_always_calls_generate_weekly_reflection(self):
        cfg = _make_config()
        with patch("app.services.scheduler.load_config", return_value=cfg), patch(
            "app.services.scheduler.get_primary_user_id", return_value="123456"
        ), patch("app.services.scheduler.extract_implicit_memory"), patch(
            "app.services.scheduler.generate_weekly_reflection"
        ) as mock_gen:
            from app.services.scheduler import task_weekly_reflection

            task_weekly_reflection()
            mock_gen.assert_called_once_with(cfg)

    def test_no_chat_id_skips_extract_but_still_reflects(self):
        cfg = _make_config()
        with patch("app.services.scheduler.load_config", return_value=cfg), patch(
            "app.services.scheduler.get_primary_user_id", return_value=None
        ), patch(
            "app.services.scheduler.extract_implicit_memory"
        ) as mock_extract, patch(
            "app.services.scheduler.generate_weekly_reflection"
        ) as mock_gen:
            from app.services.scheduler import task_weekly_reflection

            task_weekly_reflection()
            mock_extract.assert_not_called()
            mock_gen.assert_called_once_with(cfg)


# ==========================================
# task_proactive_coach_check
# ==========================================
class TestTaskProactiveCoachCheck(unittest.TestCase):

    def _run(self, chat_id, acwr, weeks_left=99, days_left=None):
        cfg = _make_config()
        loads = {"acute_load_7d": acwr * 100, "chronic_load_28d": 400}
        phase_info = {
            "weeks_left": weeks_left,
            "days_left": weeks_left * 7 if days_left is None else days_left,
            "taper_factor": 0.5 if weeks_left <= 3 else 1.0,
            "phase": "Build",
        }
        with patch(
            "app.services.scheduler.get_primary_user_id", return_value=chat_id
        ), patch("app.services.scheduler.load_config", return_value=cfg), patch(
            "app.services.scheduler.get_training_loads", return_value=loads
        ), patch(
            "app.services.scheduler.calculate_training_phase", return_value=phase_info
        ), patch(
            "app.services.scheduler.send_telegram_msg"
        ) as mock_send:
            from app.services.scheduler import task_proactive_coach_check

            task_proactive_coach_check()
            return mock_send

    def test_no_chat_id_sends_no_alerts(self):
        mock_send = self._run(chat_id=None, acwr=2.0)
        mock_send.assert_not_called()

    def test_acwr_above_1_5_sends_critical_alert(self):
        mock_send = self._run(chat_id="123456", acwr=1.6)
        mock_send.assert_called_once()
        msg = mock_send.call_args[0][1]
        self.assertIn("CẢNH BÁO", msg)

    def test_acwr_above_1_3_sends_warning_alert(self):
        mock_send = self._run(chat_id="123456", acwr=1.4)
        mock_send.assert_called_once()
        msg = mock_send.call_args[0][1]
        self.assertIn("tuần tăng tải", msg)

    def test_acwr_below_1_3_sends_no_load_alert(self):
        mock_send = self._run(chat_id="123456", acwr=1.1)
        mock_send.assert_not_called()

    def test_acwr_exactly_1_3_sends_no_alert(self):
        # Boundary: >1.3 triggers warning, =1.3 does not
        mock_send = self._run(chat_id="123456", acwr=1.3)
        mock_send.assert_not_called()

    def test_weeks_left_1_sends_taper_reminder(self):
        mock_send = self._run(chat_id="123456", acwr=1.0, weeks_left=1)
        mock_send.assert_called_once()
        msg = mock_send.call_args[0][1]
        self.assertIn("Taper", msg)
        self.assertIn("Race Week", msg)

    def test_weeks_left_2_sends_taper_reminder(self):
        mock_send = self._run(chat_id="123456", acwr=1.0, weeks_left=2)
        mock_send.assert_called_once()
        msg = mock_send.call_args[0][1]
        self.assertIn("Taper", msg)

    def test_weeks_left_3_sends_taper_reminder(self):
        mock_send = self._run(chat_id="123456", acwr=1.0, weeks_left=3)
        mock_send.assert_called_once()
        msg = mock_send.call_args[0][1]
        self.assertIn("Taper", msg)

    def test_taper_reminder_is_not_repeated_every_day(self):
        mock_send = self._run(chat_id="123456", acwr=1.0, weeks_left=3, days_left=20)
        mock_send.assert_not_called()

    def test_weeks_left_4_no_taper_reminder(self):
        mock_send = self._run(chat_id="123456", acwr=1.0, weeks_left=4)
        mock_send.assert_not_called()

    def test_high_acwr_and_taper_sends_two_alerts(self):
        mock_send = self._run(chat_id="123456", acwr=1.6, weeks_left=1)
        self.assertEqual(mock_send.call_count, 2)

    def test_alert_sent_to_correct_chat_id(self):
        mock_send = self._run(chat_id="999888", acwr=1.6)
        args = mock_send.call_args[0]
        self.assertEqual(args[0], "999888")


# ==========================================
# task_log_audit
# ==========================================
class TestTaskLogAudit(unittest.TestCase):

    def test_none_user_id_skips_audit(self):
        with patch(
            "app.services.scheduler.get_primary_user_id", return_value=None
        ), patch("app.services.scheduler.run_audit") as mock_audit:
            from app.services.scheduler import task_log_audit

            task_log_audit()
            mock_audit.assert_not_called()

    def test_string_none_user_id_skips_audit(self):
        # get_primary_user_id() returns None → str(None) == "None" → skip
        with patch(
            "app.services.scheduler.get_primary_user_id", return_value=None
        ), patch("app.services.scheduler.run_audit") as mock_audit:
            from app.services.scheduler import task_log_audit

            task_log_audit()
            mock_audit.assert_not_called()

    def test_valid_user_id_calls_run_audit(self):
        with patch(
            "app.services.scheduler.get_primary_user_id", return_value="123456"
        ), patch("app.services.scheduler.run_audit", return_value=3) as mock_audit:
            from app.services.scheduler import task_log_audit

            task_log_audit()
            mock_audit.assert_called_once_with("123456")

    def test_run_audit_returns_count(self):
        with patch(
            "app.services.scheduler.get_primary_user_id", return_value="123456"
        ), patch("app.services.scheduler.run_audit", return_value=5) as mock_audit:
            from app.services.scheduler import task_log_audit

            task_log_audit()  # should not raise; count is logged, not returned
            mock_audit.assert_called_once()

    def test_zero_audit_entries_does_not_crash(self):
        with patch(
            "app.services.scheduler.get_primary_user_id", return_value="123456"
        ), patch("app.services.scheduler.run_audit", return_value=0):
            from app.services.scheduler import task_log_audit

            task_log_audit()  # should not raise


# ==========================================
# setup_jobs
# ==========================================
class TestSetupJobs(unittest.TestCase):

    def _run_setup(self, config, mock_scheduler=None):
        if mock_scheduler is None:
            mock_scheduler = MagicMock()
        with patch("app.services.scheduler.load_config", return_value=config), patch(
            "app.services.scheduler.scheduler", mock_scheduler
        ):
            from app.services.scheduler import setup_jobs

            setup_jobs()
        return mock_scheduler

    def test_news_disabled_does_not_add_news_jobs(self):
        cfg = _make_config(news_enabled=False)
        mock_sched = self._run_setup(cfg)
        job_ids = [
            call[1]["id"]
            for call in mock_sched.add_job.call_args_list
            if "id" in call[1]
        ]
        self.assertNotIn("news_morning", job_ids)
        self.assertNotIn("news_afternoon", job_ids)
        self.assertNotIn("news_watch", job_ids)

    def test_news_enabled_adds_news_jobs(self):
        cfg = _make_config(news_enabled=True)
        mock_sched = self._run_setup(cfg)
        job_ids = [
            call[1]["id"]
            for call in mock_sched.add_job.call_args_list
            if "id" in call[1]
        ]
        self.assertIn("news_morning", job_ids)
        self.assertIn("news_afternoon", job_ids)
        self.assertIn("news_evening", job_ids)

    def test_core_jobs_always_added(self):
        cfg = _make_config(news_enabled=False)
        mock_sched = self._run_setup(cfg)
        job_ids = [
            call[1]["id"]
            for call in mock_sched.add_job.call_args_list
            if "id" in call[1]
        ]
        for expected_id in (
            "briefing",
            "backup",
            "harvest",
            "weekly_reflection",
            "proactive_check",
            "log_audit",
            "garmin_sync",
            "poll_new_runs",
            "runalyze_sync",
            "weekly_plan_gen",
            "cleanup_stale_setup",
            "gear_check",
            "auto_reschedule",
            "nutrition_alert",
        ):
            self.assertIn(expected_id, job_ids)

    def test_invalid_briefing_time_falls_back_to_default(self):
        cfg = _make_config(briefing_time="not-a-time")
        # Should not raise — fallback is 6:00
        mock_sched = self._run_setup(cfg)
        mock_sched.add_job.assert_called()

    def test_invalid_backup_time_falls_back_to_default(self):
        cfg = _make_config(backup_time="bad")
        mock_sched = self._run_setup(cfg)
        mock_sched.add_job.assert_called()

    def test_total_jobs_with_news_enabled(self):
        cfg = _make_config(news_enabled=True)
        mock_sched = self._run_setup(cfg)
        # 15 core (briefing, backup, harvest, reflection, proactive, log_audit,
        #           garmin_sync, poll_new_runs, runalyze_sync, weekly_plan_gen,
        #           cleanup_stale_setup, auto_reschedule, nutrition_alert, gear_check,
        #           retry_pending_analyses)
        #    + 3 news = 18
        self.assertEqual(mock_sched.add_job.call_count, 18)

    def test_total_jobs_without_news(self):
        cfg = _make_config(news_enabled=False)
        mock_sched = self._run_setup(cfg)
        # 15 core (added poll_new_runs)
        self.assertEqual(mock_sched.add_job.call_count, 15)


# ==========================================
# task_nutrition_alert
# ==========================================


@pytest.mark.parametrize("distance_km, alerts", [(18, 1), (15, 0), (None, 0)])
def test_nutrition_alert_reads_plan_from_database(
    tmp_path, monkeypatch, distance_km, alerts
):
    """ISS-030: the plan row is a sqlite3.Row, which has no .get()."""
    from datetime import date, timedelta
    from app.core import database
    from app.services import scheduler

    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "nutrition.db"))
    monkeypatch.setattr(scheduler, "get_primary_user_id", lambda: "999")
    database.init_db()
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    with database.get_db() as db:
        db.execute(
            "INSERT INTO training_plans(user_id,date,workout_title,target_distance_km) VALUES (?,?,?,?)",
            ("999", tomorrow, "Long run", distance_km),
        )
    with patch.object(scheduler, "send_telegram_msg") as send, patch.object(
        scheduler.logger, "error"
    ) as error:
        scheduler.task_nutrition_alert()
    error.assert_not_called()
    assert send.call_count == alerts
    if alerts:
        assert "18.0km" in send.call_args.args[1]


# ==========================================
# _is_late_trigger
# ==========================================


class TestIsLateTrigger(unittest.TestCase):
    """Unit tests for FR-1.13 / NFR-11 — late trigger skip logic."""

    def _cfg(self, morning="06:30", skip=30):
        return {
            "news_agent": {
                "morning_time": morning,
                "afternoon_time": "17:30",
                "evening_time": "20:00",
                "late_trigger_skip_minutes": skip,
            }
        }

    def _mock_now(self, hour, minute):
        from app.services.scheduler import TZ_VN
        from datetime import datetime

        dt = datetime(2026, 4, 26, hour, minute, 0, tzinfo=TZ_VN)
        return dt

    def test_on_time_not_late(self):
        """Trigger exactly at scheduled time is allowed."""
        from app.services.scheduler import _is_late_trigger

        with patch("app.services.scheduler.datetime") as mock_dt:
            mock_dt.now.return_value = self._mock_now(6, 30)
            assert _is_late_trigger("morning", self._cfg()) is False

    def test_within_skip_window_not_late(self):
        """Trigger 29 min after schedule (< 30 min skip) → allowed."""
        from app.services.scheduler import _is_late_trigger

        with patch("app.services.scheduler.datetime") as mock_dt:
            mock_dt.now.return_value = self._mock_now(6, 59)
            assert _is_late_trigger("morning", self._cfg()) is False

    def test_exactly_at_skip_boundary_not_late(self):
        """Trigger exactly at skip_minutes → not late (> not >=)."""
        from app.services.scheduler import _is_late_trigger

        with patch("app.services.scheduler.datetime") as mock_dt:
            mock_dt.now.return_value = self._mock_now(7, 0)
            assert _is_late_trigger("morning", self._cfg()) is False

    def test_one_minute_past_boundary_is_late(self):
        """Trigger 31 min after schedule (> 30 min skip) → late."""
        from app.services.scheduler import _is_late_trigger

        with patch("app.services.scheduler.datetime") as mock_dt:
            mock_dt.now.return_value = self._mock_now(7, 1)
            assert _is_late_trigger("morning", self._cfg()) is True

    def test_custom_skip_minutes(self):
        """Respects non-default late_trigger_skip_minutes."""
        from app.services.scheduler import _is_late_trigger

        with patch("app.services.scheduler.datetime") as mock_dt:
            mock_dt.now.return_value = self._mock_now(7, 16)  # 46 min late
            assert _is_late_trigger("morning", self._cfg(skip=60)) is False
            mock_dt.now.return_value = self._mock_now(7, 31)  # 61 min late
            assert _is_late_trigger("morning", self._cfg(skip=60)) is True

    def test_invalid_time_string_returns_false(self):
        """Malformed schedule time → returns False (fail open, don't skip)."""
        from app.services.scheduler import _is_late_trigger

        cfg = {
            "news_agent": {"morning_time": "bad-time", "late_trigger_skip_minutes": 30}
        }
        with patch("app.services.scheduler.datetime") as mock_dt:
            mock_dt.now.return_value = self._mock_now(10, 0)
            assert _is_late_trigger("morning", cfg) is False

    def test_no_config_uses_defaults(self):
        """Empty config uses default schedule times and skip_minutes=30."""
        from app.services.scheduler import _is_late_trigger

        with patch("app.services.scheduler.datetime") as mock_dt:
            mock_dt.now.return_value = self._mock_now(
                7, 1
            )  # 31 min after 06:30 default
            assert _is_late_trigger("morning", {}) is True

    def test_midnight_crossing_evening_to_morning(self):
        """Current time 00:30 for morning session at 06:30 → diff is negative → not late."""
        from app.services.scheduler import _is_late_trigger

        with patch("app.services.scheduler.datetime") as mock_dt:
            mock_dt.now.return_value = self._mock_now(0, 30)
            assert _is_late_trigger("morning", self._cfg()) is False

    def test_afternoon_session(self):
        """Works correctly for afternoon session."""
        from app.services.scheduler import _is_late_trigger

        with patch("app.services.scheduler.datetime") as mock_dt:
            mock_dt.now.return_value = self._mock_now(18, 1)  # 31 min after 17:30
            assert _is_late_trigger("afternoon", self._cfg()) is True

    def test_evening_session(self):
        """Works correctly for evening session."""
        from app.services.scheduler import _is_late_trigger

        with patch("app.services.scheduler.datetime") as mock_dt:
            mock_dt.now.return_value = self._mock_now(20, 29)  # 29 min after 20:00
            assert _is_late_trigger("evening", self._cfg()) is False


# ==========================================
# Exception Recovery (T3)
# ==========================================
class TestSchedulerTaskExceptionRecovery(unittest.TestCase):
    """Scheduler tasks must swallow all exceptions — BackgroundScheduler cannot handle propagated errors."""

    def test_morning_briefing_exception_does_not_propagate(self):
        with patch(
            "app.services.scheduler.get_primary_user_id", return_value="123456"
        ), patch(
            "app.services.scheduler.load_config", return_value=_make_config()
        ), patch(
            "app.services.scheduler.get_today_weather", return_value="OK"
        ), patch(
            "app.services.scheduler.generate_morning_briefing",
            side_effect=Exception("AI timeout"),
        ):
            from app.services.scheduler import task_morning_briefing

            try:
                task_morning_briefing()
            except Exception:
                self.fail("task_morning_briefing should not propagate exceptions")

    def test_auto_harvest_exception_does_not_propagate(self):
        with patch(
            "app.services.scheduler.harvest_data", side_effect=Exception("Strava 503")
        ):
            from app.services.scheduler import task_auto_harvest

            try:
                task_auto_harvest()
            except Exception:
                self.fail("task_auto_harvest should not propagate exceptions")

    def test_weekly_reflection_exception_does_not_propagate(self):
        with patch(
            "app.services.scheduler.get_primary_user_id", return_value="123456"
        ), patch(
            "app.services.scheduler.load_config", return_value=_make_config()
        ), patch(
            "app.services.scheduler.extract_implicit_memory",
            side_effect=Exception("DB error"),
        ):
            from app.services.scheduler import task_weekly_reflection

            try:
                task_weekly_reflection()
            except Exception:
                self.fail("task_weekly_reflection should not propagate exceptions")

    def test_morning_news_exception_does_not_propagate(self):
        with patch(
            "app.services.scheduler.load_config", return_value=_make_config()
        ), patch(
            "app.services.scheduler.generate_news_briefing",
            side_effect=Exception("Gemini 429"),
        ):
            from app.services.scheduler import task_morning_news

            try:
                task_morning_news()
            except Exception:
                self.fail("task_morning_news should not propagate exceptions")

    def test_afternoon_news_exception_does_not_propagate(self):
        with patch(
            "app.services.scheduler.load_config", return_value=_make_config()
        ), patch(
            "app.services.scheduler.generate_news_briefing",
            side_effect=Exception("timeout"),
        ):
            from app.services.scheduler import task_afternoon_news

            try:
                task_afternoon_news()
            except Exception:
                self.fail("task_afternoon_news should not propagate exceptions")

    def test_evening_news_exception_does_not_propagate(self):
        with patch(
            "app.services.scheduler.load_config", return_value=_make_config()
        ), patch(
            "app.services.scheduler.generate_news_briefing",
            side_effect=Exception("SSL error"),
        ):
            from app.services.scheduler import task_evening_news

            try:
                task_evening_news()
            except Exception:
                self.fail("task_evening_news should not propagate exceptions")

    def test_proactive_coach_check_exception_does_not_propagate(self):
        with patch(
            "app.services.scheduler.get_primary_user_id", return_value="123456"
        ), patch(
            "app.services.scheduler.load_config", return_value=_make_config()
        ), patch(
            "app.services.scheduler.get_training_loads",
            side_effect=Exception("DB locked"),
        ):
            from app.services.scheduler import task_proactive_coach_check

            try:
                task_proactive_coach_check()
            except Exception:
                self.fail("task_proactive_coach_check should not propagate exceptions")

    def test_log_audit_exception_does_not_propagate(self):
        with patch(
            "app.services.scheduler.get_primary_user_id", return_value="123456"
        ), patch("app.services.scheduler.run_audit", side_effect=Exception("IO error")):
            from app.services.scheduler import task_log_audit

            try:
                task_log_audit()
            except Exception:
                self.fail("task_log_audit should not propagate exceptions")


if __name__ == "__main__":
    unittest.main()


def test_proactive_load_uses_real_database_contract(tmp_path, monkeypatch):
    from app.core import database
    from app.services import scheduler

    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "training.db"))
    database.init_db()
    with database.get_db() as db:
        db.execute("""INSERT INTO run_activities
            (activity_id, user_id, start_date, trimp_score)
            VALUES ('run', 'athlete', date('now', '-1 day'), 100)""")
    monkeypatch.setattr(scheduler, "get_primary_user_id", lambda: "athlete")
    monkeypatch.setattr(scheduler, "load_config", dict)
    with patch.object(scheduler, "send_telegram_msg") as send:
        scheduler.task_proactive_coach_check()
    assert "4.00" in send.call_args.args[1]
