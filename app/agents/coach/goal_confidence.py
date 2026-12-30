"""Goal Confidence Score: the probability of finishing within the goal time.

Pure functions, no I/O and no language model. Watch predictions are corrected by how
the athlete's own recent races compared with them, then combined with other forecasts.
Errors observed in past races decide how wide the forecast is.
"""

from dataclasses import dataclass
from math import exp, log, sqrt
from typing import Optional

# Only the latest races describe a runner whose fitness is changing.
RACES_FOR_CALIBRATION = 2
ERRORS_FOR_SPREAD = 3
# Race day (heat, stomach, pacing) varies this much even with a good forecast.
MIN_SPREAD = 0.05
# Used while past races cannot yet tell how wrong a forecast tends to be.
UNVERIFIED_SPREAD = 0.08
MAX_GCS = 99


@dataclass(frozen=True)
class PastRace:
    """A finished race and what the watch predicted just before it."""

    date: str
    seconds: float
    predicted: float


@dataclass(frozen=True)
class Forecast:
    label: str
    seconds: float
    spread: float  # relative error, e.g. 0.05 = 5%


@dataclass(frozen=True)
class Calibration:
    ratio: float
    spread: float
    races: int


def _ratio(races: list[PastRace]) -> float:
    recent = races[-RACES_FOR_CALIBRATION:]
    return exp(sum(log(r.seconds / r.predicted) for r in recent) / len(recent))


def walk_forward_errors(races: list[PastRace]) -> list[float]:
    """Error of each race's forecast, using only races finished before it."""
    return [
        log(race.seconds / (race.predicted * _ratio(races[:i])))
        for i, race in enumerate(races)
        if i >= RACES_FOR_CALIBRATION
    ]


def calibrate(races: list[PastRace]) -> Optional[Calibration]:
    """Learn the athlete's usual gap to the prediction. ``races`` is oldest first."""
    if not races:
        return None
    errors = walk_forward_errors(races)[-ERRORS_FOR_SPREAD:]
    spread = (
        max(MIN_SPREAD, sqrt(sum(e * e for e in errors) / len(errors)))
        if errors
        else UNVERIFIED_SPREAD
    )
    return Calibration(_ratio(races), spread, len(races))


def combine(forecasts: list[Forecast]) -> Forecast:
    """Weight forecasts by accuracy. Disagreement between them widens the result."""
    weights = [1 / f.spread**2 for f in forecasts]
    total = sum(weights)
    centre = sum(w * log(f.seconds) for w, f in zip(weights, forecasts)) / total
    variance = (
        sum(
            w * (f.spread**2 + (log(f.seconds) - centre) ** 2)
            for w, f in zip(weights, forecasts)
        )
        / total
    )
    return Forecast("Tổng hợp", exp(centre), sqrt(variance))


def _t4_cdf(t: float) -> float:
    """Student t with 4 degrees of freedom: heavier tails for few observations."""
    scaled = 1 + t * t / 4
    return 0.5 + 0.375 * t / sqrt(scaled) * (1 - t * t / scaled / 12)


def probability_within(goal_seconds: float, forecast: Forecast) -> float:
    return _t4_cdf(log(goal_seconds / forecast.seconds) / forecast.spread)


def time_for_probability(probability: float, forecast: Forecast) -> float:
    """Finish time in seconds that is reached with the given probability."""
    low, high = -50.0, 50.0
    for _ in range(60):
        middle = (low + high) / 2
        if _t4_cdf(middle) < probability:
            low = middle
        else:
            high = middle
    return forecast.seconds * exp(low * forecast.spread)


def to_gcs(probability: float) -> int:
    """Never 0 or 100: a race is not decided in advance."""
    return min(MAX_GCS, max(1, round(probability * 100)))
