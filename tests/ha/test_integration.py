"""Load the integration into a test Home Assistant: shadow mode switches nothing, live mode does."""

import json

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed, async_mock_service

DOMAIN = "light_controller"
CONFIG = {
    "rooms": [
        {"room_id": "hall", "name": "Hall", "kind": "passage", "motion_sensor": "binary_sensor.hall_motion",
         "lux_sensor": "sensor.hall_lux", "lights": [{"entity_id": "light.hall"}]},
        {"room_id": "living", "name": "Living room", "kind": "ambient",
         "lights": [{"entity_id": "light.lamp", "on_in": ["evening"]}]},
    ],
    "inputs": {"person": "person.me", "focus": "binary_sensor.focus", "beamer": "media_player.beamer", "sun": "sun.sun",
               "sunrise_helpers": {}},
}
LIGHT = {"supported_color_modes": ["color_temp"], "min_color_temp_kelvin": 2000, "max_color_temp_kelvin": 6500}


async def _setup(hass: HomeAssistant) -> MockConfigEntry:
    hass.states.async_set("light.hall", "off", LIGHT)
    hass.states.async_set("light.lamp", "off", LIGHT)
    hass.states.async_set("binary_sensor.hall_motion", "off")
    hass.states.async_set("sensor.hall_lux", "3")
    hass.states.async_set("person.me", "home")
    hass.states.async_set("binary_sensor.focus", "off")
    hass.states.async_set("media_player.beamer", "off")
    hass.states.async_set("sun.sun", "below_horizon", {"elevation": -20, "rising": False})
    entry = MockConfigEntry(domain=DOMAIN, data={"config": json.dumps(CONFIG)}, unique_id=DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_shadow_then_live(hass: HomeAssistant, freezer) -> None:
    freezer.move_to("2026-12-02 19:00:00+01:00")
    await hass.config.async_set_time_zone("Europe/Berlin")
    on = async_mock_service(hass, "light", "turn_on")
    await _setup(hass)

    mode = hass.states.get("sensor.light_controller_mode")
    assert mode is not None and mode.state == "evening"
    status = hass.states.get("sensor.light_controller_living_room_status")
    assert status.attributes["live"] is False
    assert any("(shadow)" in d and "light.lamp on" in d for d in status.attributes["decisions"])
    assert on == []  # shadow: nothing switched

    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.light_controller_living_room_live"}, blocking=True)
    hass.states.async_set("sensor.hall_lux", "4")  # any watched change triggers a tick
    await hass.async_block_till_done()
    freezer.tick(2)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert any(c.data["entity_id"] == "light.lamp" for c in on)
    assert not any(c.data["entity_id"] == "light.hall" for c in on)  # hall is still in shadow mode


async def test_unload(hass: HomeAssistant) -> None:
    entry = await _setup(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)
