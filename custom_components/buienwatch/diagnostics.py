"""Diagnostics support for Buienwatch."""
from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_LATITUDE, CONF_LONGITUDE
from homeassistant.core import HomeAssistant

from .api import RainSample
from .entity import BuienwatchConfigEntry

# The tracked person's position is the one sensitive thing this integration
# handles — keep it out of anything meant to be attached to a bug report.
TO_REDACT = {CONF_LATITUDE, CONF_LONGITUDE}


def _samples(samples: list[RainSample] | None) -> list[dict[str, Any]] | None:
    if samples is None:
        return None
    return [
        {"time": sample.time.isoformat(), "mm_per_hour": sample.mm_per_hour}
        for sample in samples
    ]


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: BuienwatchConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = entry.runtime_data
    data = coordinator.data

    forecast: dict[str, Any] | None = None
    if data is not None:
        radar_source = (
            data.buienalarm_samples[0].radar_source if data.buienalarm_samples else None
        )
        forecast = {
            "bar_graph": data.bar_graph,
            "current_intensity": data.current_intensity,
            "peak_intensity": data.peak_intensity,
            "minimum_intensity": data.minimum_intensity,
            "minutes_until_start": data.minutes_until_start,
            "minutes_until_stop": data.minutes_until_stop,
            "data_source_mode": data.data_source_mode.value,
            "buienradar_available": data.buienradar_available,
            "buienalarm_available": data.buienalarm_available,
            "buienalarm_radar_source": radar_source,
            "latitude": data.latitude,
            "longitude": data.longitude,
            "buienradar_samples": _samples(data.buienradar_samples),
            "buienalarm_samples": _samples(data.buienalarm_samples),
        }

    return async_redact_data(
        {
            "entry": {
                "title": entry.title,
                "data": dict(entry.data),
                "options": dict(entry.options),
            },
            "coordinator": {
                "last_update_success": coordinator.last_update_success,
                "update_interval_seconds": (
                    coordinator.update_interval.total_seconds()
                    if coordinator.update_interval
                    else None
                ),
            },
            "forecast": forecast,
        },
        TO_REDACT,
    )
