"""Select entity for the Buienwatch data source mode."""
from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_DATA_SOURCE, DataSourceMode
from .coordinator import BuienwatchDataUpdateCoordinator
from .entity import BuienwatchConfigEntry, BuienwatchEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BuienwatchConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the data source select entity."""
    async_add_entities([BuienwatchDataSourceSelect(entry.runtime_data, entry)])


class BuienwatchDataSourceSelect(BuienwatchEntity, SelectEntity):
    """Select entity to choose Buienradar, Buienalarm, or both, combined."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "data_source"
    _attr_options = [mode.value for mode in DataSourceMode]

    def __init__(
        self,
        coordinator: BuienwatchDataUpdateCoordinator,
        entry: BuienwatchConfigEntry,
    ) -> None:
        """Initialise the select entity."""
        super().__init__(coordinator)
        self._entry = entry
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_data_source"

    @property
    def available(self) -> bool:
        """Stay usable when a refresh fails.

        A failed refresh is exactly when someone needs this — e.g. to switch
        away from Buienradar-only while outside its coverage — and the value
        comes from the entry's options, not from fetched data.
        """
        return True

    @property
    def current_option(self) -> str:
        """Return the mode straight from the entry's options, the one source of truth."""
        return self.coordinator.data_source_mode.value

    async def async_select_option(self, option: str) -> None:
        """Persist the new data source mode and refresh immediately."""
        new_options = {**self._entry.options, CONF_DATA_SOURCE: DataSourceMode(option)}
        self.hass.config_entries.async_update_entry(self._entry, options=new_options)
        self.async_write_ha_state()
        # The entry's update listener requests the refresh that makes the
        # new mode take effect right away; asking again here would queue a
        # second upstream fetch.
