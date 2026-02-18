"""Central timezone utilities for the application.

All business dates and user-facing times should use the application timezone
(typically America/Chicago). Internal duration math can continue to use UTC.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone, date, timedelta
from typing import Optional

from settings import settings


_DEFAULT_APP_TIMEZONE = "America/Chicago"


def get_app_timezone_name() -> str:
    """Return the configured application timezone name.

    Falls back to a sensible default if not configured.
    """
    tz_name = getattr(settings, "app_timezone", None)
    return tz_name or _DEFAULT_APP_TIMEZONE


def get_app_tz():
    """Get the application timezone object.

    Uses zoneinfo if available, otherwise falls back to UTC.
    """
    try:
        from zoneinfo import ZoneInfo  # type: ignore

        return ZoneInfo(get_app_timezone_name())
    except Exception:
        # Fallback: keep working even if zoneinfo is unavailable
        return timezone.utc


def now_local() -> datetime:
    """Current time in the application timezone (timezone-aware)."""
    return datetime.now(get_app_tz())


def today_local() -> date:
    """Today's date in the application timezone."""
    return now_local().date()


def yesterday_local() -> date:
    """Yesterday's date in the application timezone."""
    return today_local() - timedelta(days=1)


def today_str_ddmmyyyy() -> str:
    """Today's date as DD-MM-YYYY in the application timezone."""
    return today_local().strftime("%d-%m-%Y")


def utc_now() -> datetime:
    """Current time in UTC (timezone-aware)."""
    return datetime.now(timezone.utc)


def to_local(dt: datetime) -> datetime:
    """Convert a datetime to the application timezone.

    Naive datetimes are treated as UTC.
    """
    tz = get_app_tz()

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)

    return dt.astimezone(tz)


def configure_logging_timezone() -> None:
    """Configure Python's logging to emit timestamps in the app timezone.

    This patches logging.Formatter.converter so that all %(asctime)s
    values are formatted in the configured application timezone.
    Call this once early during startup *before* logging configuration.
    """

    tz = get_app_tz()

    def _converter(timestamp: float):
        dt = datetime.fromtimestamp(timestamp, tz)
        return dt.timetuple()

    logging.Formatter.converter = staticmethod(_converter)  # type: ignore[attr-defined]
