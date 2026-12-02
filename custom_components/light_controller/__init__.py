"""Light Controller: one engine for all lights (flat mode + per-room targets)."""

from __future__ import annotations

import json

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_CONFIG, DOMAIN, PLATFORMS
from .controller import Controller
from .http import JournalView

type LightControllerConfigEntry = ConfigEntry[Controller]


def entry_config(entry: ConfigEntry) -> dict:
    return json.loads(entry.options.get(CONF_CONFIG) or entry.data[CONF_CONFIG])


async def async_setup_entry(hass: HomeAssistant, entry: LightControllerConfigEntry) -> bool:
    controller = Controller(hass, entry_config(entry))
    if not hass.data.get(f"{DOMAIN}_http"):
        hass.http.register_view(JournalView(hass))
        hass.data[f"{DOMAIN}_http"] = True
    entry.runtime_data = controller
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await controller.async_start()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: LightControllerConfigEntry) -> bool:
    await entry.runtime_data.async_stop()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
