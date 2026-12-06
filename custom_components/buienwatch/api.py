"""Thin async HTTP clients for the Buienradar and Buienalarm nowcast APIs.

Both endpoints are unofficial and unauthenticated. This module only handles
transport and raw parsing into a shared ``RainSample`` model — combining the
two sources and deriving the bar graph/gauges lives in helpers.py.
"""
from __future__ import annotations

import logging
import random
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import aiohttp

from .const import BUIENALARM_URL, BUIENRADAR_URL, REQUEST_TIMEOUT_SECONDS

_LOGGER = logging.getLogger(__name__)

_TIMEOUT = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_SECONDS)

# Buienradar's plain-text feed reports HH:MM in Dutch local time, regardless
# of the timezone the Home Assistant host itself is configured with — pin it
# explicitly rather than relying on the process's ambiguous system timezone.
_BUIENRADAR_TZ = ZoneInfo("Europe/Amsterdam")


@dataclass(frozen=True)
class RainSample:
    """A single (time, intensity) forecast reading, already in mm/h.

    ``radar_source`` is only ever set by Buienalarm — it's that API's own
    label for which backing radar composite served the reading (e.g.
    "radar-nl" inside NL/BE, "radar-westeurope" nearby, "radar-world" as a
    coarser global fallback further out). Buienradar has no equivalent
    concept and always leaves this ``None``.
    """

    time: datetime
    mm_per_hour: float
    radar_source: str | None = None


class BuienwatchApiError(Exception):
    """Base error for a failed upstream request."""


class BuienwatchConnectionError(BuienwatchApiError):
    """Raised when the upstream endpoint could not be reached in time."""


class BuienwatchParseError(BuienwatchApiError):
    """Raised when the upstream response could not be parsed."""


def _cachebuster() -> str:
    """Return a cache-busting query value, mirroring the upstream convention."""
    return str(random.randint(0, 999_999_999_999_999))


def _buienradar_code_to_mm_per_hour(code: int) -> float:
    """Convert a Buienradar 0-255 log-scale code to mm/h.

    Code 0 is Buienradar's "dry" and maps to exactly 0.0 — the formula alone
    would give 0.0004 mm/h, leaving intensity sensors never quite at zero.
    """
    if code <= 0:
        return 0.0
    return 10 ** ((code - 109) / 32)


def _first_occurrence(hour: int, minute: int, *, not_before: datetime) -> datetime:
    """Return the first time the Dutch wall clock reads HH:MM at/after ``not_before``.

    Considers both passes of the repeated hour on the night the clocks go
    back, and compares in UTC — same-timezone datetimes compare by wall
    clock, which is exactly what's ambiguous there.
    """
    local = not_before.astimezone(_BUIENRADAR_TZ)
    earliest = not_before.astimezone(timezone.utc)
    candidates = sorted(
        (
            (local + timedelta(days=days)).replace(
                hour=hour, minute=minute, second=0, microsecond=0, fold=fold
            )
            for days in (0, 1)
            for fold in (0, 1)
        ),
        key=lambda candidate: candidate.astimezone(timezone.utc),
    )
    for candidate in candidates:
        if candidate.astimezone(timezone.utc) >= earliest:
            return candidate
    return candidates[-1]  # pragma: no cover - tomorrow is always late enough


def _resolve_buienradar_time(hour: int, minute: int, *, now: datetime) -> datetime:
    """Resolve the feed's first bare HH:MM reading to a full datetime near ``now``.

    Buienradar's plain-text feed carries no date, only a time-of-day in
    Europe/Amsterdam local time. Readings run forward from "now", so the
    first one is the first moment that wall-clock time occurs from half an
    hour before ``now`` onwards — which lands on tomorrow for a
    just-after-midnight reading seen late in the evening.
    """
    # Subtract in UTC: arithmetic on a zone-aware local time moves the wall
    # clock, which is off by an hour across a clock change.
    not_before = now.astimezone(timezone.utc) - timedelta(minutes=30)
    return _first_occurrence(hour, minute, not_before=not_before)


def _resolve_buienradar_times(
    readings: list[tuple[int, int]], *, now: datetime
) -> list[datetime]:
    """Resolve a whole feed's HH:MM readings, in feed order.

    Only the first reading is anchored to ``now``; each later one is the
    first occurrence at or after its predecessor. That ordering is what tells
    the two 02:xx hours apart on the night the clocks go back, when one feed
    contains both.
    """
    resolved: list[datetime] = []
    for hour, minute in readings:
        if resolved:
            resolved.append(_first_occurrence(hour, minute, not_before=resolved[-1]))
        else:
            resolved.append(_resolve_buienradar_time(hour, minute, now=now))
    return resolved


def _parse_buienradar(text: str, *, now: datetime) -> list[RainSample]:
    """Parse Buienradar's ``XXX|HH:MM`` lines into samples, skipping malformed ones."""
    codes: list[int] = []
    readings: list[tuple[int, int]] = []
    for line in text.splitlines():
        code_str, separator, time_str = line.strip().partition("|")
        if not separator:
            continue
        try:
            code = int(code_str[:3])
            hour, minute = (int(part) for part in time_str.strip().split(":"))
        except ValueError:
            continue
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            continue
        codes.append(code)
        readings.append((hour, minute))

    return [
        RainSample(time=time, mm_per_hour=_buienradar_code_to_mm_per_hour(code))
        for code, time in zip(codes, _resolve_buienradar_times(readings, now=now))
    ]


def _describe(err: Exception) -> str:
    """Describe a transport error without its text.

    Some aiohttp errors (e.g. TooManyRedirects) include the request URL in
    ``str(err)``, and the URL carries the tracked person's coordinates.
    """
    return type(err).__name__


async def async_fetch_buienradar(
    session: aiohttp.ClientSession, lat: float, lon: float
) -> list[RainSample]:
    """Fetch and parse the Buienradar nowcast for a location."""
    url = BUIENRADAR_URL.format(lat=lat, lon=lon, cachebuster=_cachebuster())
    try:
        async with session.get(url, timeout=_TIMEOUT) as response:
            if response.status != 200:
                raise BuienwatchParseError(
                    f"Buienradar returned HTTP {response.status}"
                )
            text = await response.text()
    except TimeoutError as err:
        raise BuienwatchConnectionError("Timed out contacting Buienradar") from err
    except aiohttp.ClientError as err:
        raise BuienwatchConnectionError(
            f"Error contacting Buienradar: {_describe(err)}"
        ) from err

    samples = _parse_buienradar(text, now=datetime.now(_BUIENRADAR_TZ))
    if not samples:
        raise BuienwatchParseError("Buienradar response contained no readings")
    return samples


def _parse_buienalarm(payload: object) -> list[RainSample]:
    """Parse Buienalarm's JSON payload into samples."""
    try:
        radar_source = (payload.get("summary") or {}).get("source")
        return [
            RainSample(
                time=datetime.fromtimestamp(item["timestamp"], tz=timezone.utc),
                # An explicit null rate means "no precipitation", not garbage.
                mm_per_hour=float(item.get("precipitationrate") or 0.0),
                radar_source=radar_source,
            )
            for item in payload["data"]
        ]
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError, OSError) as err:
        raise BuienwatchParseError(
            f"Could not parse Buienalarm response: {type(err).__name__}"
        ) from err


async def async_fetch_buienalarm(
    session: aiohttp.ClientSession, lat: float, lon: float
) -> list[RainSample]:
    """Fetch and parse the Buienalarm nowcast for a location."""
    url = BUIENALARM_URL.format(lat=lat, lon=lon, cachebuster=_cachebuster())
    try:
        async with session.get(url, timeout=_TIMEOUT) as response:
            if response.status != 200:
                raise BuienwatchParseError(
                    f"Buienalarm returned HTTP {response.status}"
                )
            payload = await response.json(content_type=None)
    except ValueError as err:
        raise BuienwatchParseError("Buienalarm returned invalid JSON") from err
    except TimeoutError as err:
        raise BuienwatchConnectionError("Timed out contacting Buienalarm") from err
    except aiohttp.ClientError as err:
        raise BuienwatchConnectionError(
            f"Error contacting Buienalarm: {_describe(err)}"
        ) from err

    samples = _parse_buienalarm(payload)
    if not samples:
        raise BuienwatchParseError("Buienalarm response contained no readings")
    return samples
