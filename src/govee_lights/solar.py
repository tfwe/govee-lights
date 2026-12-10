"""Zero-dependency NOAA solar sunrise/sunset calculator and astral schedule tracker."""

from __future__ import annotations

import datetime as dt
import json
import math
from pathlib import Path
from typing import Any

ZENITH_OFFICIAL = 90.833  # degrees (standard sunrise/sunset including refraction)


def _solar_event_utc(
    day: dt.date,
    latitude: float,
    longitude: float,
    is_sunrise: bool,
) -> dt.datetime | None:
    """Compute UTC sunrise or sunset for a date using the NOAA/USNO algorithm."""
    n = day.timetuple().tm_yday
    lng_hour = longitude / 15.0
    t = n + ((6.0 if is_sunrise else 18.0) - lng_hour) / 24.0

    # Sun's mean anomaly
    m = (0.9856 * t) - 3.289

    # Sun's true longitude
    l_deg = (
        m
        + (1.916 * math.sin(math.radians(m)))
        + (0.020 * math.sin(math.radians(2.0 * m)))
        + 282.634
    ) % 360.0

    # Sun's right ascension
    ra = math.degrees(math.atan(0.91764 * math.tan(math.radians(l_deg)))) % 360.0
    l_quadrant = math.floor(l_deg / 90.0) * 90.0
    ra_quadrant = math.floor(ra / 90.0) * 90.0
    ra = (ra + (l_quadrant - ra_quadrant)) / 15.0

    # Sun's declination
    sin_dec = 0.39782 * math.sin(math.radians(l_deg))
    cos_dec = math.cos(math.asin(sin_dec))

    # Sun's local hour angle
    cos_h = (
        math.cos(math.radians(ZENITH_OFFICIAL)) - (sin_dec * math.sin(math.radians(latitude)))
    ) / (cos_dec * math.cos(math.radians(latitude)))
    if cos_h > 1.0 or cos_h < -1.0:
        return None  # polar day/night

    h_deg = 360.0 - math.degrees(math.acos(cos_h)) if is_sunrise else math.degrees(math.acos(cos_h))
    h_hours = h_deg / 15.0

    local_mean_time = h_hours + ra - (0.06571 * t) - 6.622
    ut_hours = (local_mean_time - lng_hour) % 24.0

    base = dt.datetime(day.year, day.month, day.day, tzinfo=dt.timezone.utc)
    return base + dt.timedelta(hours=ut_hours)


def sunrise_sunset_local(
    day: dt.date,
    latitude: float,
    longitude: float,
    tz: dt.tzinfo,
) -> tuple[dt.datetime | None, dt.datetime | None]:
    """Return (sunrise, sunset) in the requested local timezone for `day`.

    Because UTC dates can wrap across midnight for western longitudes, we check
    day-1, day, and day+1 and pick the event whose local date matches `day`.
    """
    sunrise_match: dt.datetime | None = None
    sunset_match: dt.datetime | None = None
    for delta in (-1, 0, 1):
        cand_day = day + dt.timedelta(days=delta)
        sr = _solar_event_utc(cand_day, latitude, longitude, is_sunrise=True)
        if sr is not None:
            sr_local = sr.astimezone(tz)
            if sr_local.date() == day:
                sunrise_match = sr_local
        ss = _solar_event_utc(cand_day, latitude, longitude, is_sunrise=False)
        if ss is not None:
            ss_local = ss.astimezone(tz)
            if ss_local.date() == day:
                sunset_match = ss_local
    return sunrise_match, sunset_match


def evaluate_astral_due(
    now: dt.datetime,
    latitude: float,
    longitude: float,
    state_file: Path,
    sunrise_offset_min: int = 180,
    sunset_offset_min: int = 165,
    window_minutes: int = 15,
) -> list[str]:
    """Determine which astral events ('sunrise', 'sunset') should fire at `now`.

    An event fires once per local calendar day when `scheduled <= now < scheduled + window`,
    recorded atomically in `state_file` so periodic timer ticks never double-fire.
    """
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")

    today = now.date()
    today_key = today.isoformat()
    sr, ss = sunrise_sunset_local(today, latitude, longitude, now.tzinfo)

    state: dict[str, Any] = {}
    if state_file.exists():
        try:
            loaded = json.loads(state_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                state = loaded
        except (OSError, ValueError):
            state = {}

    due: list[str] = []
    window = dt.timedelta(minutes=window_minutes)
    checks = [
        ("sunrise", sr + dt.timedelta(minutes=sunrise_offset_min) if sr else None),
        ("sunset", ss + dt.timedelta(minutes=sunset_offset_min) if ss else None),
    ]
    for name, target_dt in checks:
        if target_dt is None:
            continue
        if state.get(name) == today_key:
            continue
        if target_dt <= now < target_dt + window:
            due.append(name)
            state[name] = today_key

    if due:
        state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
        tmp.replace(state_file)
    return due
