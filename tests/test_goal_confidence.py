"""The goal score must follow real races, not a language model."""

from datetime import date

import pytest

from app.agents.coach import goal_assessor as assessor
from app.agents.coach.goal_confidence import (
    MIN_SPREAD,
    UNVERIFIED_SPREAD,
    Forecast,
    PastRace,
    calibrate,
    combine,
    probability_within,
    time_for_probability,
    to_gcs,
)
from app.core import goal_store
from app.core.database import upsert_runalyze_daily_load

_USER = "goal-user"
_TODAY = date(2026, 12, 27)
_FULL = 42.195


def _race(day: str, ratio: float) -> PastRace:
    return PastRace(day, 14000 * ratio, 14000)


class TestModel:
    def test_calibration_uses_the_latest_two_races(self):
        races = [_race("2025-01-01", 1.5), _race("2025-06-01", 1.2)]
        result = calibrate([*races, _race("2026-01-01", 1.2)])
        assert result.ratio == pytest.approx(1.2)

    def test_past_errors_widen_the_forecast(self):
        steady = [_race(f"202{i}-01-01", 1.2) for i in range(4)]
        erratic = [
            _race(f"202{i}-01-01", r) for i, r in enumerate((1.1, 1.4, 1.1, 1.5))
        ]
        assert calibrate(steady).spread == MIN_SPREAD
        assert calibrate(erratic).spread > 0.1

    def test_one_race_is_marked_as_unverified(self):
        assert calibrate([_race("2026-01-01", 1.2)]).spread == UNVERIFIED_SPREAD
        assert calibrate([]) is None

    def test_disagreeing_forecasts_are_less_certain(self):
        agree = combine([Forecast("a", 17000, 0.05), Forecast("b", 17000, 0.05)])
        differ = combine([Forecast("a", 16000, 0.05), Forecast("b", 18000, 0.05)])
        assert agree.spread == pytest.approx(0.05)
        assert differ.spread > agree.spread

    def test_probability_matches_the_t_distribution(self):
        forecast = Forecast("x", 17000, 0.06)
        assert probability_within(17000, forecast) == pytest.approx(0.5)
        # Published 90th percentile of t with 4 degrees of freedom: 1.533.
        assert time_for_probability(0.9, forecast) == pytest.approx(
            17000 * 2.718281828 ** (1.533 * 0.06), rel=1e-4
        )

    def test_a_slower_goal_is_more_likely(self):
        forecast = Forecast("x", 17100, 0.06)
        scores = [to_gcs(probability_within(m * 60, forecast)) for m in (255, 275, 300)]
        assert scores == sorted(scores) and len(set(scores)) == 3

    def test_score_never_claims_certainty(self):
        assert to_gcs(0.0) == 1 and to_gcs(1.0) == 99


def _config(goal_min=255, km=42.2) -> dict:
    return {
        "races": [
            {
                "name": "HCMC",
                "date": "2027-01-17",
                "distance_km": km,
                "target_time_min": goal_min,
                "priority": "A",
            }
        ]
    }


@pytest.fixture
def evidence():
    """Two marathons 20% slower than predicted, and a current prediction of 3:55."""
    goal_store.save_race_results(
        _USER,
        [
            {"date": d, "name": "FM", "distance_km": _FULL, "seconds": 14000 * 1.2}
            for d in ("2026-01-11", "2026-12-06")
        ],
    )
    goal_store.save_garmin_predictions(
        _USER,
        [
            {"date": "2026-01-10", "half": 6200, "full": 14000},
            {"date": "2026-12-05", "half": 6200, "full": 14000},
            {"date": "2026-12-27", "half": 6200, "full": 14100},
        ],
    )


class TestAssessor:
    def test_scores_the_goal_from_corrected_prediction(self, evidence):
        result = assessor.assess_goal(_config(), _USER, _TODAY)
        assert result.forecast.seconds == pytest.approx(14100 * 1.2)
        assert result.gcs < 20
        assert "chậm hơn dự báo 20%" in result.evidence[0]

    def test_without_goal_time_gives_a_forecast_only(self, evidence):
        result = assessor.assess_goal(_config(goal_min=None), _USER, _TODAY)
        assert result.gcs is None
        assert "chưa chốt mục tiêu" in assessor.format_gcs_line(result)

    def test_uncorrected_watch_prediction_is_not_evidence(self):
        goal_store.save_garmin_predictions(
            "newcomer", [{"date": "2026-12-27", "half": 6200, "full": 14100}]
        )
        assert assessor.assess_goal(_config(), "newcomer", _TODAY) is None

    def test_runalyze_alone_is_enough(self):
        prognosis = {
            "predictions_available": True,
            "distances": [{"distance": 42.2, "prognosis_seconds": 16600}],
        }
        upsert_runalyze_daily_load(
            "runalyze-user", "2026-12-27", {}, sections={"prognosis": prognosis}
        )
        result = assessor.assess_goal(_config(), "runalyze-user", _TODAY)
        assert result.forecast.seconds == pytest.approx(16600)

    def test_unsupported_distance_is_not_scored(self, evidence):
        assert assessor.assess_goal(_config(km=10), _USER, _TODAY) is None
        assert "Chưa đánh giá được" in assessor.format_assessment(None)

    def test_one_failing_source_does_not_stop_the_other(self):
        class Garmin:
            def read(self, *_):
                raise RuntimeError("down")

        class Runalyze:
            def call_tool(self, *_):
                item = {"date": "2026-12-06", "name": "FM"}
                timed = {**item, "official_distance": 42.2, "official_time": 18240}
                return {"items": [timed, {**item, "official_time": None}]}

        assessor.refresh_goal_evidence("partial", Garmin(), Runalyze())
        assert [r["seconds"] for r in goal_store.get_race_results("partial")] == [18240]


class TestReportLine:
    _LINE = "🎯 GCS (mục tiêu 4:15): 8%, dự báo về đích 4:45"

    def test_replaces_a_score_the_model_wrote(self):
        report = "TIÊU ĐỀ\n🎯 GCS (4:15): 72%, ổn\n👉 Mai: nghỉ"
        assert assessor.place_gcs_line(report, self._LINE) == (
            f"TIÊU ĐỀ\n{self._LINE}\n👉 Mai: nghỉ"
        )

    def test_removes_an_invented_score_when_there_is_no_assessment(self):
        assert assessor.place_gcs_line("A\n🎯 GCS: 72%", "") == "A"

    def test_appends_when_there_is_no_next_workout(self):
        assert assessor.place_gcs_line("A", self._LINE) == f"A\n{self._LINE}"
