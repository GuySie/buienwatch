"""Config flow for Buienwatch."""
from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import (
    CONF_POLL_INTERVAL,
    CONF_TRACKED_ENTITY_ID,
    DEFAULT_POLL_INTERVAL_MINUTES,
    DOMAIN,
    MAX_POLL_INTERVAL_MINUTES,
    MIN_POLL_INTERVAL_MINUTES,
)


def _tracked_entity_schema(default: str | None = None) -> vol.Schema:
    """Build the form asking which person/device_tracker to follow."""
    key = (
        vol.Required(CONF_TRACKED_ENTITY_ID)
        if default is None
        else vol.Required(CONF_TRACKED_ENTITY_ID, default=default)
    )
    return vol.Schema(
        {
            key: selector.EntitySelector(
                selector.EntitySelectorConfig(domain=["person", "device_tracker"])
            )
        }
    )


class BuienwatchConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Buienwatch."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick the person/device_tracker entity to follow."""
        errors: dict[str, str] = {}

        if user_input is not None:
            entity_id = user_input[CONF_TRACKED_ENTITY_ID]

            await self.async_set_unique_id(entity_id)
            # Nothing to update on a duplicate, and this integration applies
            # option changes through an update listener rather than reloads.
            self._abort_if_unique_id_configured(reload_on_update=False)

            return self.async_create_entry(
                title=self._title_for(entity_id),
                data={CONF_TRACKED_ENTITY_ID: entity_id},
            )

        return self.async_show_form(
            step_id="user",
            data_schema=_tracked_entity_schema(),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Point an existing entry at a different person/device_tracker."""
        entry = self._get_reconfigure_entry()

        if user_input is not None:
            entity_id = user_input[CONF_TRACKED_ENTITY_ID]
            if any(
                other.unique_id == entity_id and other.entry_id != entry.entry_id
                for other in self._async_current_entries()
            ):
                return self.async_abort(reason="already_configured")

            # Only retitle entries still carrying an auto-generated title.
            old_title = self._title_for(entry.data[CONF_TRACKED_ENTITY_ID])
            title = self._title_for(entity_id) if entry.title == old_title else entry.title

            # Deliberately no reload: the update listener applies this live
            # (and listener + reloading flow helpers is an error in core).
            self.hass.config_entries.async_update_entry(
                entry,
                title=title,
                unique_id=entity_id,
                data={**entry.data, CONF_TRACKED_ENTITY_ID: entity_id},
            )
            return self.async_abort(reason="reconfigure_successful")

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=_tracked_entity_schema(entry.data[CONF_TRACKED_ENTITY_ID]),
        )

    def _title_for(self, entity_id: str) -> str:
        """Return the default entry title for a tracked entity."""
        state = self.hass.states.get(entity_id)
        return f"Rain – {state.name if state else entity_id}"

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> BuienwatchOptionsFlow:
        """Create the options flow."""
        return BuienwatchOptionsFlow()


class BuienwatchOptionsFlow(OptionsFlow):
    """Handle Buienwatch options."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the poll interval option."""
        if user_input is not None:
            # Merge rather than replace: entry.options also holds the data
            # source mode (set via the device-page select entity), which this
            # form doesn't show and must not wipe.
            return self.async_create_entry(
                data={
                    **self.config_entry.options,
                    CONF_POLL_INTERVAL: int(user_input[CONF_POLL_INTERVAL]),
                }
            )

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_POLL_INTERVAL,
                        default=self.config_entry.options.get(
                            CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL_MINUTES
                        ),
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=MIN_POLL_INTERVAL_MINUTES,
                            max=MAX_POLL_INTERVAL_MINUTES,
                            step=1,
                            mode=selector.NumberSelectorMode.BOX,
                            unit_of_measurement="min",
                        )
                    ),
                }
            ),
        )
