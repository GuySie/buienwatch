"""The Buienwatch integration."""
from __future__ import annotations

from datetime import timedelta

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .const import (
    CONF_POLL_INTERVAL,
    CONF_TRACKED_ENTITY_ID,
    DEFAULT_POLL_INTERVAL_MINUTES,
    DOMAIN,
)
from .coordinator import BuienwatchDataUpdateCoordinator
from .entity import BuienwatchConfigEntry

PLATFORMS: list[Platform] = [Platform.SELECT, Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: BuienwatchConfigEntry) -> bool:
    """Set up Buienwatch from a config entry."""
    await _async_migrate_unique_ids(hass, entry)

    coordinator = BuienwatchDataUpdateCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Options (data source mode, poll interval) and the tracked entity (via
    # the reconfigure flow) are all applied to the running coordinator
    # in-place here — no reload needed, so nothing flickers unavailable.
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    return True


async def _async_migrate_unique_ids(
    hass: HomeAssistant, entry: BuienwatchConfigEntry
) -> None:
    """Re-key entity unique IDs from the tracked entity's ID to the entry's ID.

    Up to v1.0.1 unique IDs were "<tracked entity id>_<suffix>", which tied
    them to whichever entity was picked at setup. Keying them by config entry
    ID instead lets the reconfigure flow swap the tracked entity while the
    sensors keep their entity IDs and history.
    """
    old_prefix = f"{entry.data[CONF_TRACKED_ENTITY_ID]}_"
    new_prefix = f"{entry.entry_id}_"
    registry = er.async_get(hass)

    # After a downgrade to <=1.0.1 and back, old- and new-style entries exist
    # side by side. Renaming onto a taken unique ID raises and would fail
    # setup for good, so drop the old-style duplicate first; the new-style
    # entry is the one carrying the entity ID and history from before.
    for entity_entry in er.async_entries_for_config_entry(registry, entry.entry_id):
        unique_id = entity_entry.unique_id
        if unique_id.startswith(new_prefix) or not unique_id.startswith(old_prefix):
            continue
        target = new_prefix + unique_id[len(old_prefix) :]
        if registry.async_get_entity_id(entity_entry.domain, DOMAIN, target):
            registry.async_remove(entity_entry.entity_id)

    @callback
    def _migrate(entity_entry: er.RegistryEntry) -> dict[str, str] | None:
        unique_id = entity_entry.unique_id
        if unique_id.startswith(new_prefix) or not unique_id.startswith(old_prefix):
            return None
        return {"new_unique_id": new_prefix + unique_id[len(old_prefix) :]}

    await er.async_migrate_entries(hass, entry.entry_id, _migrate)


async def _async_update_listener(hass: HomeAssistant, entry: BuienwatchConfigEntry) -> None:
    """Apply changed options/data to the running coordinator in-place."""
    coordinator = entry.runtime_data
    coordinator.update_interval = timedelta(
        minutes=entry.options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL_MINUTES)
    )

    # A reconfigure can retitle the entry; the device is named after it.
    # (Looked up per config entry: async_get_device() is deprecated in newer
    # cores and its replacements don't exist in older ones.)
    device_registry = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(device_registry, entry.entry_id):
        if device.name != entry.title:
            device_registry.async_update_device(device.id, name=entry.title)

    await coordinator.async_request_refresh()


async def async_unload_entry(hass: HomeAssistant, entry: BuienwatchConfigEntry) -> bool:
    """Unload a Buienwatch config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
