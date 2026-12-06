"""Tests for the Home Assistant-free forecast logic (api.py / helpers.py)."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import asyncio

from buienwatch_pure.api import (
    BuienwatchParseError,
    RainSample,
    _parse_buienalarm,
    _parse_buienradar,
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
    assert (gauges.current, gauges.peak, gauges.minimum) == (0.0, 0.0, 0.0)
    assert gauges.minutes_until_start is None
    assert gauges.minutes_until_stop is None


def test_gauges_shower_later():
    values = [0.0] * 6 + [1.0, 3.0, 1.0] + [0.0] * 15
    gauges = compute_gauges(combine_samples(series(values), None, now=NOW))
    assert gauges.current == 0.0
    assert gauges.peak == 3.0
    assert gauges.minimum == 0.0
    assert gauges.minutes_until_start == 30
    assert gauges.minutes_until_stop == 45


def test_gauges_rain_through_end_of_window():
    values = [0.0] * 6 + [1.0] * 18
    gauges = compute_gauges(combine_samples(series(values), None, now=NOW))
    assert gauges.minutes_until_start == 30
    assert gauges.minutes_until_stop is None


def test_gauges_empty():
    gauges = compute_gauges([])
    assert gauges.current is None and gauges.peak is None and gauges.minimum is None


def test_buienradar_code_conversion():
    assert _buienradar_code_to_mm_per_hour(77) == pytest.approx(0.1)
    assert _buienradar_code_to_mm_per_hour(109) == pytest.approx(1.0)
    assert _buienradar_code_to_mm_per_hour(141) == pytest.approx(10.0)
    assert _buienradar_code_to_mm_per_hour(0) == 0.0  # Buienradar's "dry"
    assert 0 < _buienradar_code_to_mm_per_hour(1) < 0.001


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
    # A private loop: asyncio.run() would tear down the one other tests share.
    loop = asyncio.new_event_loop()
    try:
        with pytest.raises(BuienwatchParseError):
            loop.run_until_complete(async_fetch_buienalarm(_FakeSession(), 52.37, 4.89))
    finally:
        loop.close()


def test_parse_buienradar_skips_malformed_lines():
    now = datetime(2026, 12, 6, 18, 32, tzinfo=AMS)
    text = "000|18:35\n\ngarbage\nabc|18:40\n077|24:00\n109|18:45\r\n141|18:5x\n"
    samples = _parse_buienradar(text, now=now)
    assert [(s.time.hour, s.time.minute, round(s.mm_per_hour, 3)) for s in samples] == [
        (18, 35, 0.0),
        (18, 45, 1.0),
    ]
    assert _parse_buienradar("Not found: location must be inside ...", now=now) == []


def _feed(start_utc, lines=24):
    """A Buienradar-style feed: HH:MM in Dutch local time, 5 minutes apart."""
    instants = [start_utc + timedelta(minutes=5 * i) for i in range(lines)]
    text = "\n".join(f"109|{t.astimezone(AMS):%H:%M}" for t in instants)
    return instants, text


@pytest.mark.parametrize(
    ("first_poll", "polls"),
    [
        (datetime(2026, 10, 24, 22, 0, tzinfo=timezone.utc), 5 * 60),  # clocks go back
        (datetime(2026, 3, 28, 23, 0, tzinfo=timezone.utc), 4 * 60),  # clocks go forward
        (datetime(2026, 12, 6, 21, 0, tzinfo=timezone.utc), 4 * 60),  # ordinary midnight
    ],
)
def test_whole_feed_resolves_at_every_minute(first_poll, polls):
    """Every reading of every feed resolves to the instant it was written for."""
    for minute in range(polls):
        now = first_poll + timedelta(minutes=minute)
        # The feed starts at the upcoming 5-minute mark.
        start = now.replace(second=0) + timedelta(minutes=5 - now.minute % 5)
        instants, text = _feed(start)
        samples = _parse_buienradar(text, now=now.astimezone(AMS))
        assert [s.time.astimezone(timezone.utc) for s in samples] == instants, now


def test_parse_buienalarm():
    payload = {
        "summary": {"source": "radar-nl"},
        "data": [
            {"timestamp": 1796579700, "precipitationrate": 0.4},
            {"timestamp": 1796580000, "precipitationrate": None},
        ],
    }
    samples = _parse_buienalarm(payload)
    assert [s.mm_per_hour for s in samples] == [0.4, 0.0]
    assert samples[0].time == datetime(2026, 12, 6, 17, 55, tzinfo=timezone.utc)
    assert samples[0].radar_source == "radar-nl"
    assert _parse_buienalarm({"summary": None, "data": []}) == []


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        {"summary": {}},
        {"data": [{"precipitationrate": 1.0}]},
        {"data": [{"timestamp": 10**20, "precipitationrate": 1.0}]},
        {"data": [{"timestamp": "soon", "precipitationrate": 1.0}]},
        {"data": [{"timestamp": 1796579700, "precipitationrate": "wet"}]},
        {"data": 5},
    ],
)
def test_parse_buienalarm_rejects_unexpected_shapes(payload):
    with pytest.raises(BuienwatchParseError):
        _parse_buienalarm(payload)


def test_gauges_minimum_of_continuous_rain():
    values = [2.0] * 10 + [0.4] + [5.0] * 13
    gauges = compute_gauges(combine_samples(series(values), None, now=NOW))
    assert (gauges.minimum, gauges.peak, gauges.current) == (0.4, 5.0, 2.0)
