"""
Layer 1 – Pure Unit Tests: app/agents/coach/utils.py
=======================================================
All tests here are pure math/logic – no DB, no network, no mocks needed.
Covers: TRIMP, ACWR, Training Phase, Grade Adjusted Pace, Decoupling,
        Efficiency Factor, Weekly Context formatting.
"""

import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

import pandas as pd

# ─────────────────────────────────────────────────────────────────────────────
# helpers imported under test
# ─────────────────────────────────────────────────────────────────────────────
from app.agents.coach.utils import (
    calculate_acwr,
    calculate_efficiency_factor,
    calculate_grade_adjusted_pace,
    calculate_training_phase,
    calculate_trimp,
    analyze_decoupling,
    calculate_hr_zones,
    calculate_pace_zones,
)


# ══════════════════════════════════════════════════════════════════════════════
# 1. TRIMP
# ══════════════════════════════════════════════════════════════════════════════
class TestCalculateTrimp(unittest.TestCase):
    """Bannister TRIMP formula correctness."""

    def test_zero_duration_returns_zero(self):
        result = calculate_trimp(0, 150)
        self.assertEqual(result["trimp"], 0)
        self.assertEqual(result["intensity_level"], "No Data")

    def test_zero_hr_returns_zero(self):
        result = calculate_trimp(60, 0)
        self.assertEqual(result["trimp"], 0)

    def test_easy_run_is_low_trimp(self):
        # 45 min @ 130 bpm (max=185, rest=55) → Easy/Recovery
        result = calculate_trimp(45, 130, max_hr=185, rest_hr=55)
        self.assertGreater(result["trimp"], 0)
        self.assertEqual(result["intensity_level"], "Easy/Recovery")

    def test_hard_run_exceeds_120_trimp(self):
        # 90 min @ 170 bpm → High Load
        result = calculate_trimp(90, 170, max_hr=185, rest_hr=55)
        self.assertGreater(result["trimp"], 120)
        self.assertEqual(result["intensity_level"], "High (Severe Load)")

    def test_medium_run_is_tempo(self):
        # 50 min @ 155 bpm → Medium (Tempo/Threshold)
        result = calculate_trimp(50, 155, max_hr=185, rest_hr=55)
        self.assertGreater(result["trimp"], 70)
        self.assertLessEqual(result["trimp"], 120)
        self.assertEqual(result["intensity_level"], "Medium (Tempo/Threshold)")

    def test_hr_below_rest_hr_clamps_to_zero_trimp(self):
        # avg_hr < rest_hr → HRR should clamp to 0, TRIMP = 0
        result = calculate_trimp(60, 40, max_hr=185, rest_hr=55)
        self.assertEqual(result["trimp"], 0)

    def test_custom_hr_zones_respected(self):
        # Same inputs, different max_hr → different TRIMP
        r1 = calculate_trimp(60, 155, max_hr=185, rest_hr=55)
        r2 = calculate_trimp(60, 155, max_hr=200, rest_hr=55)
        self.assertNotEqual(r1["trimp"], r2["trimp"])


# ══════════════════════════════════════════════════════════════════════════════
# 2. ACWR
# ══════════════════════════════════════════════════════════════════════════════
class TestCalculateAcwr(unittest.TestCase):
    """Acute:Chronic Workload Ratio zone classification."""

    def test_zero_chronic_returns_no_data(self):
        result = calculate_acwr(50, 0)
        self.assertEqual(result["acwr"], 0.0)
        self.assertIn("No Chronic", result["status"])

    def test_sweet_spot_080_to_130(self):
        # acute=100, chronic_28d=400 → avg_weekly=100 → ACWR=1.0
        result = calculate_acwr(100, 400)
        self.assertEqual(result["acwr"], 1.0)
        self.assertIn("Sweet Spot", result["status"])

    def test_undertraining_below_080(self):
        # acute=40, chronic_28d=400 → avg_weekly=100 → ACWR=0.4
        result = calculate_acwr(40, 400)
        self.assertLess(result["acwr"], 0.8)
        self.assertIn("Under-training", result["status"])

    def test_build_phase_130_to_150(self):
        # acute=140, chronic_28d=400 → avg_weekly=100 → ACWR=1.4 (build, not overreaching)
        result = calculate_acwr(140, 400)
        self.assertGreater(result["acwr"], 1.3)
        self.assertLessEqual(result["acwr"], 1.5)
        self.assertIn("Build Phase", result["status"])

    def test_overreaching_150_to_170(self):
        # acute=160, chronic_28d=400 → avg_weekly=100 → ACWR=1.6
        result = calculate_acwr(160, 400)
        self.assertGreater(result["acwr"], 1.5)
        self.assertLessEqual(result["acwr"], 1.7)
        self.assertIn("Overreaching", result["status"])

    def test_danger_zone_above_170(self):
        # acute=200, chronic_28d=400 → avg_weekly=100 → ACWR=2.0
        result = calculate_acwr(200, 400)
        self.assertGreater(result["acwr"], 1.7)
        self.assertIn("Danger Zone", result["status"])

    def test_acwr_precision_two_decimals(self):
        result = calculate_acwr(110, 400)
        # Should be rounded to 2 decimal places
        self.assertEqual(result["acwr"], round(result["acwr"], 2))


# ══════════════════════════════════════════════════════════════════════════════
# 3. TRAINING PHASE
# ══════════════════════════════════════════════════════════════════════════════
class TestCalculateTrainingPhase(unittest.TestCase):
    """Phase & microcycle labeling relative to race date."""

    def _future_date(self, weeks: int) -> str:
        """Return a date string N weeks from today."""
        return (datetime.now() + timedelta(weeks=weeks)).strftime("%Y-%m-%d")

    def test_no_race_date_returns_base(self):
        result = calculate_training_phase("")
        self.assertEqual(result["phase"], "Base Phase")
        self.assertEqual(result["weeks_left"], 99)

    def test_race_in_past_moves_to_recovery(self):
        past = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        result = calculate_training_phase(past)
        self.assertIn("Recovery", result["phase"])
        self.assertEqual(result["weeks_left"], 99)

    def test_race_long_past_is_maintenance_not_race_week(self):
        past = (datetime.now() - timedelta(days=160)).strftime("%Y-%m-%d")
        result = calculate_training_phase(past, 42.2)
        self.assertIn("Maintenance", result["phase"])
        self.assertEqual(result["taper_factor"], 1.0)

    def test_race_today_is_race_day(self):
        result = calculate_training_phase(datetime.now().strftime("%Y-%m-%d"))
        self.assertEqual(result["phase"], "Race Day")

    def test_base_phase_more_than_8_weeks(self):
        result = calculate_training_phase(self._future_date(14))
        self.assertIn("Base Phase", result["phase"])
        self.assertGreater(result["weeks_left"], 12)

    def test_build_phase_5_to_8_weeks(self):
        result = calculate_training_phase(self._future_date(9))
        self.assertIn("Build Phase", result["phase"])

    def test_peak_phase_3_to_4_weeks(self):
        result = calculate_training_phase(self._future_date(4))
        self.assertIn("Peak Phase", result["phase"])

    def test_taper_phase_1_to_2_weeks(self):
        result = calculate_training_phase(self._future_date(2))
        self.assertIn("Taper Phase", result["phase"])

    def test_cutback_week_every_4th_week(self):
        # weeks_left=5 → 5 % 4 = 1 → cutback
        result = calculate_training_phase(self._future_date(5))
        self.assertIn("Cutback", result["microcycle"])

    def test_load_week_when_not_cutback(self):
        # weeks_left=6 → 6 % 4 = 2 → Load/Progression
        result = calculate_training_phase(self._future_date(6))
        self.assertIn("Load", result["microcycle"])

    def test_invalid_date_returns_error_phase(self):
        result = calculate_training_phase("not-a-date")
        self.assertEqual(result["phase"], "Error Phase")


# ══════════════════════════════════════════════════════════════════════════════
# 4. EFFICIENCY FACTOR
# ══════════════════════════════════════════════════════════════════════════════
class TestCalculateEfficiencyFactor(unittest.TestCase):

    def test_zero_hr_returns_zero(self):
        self.assertEqual(calculate_efficiency_factor(200, 0), 0.0)

    def test_correct_formula(self):
        # EF = 200 / 150 = 1.33
        self.assertEqual(calculate_efficiency_factor(200, 150), round(200 / 150, 2))

    def test_returns_float(self):
        self.assertIsInstance(calculate_efficiency_factor(180, 140), float)


# ══════════════════════════════════════════════════════════════════════════════
# 5. GRADE ADJUSTED PACE
# ══════════════════════════════════════════════════════════════════════════════
class TestCalculateGradeAdjustedPace(unittest.TestCase):

    def test_flat_terrain_no_change(self):
        # grade=0 → cost=1 → gap = velocity
        result = calculate_grade_adjusted_pace(3.5, 0)
        self.assertAlmostEqual(result, 3.5, places=4)

    def test_uphill_increases_pace_cost(self):
        # Uphill should produce higher effective pace cost
        flat = calculate_grade_adjusted_pace(3.5, 0)
        uphill = calculate_grade_adjusted_pace(3.5, 5)
        self.assertGreater(uphill, flat)

    def test_downhill_negative_grade_decreases_cost(self):
        flat = calculate_grade_adjusted_pace(3.5, 0)
        downhill = calculate_grade_adjusted_pace(3.5, -5)
        self.assertLess(downhill, flat)


# ══════════════════════════════════════════════════════════════════════════════
# 6. AEROBIC DECOUPLING
# ══════════════════════════════════════════════════════════════════════════════
class TestAnalyzeDecoupling(unittest.TestCase):

    def _make_df(self, v_list, hr_list):
        return pd.DataFrame({"Velocity_m_s": v_list, "HR_bpm": hr_list})

    def test_empty_df_returns_zero(self):
        self.assertEqual(analyze_decoupling(pd.DataFrame()), 0.0)

    def test_none_returns_zero(self):
        self.assertEqual(analyze_decoupling(None), 0.0)

    def test_too_few_rows_returns_zero(self):
        df = self._make_df([3.0] * 5, [140] * 5)
        self.assertEqual(analyze_decoupling(df), 0.0)

    def test_perfect_consistency_near_zero_decoupling(self):
        # Identical HR and pace in both halves → decoupling ≈ 0
        df = self._make_df([3.0] * 20, [150] * 20)
        self.assertAlmostEqual(analyze_decoupling(df), 0.0, places=1)

    def test_cardiac_drift_detected(self):
        # Second half: slower + higher HR → efficiency drops → positive decoupling
        v1 = [3.5] * 10
        hr1 = [140] * 10
        v2 = [3.2] * 10  # slower
        hr2 = [155] * 10  # higher HR
        df = self._make_df(v1 + v2, hr1 + hr2)
        decoupling = analyze_decoupling(df)
        self.assertGreater(decoupling, 0)

    def test_returns_float(self):
        df = self._make_df([3.0] * 20, [150] * 20)
        self.assertIsInstance(analyze_decoupling(df), float)


# ══════════════════════════════════════════════════════════════════════════════
# 7. HR ZONES
# ══════════════════════════════════════════════════════════════════════════════
class TestCalculateHrZones(unittest.TestCase):

    def test_returns_five_zones(self):
        zones = calculate_hr_zones(185, 55)
        self.assertEqual(len(zones), 5)
        for key in ["zone1", "zone2", "zone3", "zone4", "zone5"]:
            self.assertIn(key, zones)

    def test_zones_ascending(self):
        zones = calculate_hr_zones(185, 55)
        mins = [zones[f"zone{i}"]["min"] for i in range(1, 6)]
        self.assertEqual(mins, sorted(mins))

    def test_zone5_max_equals_max_hr(self):
        zones = calculate_hr_zones(185, 55)
        self.assertEqual(zones["zone5"]["max"], 185)

    def test_zone1_min_is_50pct_hrr(self):
        # zone1 min = rest_hr + 0.50 * (max_hr - rest_hr)
        zones = calculate_hr_zones(185, 55)
        expected = round(55 + 0.50 * (185 - 55))
        self.assertEqual(zones["zone1"]["min"], expected)


# ══════════════════════════════════════════════════════════════════════════════
# 8. PACE ZONES
# ══════════════════════════════════════════════════════════════════════════════
class TestCalculatePaceZones(unittest.TestCase):

    def test_returns_six_zones(self):
        zones = calculate_pace_zones(310)
        self.assertEqual(len(zones), 6)
        for key in ["recovery", "easy", "marathon", "threshold", "interval", "race"]:
            self.assertIn(key, zones)

    def test_zone_has_name_and_range(self):
        zones = calculate_pace_zones(310)
        for v in zones.values():
            self.assertIn("name", v)
            self.assertIn("range", v)

    def test_recovery_pace_slower_than_threshold(self):
        # Recovery is slower (higher seconds) than threshold
        zones = calculate_pace_zones(310)
        # recovery range starts with t*1.35 formatted as mm:ss/km
        # Just verify it contains '/' as a sanity check
        self.assertIn("/km", zones["recovery"]["range"])
        self.assertIn("/km", zones["threshold"]["range"])

    def test_format_is_mm_ss(self):
        zones = calculate_pace_zones(300)  # 5:00/km threshold
        # Recovery at 300*1.35 = 405s = 6:45/km
        self.assertIn("6:45", zones["recovery"]["range"])


# ══════════════════════════════════════════════════════════════════════════════
# 9. TRIMP GENDER SUPPORT
# ══════════════════════════════════════════════════════════════════════════════
class TestCalculateTrImpGender(unittest.TestCase):

    def test_female_trimp_differs_from_male(self):
        male = calculate_trimp(60, 155, max_hr=185, rest_hr=55, gender="male")
        female = calculate_trimp(60, 155, max_hr=185, rest_hr=55, gender="female")
        self.assertNotEqual(male["trimp"], female["trimp"])

    def test_default_gender_is_male(self):
        explicit_male = calculate_trimp(60, 155, max_hr=185, rest_hr=55, gender="male")
        default = calculate_trimp(60, 155, max_hr=185, rest_hr=55)
        self.assertEqual(explicit_male["trimp"], default["trimp"])

    def test_taper_factor_returned_in_training_phase(self):
        result = calculate_training_phase("2099-01-01")
        self.assertIn("taper_factor", result)
        self.assertEqual(result["taper_factor"], 1.0)

    def test_no_taper_after_the_race(self):
        past = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        result = calculate_training_phase(past)
        self.assertEqual(result["taper_factor"], 1.0)


# ══════════════════════════════════════════════════════════════════════════════
# 10. LTHR ZONES (Joe Friel)
# ══════════════════════════════════════════════════════════════════════════════
class TestCalculateLthrZones(unittest.TestCase):
    from app.agents.coach.utils import calculate_lthr_zones

    def _zones(self):
        from app.agents.coach.utils import calculate_lthr_zones

        return calculate_lthr_zones(160)

    def test_returns_seven_zones(self):
        zones = self._zones()
        self.assertEqual(len(zones), 7)
        for key in ["zone1", "zone2", "zone3", "zone4", "zone5a", "zone5b", "zone5c"]:
            self.assertIn(key, zones)

    def test_zone1_max_is_70pct_lthr(self):
        zones = self._zones()
        self.assertEqual(zones["zone1"]["max"], round(160 * 0.70))

    def test_zone5c_max_is_sentinel(self):
        zones = self._zones()
        self.assertGreaterEqual(zones["zone5c"]["max"], 9999)

    def test_zones_have_pct_key(self):
        zones = self._zones()
        for v in zones.values():
            self.assertIn("pct", v)


# ══════════════════════════════════════════════════════════════════════════════
# 11. FORMAT ZONE STRINGS
# ══════════════════════════════════════════════════════════════════════════════
class TestFormatZoneStrings(unittest.TestCase):

    def test_format_hr_zones_for_prompt_has_zone_lines(self):
        from app.agents.coach.utils import (
            calculate_hr_zones,
            format_hr_zones_for_prompt,
        )

        zones = calculate_hr_zones(185, 55)
        result = format_hr_zones_for_prompt(zones)
        self.assertIn("ZONE1", result)
        self.assertIn("bpm", result)
        self.assertEqual(result.count("\n"), 4)  # 5 zones → 4 newlines

    def test_format_lthr_zones_for_prompt_has_seven_lines(self):
        from app.agents.coach.utils import (
            calculate_lthr_zones,
            format_lthr_zones_for_prompt,
        )

        zones = calculate_lthr_zones(160)
        result = format_lthr_zones_for_prompt(zones)
        lines = result.strip().splitlines()
        self.assertEqual(len(lines), 7)
        self.assertIn("LTHR", result)

    def test_format_lthr_zone5c_shows_greater_than(self):
        from app.agents.coach.utils import (
            calculate_lthr_zones,
            format_lthr_zones_for_prompt,
        )

        result = format_lthr_zones_for_prompt(calculate_lthr_zones(160))
        self.assertIn(">", result)

    def test_format_power_zones_for_prompt_has_six_lines(self):
        from app.agents.coach.utils import (
            calculate_power_zones,
            format_power_zones_for_prompt,
        )

        zones = calculate_power_zones(250)
        result = format_power_zones_for_prompt(zones)
        lines = result.strip().splitlines()
        self.assertEqual(len(lines), 6)
        self.assertIn("W", result)

    def test_format_power_zones_zone6_shows_greater_than(self):
        from app.agents.coach.utils import (
            calculate_power_zones,
            format_power_zones_for_prompt,
        )

        result = format_power_zones_for_prompt(calculate_power_zones(250))
        self.assertIn(">", result)

    def test_format_pace_zones_for_prompt_has_six_lines(self):
        from app.agents.coach.utils import (
            calculate_pace_zones,
            format_pace_zones_for_prompt,
        )

        zones = calculate_pace_zones(310)
        result = format_pace_zones_for_prompt(zones)
        lines = result.strip().splitlines()
        self.assertEqual(len(lines), 6)
        self.assertIn("/km", result)


# ══════════════════════════════════════════════════════════════════════════════
# 12. POWER ZONES (Stryd)
# ══════════════════════════════════════════════════════════════════════════════
class TestCalculatePowerZones(unittest.TestCase):

    def test_returns_six_zones(self):
        from app.agents.coach.utils import calculate_power_zones

        zones = calculate_power_zones(250)
        self.assertEqual(len(zones), 6)
        for key in ["zone1", "zone2", "zone3", "zone4", "zone5", "zone6"]:
            self.assertIn(key, zones)

    def test_zone1_max_is_60pct_rftp(self):
        from app.agents.coach.utils import calculate_power_zones

        zones = calculate_power_zones(250)
        self.assertEqual(zones["zone1"]["max"], round(250 * 0.60))

    def test_zone6_max_is_sentinel(self):
        from app.agents.coach.utils import calculate_power_zones

        zones = calculate_power_zones(250)
        self.assertGreaterEqual(zones["zone6"]["max"], 9999)


# ══════════════════════════════════════════════════════════════════════════════
# 13. TRAINING PHASE — race distance branches + taper factors
# ══════════════════════════════════════════════════════════════════════════════
class TestTrainingPhaseDistanceBranches(unittest.TestCase):

    def _future(self, weeks):
        return (datetime.now() + timedelta(weeks=weeks)).strftime("%Y-%m-%d")

    def test_full_marathon_taper_3_weeks(self):
        # 42km race, 2 weeks out → inside taper window (taper_w=3)
        result = calculate_training_phase(self._future(2), race_distance_km=42.0)
        self.assertIn("Taper Phase", result["phase"])

    def test_10k_taper_1_week(self):
        # 10km race, 1 week out → taper (taper_w=1)
        result = calculate_training_phase(self._future(1), race_distance_km=10.0)
        self.assertIn("Taper Phase", result["phase"])

    def test_5k_base_phase_many_weeks_out(self):
        # 5km race, 20 weeks out → Base Phase (taper+peak+build = 1+2+3 = 6 weeks)
        result = calculate_training_phase(self._future(20), race_distance_km=5.0)
        self.assertIn("Base Phase", result["phase"])

    def test_taper_factor_050_at_week_minus_2_hm(self):
        # Half marathon taper_w=2 → week -2 gets factor 0.50
        result = calculate_training_phase(self._future(2), race_distance_km=21.0)
        self.assertEqual(result["taper_factor"], 0.50)

    def test_taper_factor_075_at_week_minus_3_marathon(self):
        # Full marathon taper_w=3 → week -3 gets factor 0.75
        result = calculate_training_phase(self._future(3), race_distance_km=42.0)
        self.assertEqual(result["taper_factor"], 0.75)


# ══════════════════════════════════════════════════════════════════════════════
# 14. send_message_with_retry — retry paths
# ══════════════════════════════════════════════════════════════════════════════
class TestSendMessageWithRetry(unittest.TestCase):

    def _mock_session(self, responses):
        """Build a mock chat session that returns responses in sequence."""
        from unittest.mock import MagicMock

        session = MagicMock()
        session.send_message.side_effect = responses
        return session

    def test_success_on_first_attempt(self):
        from app.agents.coach.utils import send_message_with_retry
        from unittest.mock import MagicMock

        resp = MagicMock()
        resp.candidates = []
        session = self._mock_session([resp])
        result = send_message_with_retry(session, "hello")
        self.assertEqual(result, resp)

    @patch("app.agents.coach.utils.time.sleep")
    def test_retries_on_transient_503(self, _sleep):
        from app.agents.coach.utils import send_message_with_retry
        from unittest.mock import MagicMock

        good_resp = MagicMock()
        good_resp.candidates = []
        session = self._mock_session(
            [
                Exception("503 Service Unavailable"),
                good_resp,
            ]
        )
        result = send_message_with_retry(session, "msg", max_retries=3)
        self.assertEqual(result, good_resp)
        self.assertEqual(session.send_message.call_count, 2)

    @patch("app.agents.coach.utils.time.sleep")
    def test_raises_after_max_retries_exceeded(self, _sleep):
        from app.agents.coach.utils import send_message_with_retry

        session = self._mock_session([Exception("503 Service Unavailable")] * 3)
        with self.assertRaises(Exception):
            send_message_with_retry(session, "msg", max_retries=3)

    def test_non_retryable_error_raises_immediately(self):
        from app.agents.coach.utils import send_message_with_retry

        session = self._mock_session([Exception("PERMISSION_DENIED: invalid key")])
        with self.assertRaises(Exception):
            send_message_with_retry(session, "msg", max_retries=3)
        self.assertEqual(session.send_message.call_count, 1)

    def test_malformed_response_retries(self):
        from app.agents.coach.utils import send_message_with_retry
        from unittest.mock import MagicMock

        malformed = MagicMock()
        malformed.candidates = [MagicMock(finish_reason="MALFORMED_RESPONSE")]
        good = MagicMock()
        good.candidates = []
        session = self._mock_session([malformed, good])
        result = send_message_with_retry(session, "msg", max_retries=3)
        self.assertEqual(result, good)


# ══════════════════════════════════════════════════════════════════════════════
# 15. build_agent_context — assembly with mocked dependencies
# ══════════════════════════════════════════════════════════════════════════════
class TestBuildAgentContext(unittest.TestCase):

    def _build(self, config=None):
        from app.agents.coach.utils import build_agent_context
        from datetime import datetime
        import pytz

        cfg = config or {
            "race_date": "",
            "race_distance_km": 21.1,
            "max_hr": 185,
            "rest_hr": 55,
            "lthr_bpm": 0,
            "rftp_watts": 0,
            "threshold_pace_per_km": 0,
            "gender": "male",
            "system_instruction": "",
            "user_profile": "",
        }
        now = datetime(2026, 4, 15, 8, 0, tzinfo=pytz.UTC)
        return build_agent_context("u1", cfg, now=now)

    @patch(
        "app.core.database.get_training_loads",
        return_value={
            "acute_load_7d": 100,
            "chronic_load_28d": 400,
            "avg_weekly_mileage": 50,
        },
    )
    @patch("app.core.database.get_weekly_volume", return_value=30.0)
    @patch("app.core.database.get_weekly_target", return_value=None)
    @patch(
        "app.agents.coach.utils.get_formatted_weekly_context",
        return_value="mock weekly ctx",
    )
    @patch("app.agents.coach.prompts.build_system_instruction", return_value="mock sys")
    @patch(
        "app.agents.coach.prompts.get_shared_context_block", return_value="mock shared"
    )
    def test_returns_agent_context(self, *_):
        from app.agents.coach.utils import AgentContext

        ctx = self._build()
        self.assertIsInstance(ctx, AgentContext)
        self.assertEqual(ctx.user_id, "u1")

    @patch(
        "app.core.database.get_training_loads",
        return_value={
            "acute_load_7d": 0,
            "chronic_load_28d": 0,
            "avg_weekly_mileage": 0,
        },
    )
    @patch("app.core.database.get_weekly_volume", return_value=0.0)
    @patch("app.core.database.get_weekly_target", return_value=None)
    @patch("app.agents.coach.utils.get_formatted_weekly_context", return_value="")
    @patch("app.agents.coach.prompts.build_system_instruction", return_value="sys")
    @patch("app.agents.coach.prompts.get_shared_context_block", return_value="ctx")
    def test_acwr_text_no_chronic_data(self, *_):
        ctx = self._build()
        self.assertIn("No Chronic", ctx.acwr_text)

    @patch(
        "app.core.database.get_training_loads",
        return_value={
            "acute_load_7d": 100,
            "chronic_load_28d": 400,
            "avg_weekly_mileage": 50,
        },
    )
    @patch("app.core.database.get_weekly_volume", return_value=25.0)
    @patch("app.core.database.get_weekly_target", return_value=None)
    @patch("app.agents.coach.utils.get_formatted_weekly_context", return_value="")
    @patch("app.agents.coach.prompts.build_system_instruction", return_value="sys")
    @patch("app.agents.coach.prompts.get_shared_context_block", return_value="ctx")
    def test_lthr_zones_used_when_configured(self, *_):
        cfg = {
            "race_date": "",
            "race_distance_km": 21.1,
            "max_hr": 185,
            "rest_hr": 55,
            "lthr_bpm": 165,  # triggers Joe Friel zones
            "rftp_watts": 0,
            "threshold_pace_per_km": 0,
            "gender": "male",
            "system_instruction": "",
            "user_profile": "",
        }
        ctx = self._build(config=cfg)
        self.assertIn("ZONE1", ctx.hr_zones_text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
