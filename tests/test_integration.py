"""Tests that run the integration inside a real Home Assistant core.

Skipped unless ``pytest-homeassistant-custom-component`` is installed.
"""
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import logging

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.config_entries import SOURCE_USER, ConfigEntryState  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.data_entry_flow import FlowResultType  # noqa: E402
from homeassistant.helpers import device_registry as dr, entity_registry as er  # noqa: E402
from homeassistant.util import dt as dt_util  # noqa: E402
from pytest_homeassistant_custom_component.common import (  # noqa: E402
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.buienwatch.api import (  # noqa: E402
    BuienwatchConnectionError,
    BuienwatchParseError,
    RainSample,
)
from custom_components.buienwatch.const import DOMAIN  # noqa: E402
from custom_components.buienwatch.diagnostics import (  # noqa: E402
    async_get_config_entry_diagnostics,
)

PERSON = "person.guy"
TRACKER = "device_tracker.phone"
COORDINATOR = "custom_components.buienwatch.coordinator"


def rain(value: float, *, radar_source: str | None = None) -> list[RainSample]:
    start = dt_util.utcnow().replace(second=0, microsecond=0)
    start -= timedelta(minutes=start.minute % 5)
    return [
        RainSample(start + timedelta(minutes=5 * i), value, radar_source)
        for i in range(24)
    ]


@pytest.fixture(autouse=True)
def _enable_custom_integrations(enable_custom_integrations, freezer):
    """Let Home Assistant load custom_components/buienwatch, at a fixed time.

    Mid-slot, so building samples and combining them can't straddle a
    5-minute boundary.
    """
    freezer.move_to("2026-12-06 12:02:00+00:00")


@pytest.fixture
def buienradar():
    with patch(f"{COORDINATOR}.async_fetch_buienradar", AsyncMock(return_value=rain(0.0))) as mock:
        yield mock


@pytest.fixture
def buienalarm():
    with patch(
        f"{COORDINATOR}.async_fetch_buienalarm",
        AsyncMock(return_value=rain(0.0, radar_source="radar-nl")),
    ) as mock:
        yield mock


@pytest.fixture
def located(hass: HomeAssistant):
    hass.states.async_set(
        PERSON, "home", {"latitude": 52.37, "longitude": 4.89, "friendly_name": "Guy"}
    )
    hass.states.async_set(
        TRACKER, "not_home", {"latitude": 51.92, "longitude": 4.48, "friendly_name": "Phone"}
    )


async def setup_entry(hass: HomeAssistant, **kwargs) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Rain – Guy",
        unique_id=PERSON,
        data={"tracked_entity_id": PERSON},
        **kwargs,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_user_flow_creates_entry(hass, located, buienradar, buienalarm):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"tracked_entity_id": PERSON}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Rain – Guy"
    assert result["data"] == {"tracked_entity_id": PERSON}


async def test_user_flow_rejects_duplicate(hass, located, buienradar, buienalarm):
    await setup_entry(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"tracked_entity_id": PERSON}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_entities_and_combined_forecast(hass, located, buienradar, buienalarm):
    buienradar.return_value = rain(1.0)
    await setup_entry(hass)

    assert hass.states.get("sensor.rain_guy_forecast").state == "▅" * 8
    assert float(hass.states.get("sensor.rain_guy_current_intensity").state) == 1.0
    assert float(hass.states.get("sensor.rain_guy_peak_intensity").state) == 1.0
    # Buienradar says 1.0 throughout and Buienalarm 0.0; max-per-slot wins.
    assert float(hass.states.get("sensor.rain_guy_minimum_intensity").state) == 1.0
    assert hass.states.get("sensor.rain_guy_starts_in").state == "0"
    assert hass.states.get("select.rain_guy_data_source").state == "combined"
    # Raw per-source sensors are opt-in.
    assert hass.states.get("sensor.rain_guy_buienradar_raw_data") is None
    buienradar.assert_awaited_once()
    assert buienradar.await_args.args[1:] == (52.37, 4.89)


async def test_combined_survives_one_source_failing(hass, located, buienradar, buienalarm):
    buienradar.side_effect = BuienwatchConnectionError("down")
    await setup_entry(hass)
    state = hass.states.get("sensor.rain_guy_forecast")
    assert state.state == "▁" * 8
    assert state.attributes["buienradar_available"] is False
    assert state.attributes["buienalarm_available"] is True


async def test_select_switches_source_without_reload(hass, located, buienradar, buienalarm):
    entry = await setup_entry(hass)
    buienradar.reset_mock()
    buienalarm.reset_mock()

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": "select.rain_guy_data_source", "option": "buienalarm"},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert entry.options["data_source"] == "buienalarm"
    buienalarm.assert_awaited()
    buienradar.assert_not_awaited()
    assert hass.states.get("sensor.rain_guy_forecast").attributes["data_source_mode"] == "buienalarm"


async def test_options_flow_keeps_data_source(hass, located, buienradar, buienalarm):
    entry = await setup_entry(hass, options={"data_source": "buienalarm"})

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"poll_interval": 10}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    # The data source field defaults to what was already stored.
    assert entry.options == {"data_source": "buienalarm", "poll_interval": 10}
    assert isinstance(entry.options["poll_interval"], int)
    assert entry.runtime_data.update_interval == timedelta(minutes=10)


async def test_unique_ids_migrate_to_entry_id(hass, located, buienradar, buienalarm):
    entry = MockConfigEntry(
        domain=DOMAIN, title="Rain – Guy", unique_id=PERSON, data={"tracked_entity_id": PERSON}
    )
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    old = registry.async_get_or_create(
        "sensor", DOMAIN, f"{PERSON}_bar_graph", config_entry=entry, suggested_object_id="my_rain"
    )
    old_select = registry.async_get_or_create(
        "select", DOMAIN, f"{PERSON}_data_source", config_entry=entry
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    migrated = registry.async_get(old.entity_id)
    assert migrated.entity_id == "sensor.my_rain"
    assert migrated.unique_id == f"{entry.entry_id}_bar_graph"
    assert registry.async_get(old_select.entity_id).unique_id == f"{entry.entry_id}_data_source"
    # The pre-existing registry entries were reused, not duplicated.
    assert hass.states.get("sensor.my_rain").state == "▁" * 8
    entries = er.async_entries_for_config_entry(registry, entry.entry_id)
    assert len(entries) == 9
    assert all(e.unique_id.startswith(entry.entry_id) for e in entries)

    # Setting up again is a no-op.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert len(er.async_entries_for_config_entry(registry, entry.entry_id)) == 9


async def test_reconfigure_switches_tracked_entity(hass, located, buienradar, buienalarm):
    entry = await setup_entry(hass)
    buienradar.reset_mock()

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"tracked_entity_id": TRACKER}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {"tracked_entity_id": TRACKER}
    assert entry.unique_id == TRACKER
    assert entry.title == "Rain – Phone"
    # Refetched for the new entity's location, same entities as before.
    assert buienradar.await_args.args[1:] == (51.92, 4.48)
    assert hass.states.get("sensor.rain_guy_forecast").state == "▁" * 8
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert device.name == "Rain – Phone"


async def test_reconfigure_rejects_entity_used_by_another_entry(
    hass, located, buienradar, buienalarm
):
    await setup_entry(hass)
    other = MockConfigEntry(
        domain=DOMAIN, title="Rain – Phone", unique_id=TRACKER, data={"tracked_entity_id": TRACKER}
    )
    other.add_to_hass(hass)

    result = await other.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"tracked_entity_id": PERSON}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert other.data == {"tracked_entity_id": TRACKER}


async def test_diagnostics_redact_location(hass, located, buienradar, buienalarm):
    entry = await setup_entry(hass)
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["forecast"]["latitude"] == "**REDACTED**"
    assert diagnostics["forecast"]["longitude"] == "**REDACTED**"
    assert diagnostics["forecast"]["buienalarm_radar_source"] == "radar-nl"
    assert len(diagnostics["forecast"]["buienradar_samples"]) == 24
    assert diagnostics["entry"]["data"] == {"tracked_entity_id": PERSON}


async def test_unload(hass, located, buienradar, buienalarm):
    entry = await setup_entry(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.rain_guy_forecast").state == "unavailable"


async def test_zone_fallback_for_tracker_without_coordinates(hass, buienradar, buienalarm):
    hass.states.async_set("zone.home", "0", {"latitude": 52.1, "longitude": 5.1})
    hass.states.async_set(PERSON, "home", {"friendly_name": "Guy"})
    await setup_entry(hass)
    assert buienradar.await_args.args[1:] == (52.1, 5.1)


async def test_in_zones_fallback(hass, buienradar, buienalarm):
    hass.states.async_set("zone.work", "0", {"latitude": 51.5, "longitude": 4.5})
    hass.states.async_set(PERSON, "Work", {"friendly_name": "Guy", "in_zones": ["zone.work"]})
    await setup_entry(hass)
    assert buienradar.await_args.args[1:] == (51.5, 4.5)


async def test_user_flow_refuses_entity_without_location(hass, buienradar, buienalarm):
    hass.states.async_set(PERSON, "not_home", {"friendly_name": "Guy"})
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"tracked_entity_id": PERSON}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "no_location"}

    hass.states.async_set(PERSON, "not_home", {"latitude": 52.37, "longitude": 4.89})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"tracked_entity_id": PERSON}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_no_location_fails_setup(hass, buienradar, buienalarm):
    hass.states.async_set(PERSON, "not_home", {"friendly_name": "Guy"})
    entry = MockConfigEntry(domain=DOMAIN, unique_id=PERSON, data={"tracked_entity_id": PERSON})
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    buienradar.assert_not_awaited()


async def test_source_outage_is_logged_once(hass, located, buienradar, buienalarm, caplog):
    buienradar.side_effect = BuienwatchConnectionError("down")
    entry = await setup_entry(hass)
    coordinator = entry.runtime_data
    await coordinator.async_refresh()
    await coordinator.async_refresh()

    def records(level):
        return [r for r in caplog.records if r.levelno == level and "Buienradar" in r.message]

    assert len(records(logging.WARNING)) == 1

    buienradar.side_effect = None
    with caplog.at_level(logging.INFO):
        await coordinator.async_refresh()
    assert len(records(logging.INFO)) == 1
    assert hass.states.get("sensor.rain_guy_forecast").attributes["buienradar_available"] is True


async def test_raw_sensor_samples_are_not_recorded(hass, located, buienradar, buienalarm):
    entry = await setup_entry(hass)
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_buienalarm_raw")
    registry.async_update_entity(entity_id, disabled_by=None)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state.state == "ok"
    assert len(state.attributes["samples"]) == 24
    assert state.attributes["radar_source"] == "radar-nl"
    entity = hass.data["entity_components"]["sensor"].get_entity(entity_id)
    # The set the recorder actually consults, not just the class attribute.
    assert "samples" in entity._Entity__combined_unrecorded_attributes
    assert "radar_source" not in entity._Entity__combined_unrecorded_attributes


async def enable_raw_sensors(hass, entry):
    registry = er.async_get(hass)
    ids = {}
    for source in ("buienradar", "buienalarm"):
        ids[source] = registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_{source}_raw")
        registry.async_update_entity(ids[source], disabled_by=None)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    return ids


@pytest.mark.parametrize(
    ("mode", "radar_fails", "alarm_fails", "radar_state", "alarm_state", "graph"),
    [
        ("buienradar", False, False, "ok", "not_queried", "▅"),
        ("buienalarm", False, False, "not_queried", "ok", "▇"),
        ("combined", False, False, "ok", "ok", "▇"),
        ("combined", True, False, "failed", "ok", "▇"),
        ("buienradar_primary", False, False, "ok", "not_queried", "▅"),
        ("buienradar_primary", True, False, "failed", "ok", "▇"),
        ("buienalarm_primary", False, False, "not_queried", "ok", "▇"),
        ("buienalarm_primary", False, True, "ok", "failed", "▅"),
    ],
)
async def test_modes_attribute_samples_to_the_right_source(
    hass, located, buienradar, buienalarm, mode, radar_fails, alarm_fails,
    radar_state, alarm_state, graph,
):
    buienradar.return_value = rain(1.0)  # ▅
    buienalarm.return_value = rain(3.0, radar_source="radar-nl")  # ▇
    entry = await setup_entry(hass, options={"data_source": mode})
    if radar_fails:
        buienradar.side_effect = BuienwatchParseError("HTTP 404")
    if alarm_fails:
        buienalarm.side_effect = BuienwatchConnectionError("down")
    ids = await enable_raw_sensors(hass, entry)

    radar, alarm = hass.states.get(ids["buienradar"]), hass.states.get(ids["buienalarm"])
    assert (radar.state, alarm.state) == (radar_state, alarm_state)
    assert hass.states.get("sensor.rain_guy_forecast").state == graph * 8
    if radar_state == "ok":
        assert radar.attributes["samples"][0]["mm_per_hour"] == 1.0
        assert radar.attributes["radar_source"] is None
    else:
        assert radar.attributes["samples"] is None
    if alarm_state == "ok":
        assert alarm.attributes["samples"][0]["mm_per_hour"] == 3.0
        assert alarm.attributes["radar_source"] == "radar-nl"
    else:
        assert alarm.attributes["samples"] is None


async def test_select_stays_usable_when_the_source_fails(hass, located, buienradar, buienalarm):
    entry = await setup_entry(hass, options={"data_source": "buienradar"})
    buienradar.side_effect = BuienwatchParseError("HTTP 404")  # e.g. now abroad
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.rain_guy_forecast").state == "unavailable"
    assert hass.states.get("select.rain_guy_data_source").state == "buienradar"

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": "select.rain_guy_data_source", "option": "buienalarm"},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert entry.options["data_source"] == "buienalarm"
    assert hass.states.get("sensor.rain_guy_forecast").state == "▁" * 8


async def test_options_flow_recovers_entry_that_cannot_set_up(
    hass, located, buienradar, buienalarm
):
    buienradar.side_effect = BuienwatchParseError("HTTP 404")
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Rain – Guy",
        unique_id=PERSON,
        data={"tracked_entity_id": PERSON},
        options={"data_source": "buienradar"},
    )
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"poll_interval": 5, "data_source": "buienalarm"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {"data_source": "buienalarm", "poll_interval": 5}

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED


async def test_select_change_fetches_once(hass, located, buienradar, buienalarm, freezer):
    await setup_entry(hass)
    buienalarm.reset_mock()
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": "select.rain_guy_data_source", "option": "buienalarm"},
        blocking=True,
    )
    await hass.async_block_till_done()
    # Past the refresh debouncer's cooldown, where a queued second request would run.
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert buienalarm.await_count == 1


async def test_migration_survives_old_and_new_ids_side_by_side(
    hass, located, buienradar, buienalarm
):
    entry = MockConfigEntry(
        domain=DOMAIN, title="Rain – Guy", unique_id=PERSON, data={"tracked_entity_id": PERSON}
    )
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    kept = registry.async_get_or_create(
        "sensor", DOMAIN, f"{entry.entry_id}_bar_graph", config_entry=entry,
        suggested_object_id="rain_guy_forecast",
    )
    stale = registry.async_get_or_create(
        "sensor", DOMAIN, f"{PERSON}_bar_graph", config_entry=entry,
        suggested_object_id="rain_guy_forecast_2",
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert registry.async_get(stale.entity_id) is None
    assert registry.async_get(kept.entity_id).unique_id == f"{entry.entry_id}_bar_graph"
    assert len(er.async_entries_for_config_entry(registry, entry.entry_id)) == 9


async def test_reconfigure_when_old_entity_is_gone(hass, located, buienradar, buienalarm):
    hass.states.async_remove(PERSON)
    entry = MockConfigEntry(
        domain=DOMAIN, title="Rain – Guy", unique_id=PERSON, data={"tracked_entity_id": PERSON}
    )
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"tracked_entity_id": TRACKER}
    )
    await hass.async_block_till_done()

    assert result["reason"] == "reconfigure_successful"
    assert entry.title == "Rain – Phone"
    assert entry.state is ConfigEntryState.LOADED
    assert buienradar.await_args.args[1:] == (51.92, 4.48)


async def test_reconfigure_keeps_a_custom_title(hass, located, buienradar, buienalarm):
    entry = await setup_entry(hass)
    hass.config_entries.async_update_entry(entry, title="Regen")
    await hass.async_block_till_done()
    result = await entry.start_reconfigure_flow(hass)
    await hass.config_entries.flow.async_configure(
        result["flow_id"], {"tracked_entity_id": TRACKER}
    )
    assert entry.title == "Regen"


async def test_update_failure_then_recovery(hass, located, buienradar, buienalarm):
    entry = await setup_entry(hass)
    coordinator = entry.runtime_data
    hass.states.async_set(PERSON, "unavailable")
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.rain_guy_forecast").state == "unavailable"

    hass.states.async_set(PERSON, "home", {"latitude": 52.37, "longitude": 4.89})
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.rain_guy_forecast").state == "▁" * 8


async def test_device_is_a_service(hass, located, buienradar, buienalarm):
    entry = await setup_entry(hass)
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert device.entry_type is dr.DeviceEntryType.SERVICE
