"""One 'live' switch per room. Off = shadow mode: decisions are shown but nothing is switched."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import LightControllerConfigEntry
from .const import device_info
from .controller import Controller


async def async_setup_entry(hass: HomeAssistant, entry: LightControllerConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    c = entry.runtime_data
    async_add_entities([*(LiveSwitch(c, entry.entry_id, r.room_id, r.name) for r in c.rooms),
                        RoutineSwitch(c, entry.entry_id)])


class LiveSwitch(SwitchEntity, RestoreEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_icon = "mdi:lightbulb-auto-outline"

    def __init__(self, c: Controller, entry_id: str, room_id: str, name: str) -> None:
        self.c = c
        self.room_id = room_id
        self._attr_unique_id = f"{entry_id}_live_{room_id}"
        self._attr_name = f"{name} live"
        self._attr_is_on = False
        self._attr_device_info = device_info(entry_id)

    async def async_added_to_hass(self) -> None:
        last = await self.async_get_last_state()
        self._attr_is_on = last is not None and last.state == "on"
        self.c.set_live(self.room_id, self._attr_is_on)

    async def async_turn_on(self, **kwargs: Any) -> None:
        self._attr_is_on = True
        self.c.set_live(self.room_id, True)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        self._attr_is_on = False
        self.c.set_live(self.room_id, False)
        self.async_write_ha_state()


class RoutineSwitch(SwitchEntity, RestoreEntity):
    """The sleep routine: wake-up fade to a fixed time, all lights on, bedtime fade (settings routine_*)."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_icon = "mdi:sleep"
    _attr_name = "Sleep routine"

    def __init__(self, c: Controller, entry_id: str) -> None:
        self.c = c
        self._attr_unique_id = f"{entry_id}_sleep_routine"
        self._attr_is_on = False
        self._attr_device_info = device_info(entry_id)

    async def async_added_to_hass(self) -> None:
        last = await self.async_get_last_state()
        self._attr_is_on = last is not None and last.state == "on"
        self.c.set_routine(self._attr_is_on)

    async def async_turn_on(self, **kwargs: Any) -> None:
        self._attr_is_on = True
        self.c.set_routine(True)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        self._attr_is_on = False
        self.c.set_routine(False)
        self.async_write_ha_state()
