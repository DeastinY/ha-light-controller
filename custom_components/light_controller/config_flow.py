"""Config and options flow.

v0.1 takes the whole configuration (rooms, inputs, settings overrides) as one JSON document;
see README.md for the format. A room-by-room UI comes later.
"""

from __future__ import annotations

import json
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlowWithReload
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig

from .const import CONF_CONFIG, DOMAIN
from .engine.config import rooms_from_list

SCHEMA = vol.Schema({vol.Required(CONF_CONFIG): TextSelector(TextSelectorConfig(multiline=True))})


def _validate(hass: HomeAssistant, text: str) -> tuple[dict[str, str], str]:
    try:
        cfg = json.loads(text)
        rooms = rooms_from_list(cfg["rooms"])
        cfg["inputs"]  # noqa: B018
    except (ValueError, KeyError, TypeError) as err:
        return {"base": "invalid_config"}, str(err)
    missing = [lc.entity_id for r in rooms for lc in r.lights if hass.states.get(lc.entity_id) is None]
    if missing:
        return {"base": "unknown_entities"}, ", ".join(missing[:5])
    return {}, ""


class LightControllerConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        errors: dict[str, str] = {}
        detail = ""
        if user_input is not None:
            errors, detail = _validate(self.hass, user_input[CONF_CONFIG])
            if not errors:
                return self.async_create_entry(title="Light Controller", data={CONF_CONFIG: user_input[CONF_CONFIG]})
        return self.async_show_form(step_id="user", data_schema=SCHEMA, errors=errors,
                                    description_placeholders={"detail": detail})

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return OptionsFlow()


class OptionsFlow(OptionsFlowWithReload):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        detail = ""
        if user_input is not None:
            errors, detail = _validate(self.hass, user_input[CONF_CONFIG])
            if not errors:
                return self.async_create_entry(data={CONF_CONFIG: user_input[CONF_CONFIG]})
        current = self.config_entry.options.get(CONF_CONFIG) or self.config_entry.data[CONF_CONFIG]
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(SCHEMA, {CONF_CONFIG: current}),
            errors=errors, description_placeholders={"detail": detail})
