"""DataUpdateCoordinator for Buienwatch."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    ATTR_LATITUDE,
    ATTR_LONGITUDE,
    STATE_HOME,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import BuienwatchApiError, RainSample, async_fetch_buienalarm, async_fetch_buienradar
from .const import (
    CONF_DATA_SOURCE,
    CONF_POLL_INTERVAL,
    CONF_TRACKED_ENTITY_ID,
    DEFAULT_DATA_SOURCE,
    DEFAULT_POLL_INTERVAL_MINUTES,
    DOMAIN,
    DataSourceMode,
)
from .helpers import combine_samples, build_bar_graph, compute_gauges

_LOGGER = logging.getLogger(__name__)

# Spelled out rather than imported from the zone integration, which would
# make it a manifest dependency for the sake of one constant.
ENTITY_ID_HOME = "zone.home"

BUIENRADAR = "Buienradar"
BUIENALARM = "Buienalarm"

# A fetch function's signature is async_fetch_buienradar/async_fetch_buienalarm's:
# (session, lat, lon) -> list[RainSample].
_FetchFn = Callable[..., Awaitable[list[RainSample]]]


def resolve_location(hass: HomeAssistant, state: State) -> tuple[float, float] | None:
    """Return the tracked entity's coordinates, falling back to its zone.

    Router/Bluetooth-style device trackers report which zone they're in
    but carry no coordinates of their own; use that zone's centre.
    """
    candidates = [state]
    # in_zones: zone entity IDs, smallest first (Home Assistant 2026.6+).
    zone_ids = list(state.attributes.get("in_zones") or [])
    if state.state == STATE_HOME:
        zone_ids.append(ENTITY_ID_HOME)
    candidates.extend(
        zone for zone_id in zone_ids if (zone := hass.states.get(zone_id))
    )
    for candidate in candidates:
        try:
            return (
                float(candidate.attributes[ATTR_LATITUDE]),
                float(candidate.attributes[ATTR_LONGITUDE]),
            )
        except (KeyError, TypeError, ValueError):
            continue
    return None


@dataclass
class BuienwatchData:
    """A fully-resolved forecast for one tracked entity."""

    bar_graph: str
    current_intensity: float | None
    peak_intensity: float | None
    minimum_intensity: float | None
    minutes_until_start: int | None
    minutes_until_stop: int | None
    buienradar_samples: list[RainSample] | None
    buienalarm_samples: list[RainSample] | None
    buienradar_available: bool
    buienalarm_available: bool
    # Which sources this update actually asked — in single-source and
    # fallback modes "has no samples" doesn't have to mean "failed".
    buienradar_queried: bool
    buienalarm_queried: bool
    data_source_mode: DataSourceMode
    latitude: float
    longitude: float


class BuienwatchDataUpdateCoordinator(DataUpdateCoordinator[BuienwatchData]):
    """Coordinator that polls Buienradar and Buienalarm for one tracked entity."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialise the coordinator."""
        self._entry = entry
        # Sources whose last fetch failed, so an outage (or a trip outside
        # Buienradar's coverage) is logged once rather than on every poll.
        self._failing_sources: set[str] = set()
        self._queried_sources: set[str] = set()
        self._session = async_get_clientsession(hass)
        interval_minutes = entry.options.get(
            CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL_MINUTES
        )
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(minutes=interval_minutes),
        )

    @property
    def tracked_entity_id(self) -> str:
        """Return the entity being followed.

        Read live from entry data so the reconfigure flow can repoint this
        entry at another person/tracker without a reload.
        """
        return self._entry.data[CONF_TRACKED_ENTITY_ID]

    @property
    def data_source_mode(self) -> DataSourceMode:
        """Return the currently-selected data source mode.

        Read live from entry options (rather than cached at init) so the
        device-page select entity can change this without a coordinator
        reload — it takes effect on the next poll.
        """
        try:
            return DataSourceMode(
                self._entry.options.get(CONF_DATA_SOURCE, DEFAULT_DATA_SOURCE)
            )
        except ValueError:
            return DEFAULT_DATA_SOURCE

    async def _async_update_data(self) -> BuienwatchData:
        """Fetch the current location, poll the selected source(s), and combine them."""
        state = self.hass.states.get(self.tracked_entity_id)
        if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            raise UpdateFailed(f"{self.tracked_entity_id} is unavailable")

        location = resolve_location(self.hass, state)
        if location is None:
            raise UpdateFailed(f"{self.tracked_entity_id} has no known location")
        lat, lon = location

        mode = self.data_source_mode
        self._queried_sources = set()
        buienradar_samples, buienalarm_samples = await self._fetch_for_mode(mode, lat, lon)

        if buienradar_samples is None and buienalarm_samples is None:
            raise UpdateFailed(
                f"No rain data available for {self.tracked_entity_id} (mode: {mode.value})"
            )

        combined = combine_samples(
            buienradar_samples, buienalarm_samples, now=dt_util.utcnow()
        )
        bar_graph = build_bar_graph(combined)
        gauges = compute_gauges(combined)

        return BuienwatchData(
            bar_graph=bar_graph,
            current_intensity=gauges.current,
            peak_intensity=gauges.peak,
            minimum_intensity=gauges.minimum,
            minutes_until_start=gauges.minutes_until_start,
            minutes_until_stop=gauges.minutes_until_stop,
            buienradar_samples=buienradar_samples,
            buienalarm_samples=buienalarm_samples,
            buienradar_available=buienradar_samples is not None,
            buienalarm_available=buienalarm_samples is not None,
            buienradar_queried=BUIENRADAR in self._queried_sources,
            buienalarm_queried=BUIENALARM in self._queried_sources,
            data_source_mode=mode,
            latitude=lat,
            longitude=lon,
        )

    async def _fetch_for_mode(
        self, mode: DataSourceMode, lat: float, lon: float
    ) -> tuple[list[RainSample] | None, list[RainSample] | None]:
        """Fetch whichever source(s) ``mode`` calls for, applying fallback where relevant.

        Always returns (buienradar_samples, buienalarm_samples), regardless of mode.
        """
        buienradar = (async_fetch_buienradar, BUIENRADAR)
        buienalarm = (async_fetch_buienalarm, BUIENALARM)

        if mode is DataSourceMode.BUIENRADAR:
            return await self._safe_fetch(*buienradar, lat, lon), None
        if mode is DataSourceMode.BUIENALARM:
            return None, await self._safe_fetch(*buienalarm, lat, lon)
        if mode is DataSourceMode.COMBINED:
            # Both are wanted regardless of the other's outcome — fetch concurrently.
            buienradar_samples, buienalarm_samples = await asyncio.gather(
                self._safe_fetch(*buienradar, lat, lon),
                self._safe_fetch(*buienalarm, lat, lon),
            )
            return buienradar_samples, buienalarm_samples
        if mode is DataSourceMode.BUIENRADAR_PRIMARY:
            return await self._fetch_with_fallback(buienradar, buienalarm, lat, lon)
        if mode is DataSourceMode.BUIENALARM_PRIMARY:
            # The fallback only fires when the primary failed, so the two results
            # are never both populated — swap back into (buienradar, buienalarm) order.
            buienalarm_samples, buienradar_samples = await self._fetch_with_fallback(
                buienalarm, buienradar, lat, lon
            )
            return buienradar_samples, buienalarm_samples
        raise AssertionError(f"Unhandled data source mode: {mode}")  # pragma: no cover

    async def _fetch_with_fallback(
        self,
        primary: tuple[_FetchFn, str],
        fallback: tuple[_FetchFn, str],
        lat: float,
        lon: float,
    ) -> tuple[list[RainSample] | None, list[RainSample] | None]:
        """Try the primary source; only fetch the fallback if the primary failed.

        Sequential, not concurrent — the fallback source is only queried when
        actually needed, to avoid hitting it on every poll.
        """
        primary_fetch, primary_name = primary
        fallback_fetch, fallback_name = fallback

        primary_samples = await self._safe_fetch(primary_fetch, primary_name, lat, lon)
        if primary_samples is not None:
            return primary_samples, None

        _LOGGER.debug(
            "%s unavailable for %s, falling back to %s",
            primary_name, self.tracked_entity_id, fallback_name,
        )
        fallback_samples = await self._safe_fetch(fallback_fetch, fallback_name, lat, lon)
        return None, fallback_samples

    async def _safe_fetch(
        self, fetch: _FetchFn, source_name: str, lat: float, lon: float
    ) -> list[RainSample] | None:
        """Call an API fetch function, returning None (and logging) on any failure."""
        self._queried_sources.add(source_name)
        try:
            samples = await fetch(self._session, lat, lon)
        except BuienwatchApiError as err:
            _LOGGER.log(
                logging.DEBUG if source_name in self._failing_sources else logging.WARNING,
                "%s unavailable for %s: %s",
                source_name, self.tracked_entity_id, err,
            )
            self._failing_sources.add(source_name)
            return None
        except Exception:
            if source_name not in self._failing_sources:
                _LOGGER.exception(
                    "Unexpected error fetching %s for %s", source_name, self.tracked_entity_id
                )
            self._failing_sources.add(source_name)
            return None

        if source_name in self._failing_sources:
            self._failing_sources.discard(source_name)
            _LOGGER.info("%s is available again for %s", source_name, self.tracked_entity_id)
        return samples
