"""Tests for the Home Assistant-free forecast logic (api.py / helpers.py)."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import asyncio

from buienwatch_pure.api import (
    BuienwatchParseError,
    RainSample,
    async_fetch_buienalarm,
    _buienradar_code_to_mm_per_hour,
    _resolve_buienradar_time,
)
from buienwatch_pure.helpers import build_bar_graph, combine_samples, compute_gauges

GRID_START = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
NOW = GRID_START + timedelta(minutes=3)
AMS = ZoneInfo("Europe/Amsterdam")


def series(values, *, first_slot=0):
    """Build 5-minute samples starting ``first_slot`` slots after GRID_START."""
    return [
        RainSample(GRID_START + timedelta(minutes=5 * (first_slot + i)), value)
        for i, value in enumerate(values)
    ]


def rates(samples):
    return [sample.mm_per_hour for sample in samples]


def test_combine_returns_full_window_starting_at_current_slot():
    combined = combine_samples(series([0.0] * 24), None, now=NOW)
    assert len(combined) == 24
    assert combined[0].time == GRID_START
    assert combined[-1].time == GRID_START + timedelta(minutes=115)


def test_combine_takes_max_per_slot():
    combined = combine_samples(
        series([1.0, 0.0, 2.0]), series([0.5, 3.0, 0.0]), now=NOW
    )
    assert rates(combined)[:3] == [1.0, 3.0, 2.0]


def test_combine_treats_missing_slots_as_dry():
    combined = combine_samples(series([1.0] * 6), None, now=NOW)
    assert rates(combined) == [1.0] * 6 + [0.0] * 18


def test_combine_ignores_samples_outside_window():
    past = RainSample(GRID_START - timedelta(minutes=30), 9.0)
    future = RainSample(GRID_START + timedelta(hours=3), 9.0)
    assert rates(combine_samples([past, future], None, now=NOW)) == [0.0] * 24


def test_current_slot_backfilled_when_feed_starts_at_next_slot():
    # Buienradar's feed starts at the upcoming 5-minute mark.
    combined = combine_samples(series([2.0] * 23, first_slot=1), None, now=NOW)
    assert combined[0].mm_per_hour == 2.0
    assert compute_gauges(combined).current == 2.0
    assert compute_gauges(combined).minutes_until_start == 0


def test_current_slot_not_backfilled_over_real_data():
    # Buienalarm covers the current slot, so its (dry) reading stands.
    combined = combine_samples(
        series([2.0] * 23, first_slot=1), series([0.0] * 24), now=NOW
    )
    assert combined[0].mm_per_hour == 0.0


def test_current_slot_not_backfilled_across_longer_gap():
    combined = combine_samples(series([2.0] * 22, first_slot=2), None, now=NOW)
    assert rates(combined)[:3] == [0.0, 0.0, 2.0]


@pytest.mark.parametrize(
    ("mm_per_hour", "char"),
    [
        (0.0, "▁"),
        (0.0999, "▁"),
        (0.1, "▂"),
        (0.2054, "▃"),
        (0.5, "▄"),
        (1.0, "▅"),
        (2.0, "▆"),
        (5.0, "▇"),
        (9.99, "█"),
        (10.0, "▓"),
        (50.0, "▓"),
    ],
)
def test_bar_graph_characters(mm_per_hour, char):
    combined = combine_samples(series([mm_per_hour] * 24), None, now=NOW)
    assert build_bar_graph(combined) == char * 8


def test_bar_graph_uses_peak_of_each_15_minute_segment():
    values = [0.0] * 24
    values[4] = 1.0  # second segment
    values[23] = 20.0  # last segment
    combined = combine_samples(series(values), None, now=NOW)
    assert build_bar_graph(combined) == "▁▅▁▁▁▁▁▓"


def test_gauges_dry():
    gauges = compute_gauges(combine_samples(series([0.0] * 24), None, now=NOW))
    assert (gauges.current, gauges.peak) == (0.0, 0.0)
    assert gauges.minutes_until_start is None
    assert gauges.minutes_until_stop is None


def test_gauges_shower_later():
    values = [0.0] * 6 + [1.0, 3.0, 1.0] + [0.0] * 15
    gauges = compute_gauges(combine_samples(series(values), None, now=NOW))
    assert gauges.current == 0.0
    assert gauges.peak == 3.0
    assert gauges.minutes_until_start == 30
    assert gauges.minutes_until_stop == 45


def test_gauges_rain_through_end_of_window():
    values = [0.0] * 6 + [1.0] * 18
    gauges = compute_gauges(combine_samples(series(values), None, now=NOW))
    assert gauges.minutes_until_start == 30
    assert gauges.minutes_until_stop is None


def test_gauges_empty():
    gauges = compute_gauges([])
    assert gauges.current is None and gauges.peak is None


def test_buienradar_code_conversion():
    assert _buienradar_code_to_mm_per_hour(77) == pytest.approx(0.1)
    assert _buienradar_code_to_mm_per_hour(109) == pytest.approx(1.0)
    assert _buienradar_code_to_mm_per_hour(141) == pytest.approx(10.0)
    assert _buienradar_code_to_mm_per_hour(0) < 0.001


def test_buienradar_time_same_day():
    now = datetime(2026, 12, 6, 18, 32, tzinfo=AMS)
    assert _resolve_buienradar_time(18, 35, now=now) == datetime(
        2026, 12, 6, 18, 35, tzinfo=AMS
    )


def test_buienradar_time_rolls_over_midnight():
    now = datetime(2026, 12, 6, 23, 2, tzinfo=AMS)
    assert _resolve_buienradar_time(0, 5, now=now) == datetime(
        2026, 12, 7, 0, 5, tzinfo=AMS
    )


def test_buienradar_time_keeps_slightly_past_reading_today():
    now = datetime(2026, 12, 6, 18, 32, tzinfo=AMS)
    assert _resolve_buienradar_time(18, 30, now=now) == datetime(
        2026, 12, 6, 18, 30, tzinfo=AMS
    )


def test_buienradar_time_just_past_midnight_stays_today():
    now = datetime(2026, 12, 7, 0, 2, tzinfo=AMS)
    assert _resolve_buienradar_time(0, 0, now=now) == datetime(2026, 12, 7, 0, 0, tzinfo=AMS)


def test_buienradar_time_when_clocks_go_back():
    # 25 Oct 2026: 03:00 CEST becomes 02:00 CET, so 02:xx happens twice.
    utc = timezone.utc
    first_pass = datetime(2026, 10, 25, 0, 58, tzinfo=utc).astimezone(AMS)  # 02:58 CEST
    assert _resolve_buienradar_time(2, 0, now=first_pass).astimezone(utc) == datetime(
        2026, 10, 25, 1, 0, tzinfo=utc
    )  # the second 02:00, two minutes ahead
    before = datetime(2026, 10, 24, 23, 58, tzinfo=utc).astimezone(AMS)  # 01:58 CEST
    assert _resolve_buienradar_time(2, 5, now=before).astimezone(utc) == datetime(
        2026, 10, 25, 0, 5, tzinfo=utc
    )  # the first 02:05
    second_pass = datetime(2026, 10, 25, 1, 28, tzinfo=utc).astimezone(AMS)  # 02:28 CET
    assert _resolve_buienradar_time(2, 30, now=second_pass).astimezone(utc) == datetime(
        2026, 10, 25, 1, 30, tzinfo=utc
    )


def test_buienradar_time_when_clocks_go_forward():
    # 29 Mar 2026: 02:00 CET becomes 03:00 CEST.
    utc = timezone.utc
    now = datetime(2026, 3, 29, 0, 58, tzinfo=utc).astimezone(AMS)  # 01:58 CET
    assert _resolve_buienradar_time(3, 5, now=now).astimezone(utc) == datetime(
        2026, 3, 29, 1, 5, tzinfo=utc
    )


class _FakeResponse:
    status = 200

    async def json(self, content_type=None):
        raise ValueError("Expecting value: line 1 column 1 (char 0)")

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _FakeSession:
    def get(self, url, timeout=None):
        return _FakeResponse()


def test_buienalarm_invalid_json_is_a_parse_error():
    with pytest.raises(BuienwatchParseError):
        asyncio.run(async_fetch_buienalarm(_FakeSession(), 52.37, 4.89))
