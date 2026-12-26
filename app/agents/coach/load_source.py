"""One ACWR for the whole coach: Garmin's, or the app's own when Garmin has none."""

from datetime import date

from app.core.database import get_garmin_daily_metrics

_MAX_STALE_DAYS = 1


def prefer_garmin_acwr(user_id: str, own: dict) -> dict:
    """Return Garmin's ACWR in the shape of ``calculate_acwr``, else ``own``."""
    from app.agents.coach.utils import calculate_acwr

    row = get_garmin_daily_metrics(
        str(user_id), date.today().isoformat(), max_stale_days=_MAX_STALE_DAYS
    )
    ratio = (row or {}).get("garmin_acwr")
    if not ratio:
        return own
    rated = calculate_acwr(ratio, 4.0)
    return {"acwr": rated["acwr"], "status": f"{rated['status']}, theo Garmin"}
