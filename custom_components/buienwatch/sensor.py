"""Buienwatch sensor entities."""
from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfTime, UnitOfVolumetricFlux
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import RainSample
from .coordinator import BuienwatchDataUpdateCoordinator
from .entity import BuienwatchConfigEntry, BuienwatchEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BuienwatchConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Buienwatch sensor entities from a config entry."""
    coordinator = entry.runtime_data
    async_add_entities(
        [
            BuienwatchBarGraphSensor(coordinator),
            BuienwatchCurrentIntensitySensor(coordinator),
            BuienwatchPeakIntensitySensor(coordinator),
            BuienwatchMinimumIntensitySensor(coordinator),
            BuienwatchMinutesUntilStartSensor(coordinator),
            BuienwatchMinutesUntilStopSensor(coordinator),
            BuienwatchRawSensor(
                coordinator,
                slug="buienradar_raw",
                translation_key="buienradar_raw",
                samples_attr="buienradar_samples",
                queried_attr="buienradar_queried",
            ),
            BuienwatchRawSensor(
                coordinator,
                slug="buienalarm_raw",
                translation_key="buienalarm_raw",
                samples_attr="buienalarm_samples",
                queried_attr="buienalarm_queried",
            ),
        ]
    )


def _serialize_samples(samples: list[RainSample] | None) -> list[dict[str, Any]] | None:
    """Convert a sample list into JSON-serializable attribute data."""
    if samples is None:
        return None
    return [
        {"time": sample.time.isoformat(), "mm_per_hour": sample.mm_per_hour}
        for sample in samples
    ]


class BuienwatchBarGraphSensor(BuienwatchEntity, SensorEntity):
    """Text bar graph of the next 2 hours, for a Text Image complication."""

    _attr_translation_key = "bar_graph"

    def __init__(self, coordinator: BuienwatchDataUpdateCoordinator) -> None:
        """Initialise the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_bar_graph"

    @property
    def native_value(self) -> str:
        """Return the bar graph string."""
        return self.coordinator.data.bar_graph

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return source availability so automations can tell what fed this."""
        data = self.coordinator.data
        return {
            "data_source_mode": data.data_source_mode.value,
            "buienradar_available": data.buienradar_available,
            "buienalarm_available": data.buienalarm_available,
        }


class BuienwatchCurrentIntensitySensor(BuienwatchEntity, SensorEntity):
    """Current combined rain intensity."""

    _attr_translation_key = "current_intensity"
    _attr_device_class = SensorDeviceClass.PRECIPITATION_INTENSITY
    _attr_native_unit_of_measurement = UnitOfVolumetricFlux.MILLIMETERS_PER_HOUR
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: BuienwatchDataUpdateCoordinator) -> None:
        """Initialise the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_current_intensity"

    @property
    def native_value(self) -> float | None:
        """Return the current intensity in mm/h."""
        return self.coordinator.data.current_intensity


class BuienwatchPeakIntensitySensor(BuienwatchEntity, SensorEntity):
    """Peak combined rain intensity across the forecast window."""

    _attr_translation_key = "peak_intensity"
    _attr_device_class = SensorDeviceClass.PRECIPITATION_INTENSITY
    _attr_native_unit_of_measurement = UnitOfVolumetricFlux.MILLIMETERS_PER_HOUR
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: BuienwatchDataUpdateCoordinator) -> None:
        """Initialise the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_peak_intensity"

    @property
    def native_value(self) -> float | None:
        """Return the peak intensity in mm/h."""
        return self.coordinator.data.peak_intensity


class BuienwatchMinimumIntensitySensor(BuienwatchEntity, SensorEntity):
    """Lowest combined rain intensity across the forecast window."""

    _attr_translation_key = "minimum_intensity"
    _attr_device_class = SensorDeviceClass.PRECIPITATION_INTENSITY
    _attr_native_unit_of_measurement = UnitOfVolumetricFlux.MILLIMETERS_PER_HOUR
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: BuienwatchDataUpdateCoordinator) -> None:
        """Initialise the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_minimum_intensity"

    @property
    def native_value(self) -> float | None:
        """Return the minimum intensity in mm/h."""
        return self.coordinator.data.minimum_intensity


class BuienwatchMinutesUntilStartSensor(BuienwatchEntity, SensorEntity):
    """Minutes until rain starts (0 if already raining)."""

    _attr_translation_key = "minutes_until_start"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_suggested_display_precision = 0

    def __init__(self, coordinator: BuienwatchDataUpdateCoordinator) -> None:
        """Initialise the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_minutes_until_start"

    @property
    def native_value(self) -> int | None:
        """Return minutes until rain starts, or None if none is forecast."""
        return self.coordinator.data.minutes_until_start


class BuienwatchMinutesUntilStopSensor(BuienwatchEntity, SensorEntity):
    """Minutes until rain stops."""

    _attr_translation_key = "minutes_until_stop"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_suggested_display_precision = 0

    def __init__(self, coordinator: BuienwatchDataUpdateCoordinator) -> None:
        """Initialise the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_minutes_until_stop"

    @property
    def native_value(self) -> int | None:
        """Return minutes until rain stops, or None if not applicable."""
        return self.coordinator.data.minutes_until_stop


class BuienwatchRawSensor(BuienwatchEntity, SensorEntity):
    """Raw per-source sample series, for building custom templates."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["ok", "failed", "not_queried"]
    # Two hours of samples, rewritten on every poll — keep it out of the database.
    _unrecorded_attributes = frozenset({"samples"})

    def __init__(
        self,
        coordinator: BuienwatchDataUpdateCoordinator,
        *,
        slug: str,
        translation_key: str,
        samples_attr: str,
        queried_attr: str,
    ) -> None:
        """Initialise the sensor."""
        super().__init__(coordinator)
        self._samples_attr = samples_attr
        self._queried_attr = queried_attr
        self._attr_translation_key = translation_key
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_{slug}"

    @property
    def native_value(self) -> str:
        """Return how this source's part of the most recent update went.

        "not_queried" covers a source the current mode doesn't use, and a
        fallback source whose primary answered.
        """
        data = self.coordinator.data
        if getattr(data, self._samples_attr) is not None:
            return "ok"
        return "failed" if getattr(data, self._queried_attr) else "not_queried"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the raw sample series and, for Buienalarm, which radar composite served it."""
        samples: list[RainSample] | None = getattr(self.coordinator.data, self._samples_attr)
        return {
            "samples": _serialize_samples(samples),
            "radar_source": samples[0].radar_source if samples else None,
        }
