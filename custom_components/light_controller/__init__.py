"""Light Controller: one engine for all lights (flat mode + per-room targets)."""

from __future__ import annotations

import json
from pathlib import Path

from homeassistant.components import frontend, panel_custom
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration

from .const import CONF_CONFIG, DOMAIN, PLATFORMS
from .controller import Controller
from .http import JournalView
from .ws import async_register as async_register_ws

PANEL_URL = "light-controller"
STATIC_URL = f"/{DOMAIN}_static"

type LightControllerConfigEntry = ConfigEntry[Controller]


def entry_config(entry: ConfigEntry) -> dict:
    return json.loads(entry.options.get(CONF_CONFIG) or entry.data[CONF_CONFIG])


async def async_setup_entry(hass: HomeAssistant, entry: LightControllerConfigEntry) -> bool:
    controller = Controller(hass, entry_config(entry))
    if not hass.data.get(f"{DOMAIN}_http"):
        hass.http.register_view(JournalView(hass))
        async_register_ws(hass)
        await hass.http.async_register_static_paths(
            [StaticPathConfig(STATIC_URL, str(Path(__file__).parent / "frontend"), False)])
        hass.data[f"{DOMAIN}_http"] = True
    if PANEL_URL not in hass.data.get("frontend_panels", {}):
        version = (await async_get_integration(hass, DOMAIN)).version
        await panel_custom.async_register_panel(
            hass, frontend_url_path=PANEL_URL, webcomponent_name="light-controller-panel", sidebar_title="Lights",
            sidebar_icon="mdi:lightbulb-auto", module_url=f"{STATIC_URL}/panel.js?v={version}", require_admin=False)
    entry.runtime_data = controller
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await controller.async_start()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: LightControllerConfigEntry) -> bool:
    await entry.runtime_data.async_stop()
    frontend.async_remove_panel(hass, PANEL_URL, warn_if_unknown=False)
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
