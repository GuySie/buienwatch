"""Tests that run the integration inside a real Home Assistant core.

Skipped unless ``pytest-homeassistant-custom-component`` is installed.
"""
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import logging

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.config_entries import SOURCE_USER  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.data_entry_flow import FlowResultType  # noqa: E402
from homeassistant.helpers import device_registry as dr, entity_registry as er  # noqa: E402
from homeassistant.util import dt as dt_util  # noqa: E402
from pytest_homeassistant_custom_component.common import MockConfigEntry  # noqa: E402

from custom_components.buienwatch.api import BuienwatchConnectionError, RainSample  # noqa: E402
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
def _enable_custom_integrations(enable_custom_integrations):
    """Let Home Assistant load custom_components/buienwatch."""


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
    assert len(entries) == 8
    assert all(e.unique_id.startswith(entry.entry_id) for e in entries)

    # Setting up again is a no-op.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert len(er.async_entries_for_config_entry(registry, entry.entry_id)) == 8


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
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, entry.entry_id)})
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
    assert "samples" in entity._unrecorded_attributes
