"""Sensors: flat mode with curve values, and one status sensor per room."""

from __future__ import annotations

from homeassistant.components.sensor import SensorEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import LightControllerConfigEntry
from .const import SIGNAL_UPDATE, device_info
from .controller import Controller
from .engine.model import Mode


async def async_setup_entry(hass: HomeAssistant, entry: LightControllerConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    c = entry.runtime_data
    async_add_entities([ModeSensor(c, entry.entry_id), CurveSensor(c, entry.entry_id, "kelvin"),
                        CurveSensor(c, entry.entry_id, "brightness"), SuggestionsSensor(c, entry.entry_id)]
                       + [RoomSensor(c, entry.entry_id, r.room_id, r.name) for r in c.rooms])


class _Base(SensorEntity):
    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(self, c: Controller, entry_id: str) -> None:
        self.c = c
        self._attr_device_info = device_info(entry_id)

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_UPDATE, self._update))
        self._update()

    @callback
    def _update(self) -> None:
        self.async_write_ha_state()


class ModeSensor(_Base):
    _attr_device_class = "enum"
    _attr_options = [m.value for m in Mode]
    _attr_icon = "mdi:home-lightbulb-outline"

    def __init__(self, c: Controller, entry_id: str) -> None:
        super().__init__(c, entry_id)
        self._attr_unique_id = f"{entry_id}_mode"
        self._attr_name = "Mode"

    @property
    def native_value(self) -> str | None:
        return self.c.last.mode.value if self.c.last else None

    @property
    def extra_state_attributes(self) -> dict:
        st = self.c.state
        return {
            "since": st.mode_since.isoformat() if st.mode_since else None,
            "daylight_h": round(self.c.daylight_h, 2) if self.c.daylight_h is not None else None,
            "fell_asleep": self.c.state.sleep_start.isoformat() if self.c.state.sleep_start else None,
            "morning_start": st.morning_start.isoformat() if st.morning_start else None,
            "coffee_at": st.coffee_at.isoformat() if st.coffee_at else None,
            "someone_home_until": st.someone_home_until.isoformat() if st.someone_home_until else None,
            "live_rooms": [r for r, v in self.c.live.items() if v],
        }


class CurveSensor(_Base):
    def __init__(self, c: Controller, entry_id: str, what: str) -> None:
        super().__init__(c, entry_id)
        self.what = what
        self._attr_unique_id = f"{entry_id}_curve_{what}"
        self._attr_name = "Curve colour temperature" if what == "kelvin" else "Curve brightness cap"
        self._attr_native_unit_of_measurement = "K" if what == "kelvin" else "%"
        self._attr_icon = "mdi:thermometer-lines" if what == "kelvin" else "mdi:brightness-6"
        self._attr_state_class = "measurement"

    @property
    def native_value(self) -> int | None:
        if not self.c.last:
            return None
        return self.c.last.kelvin if self.what == "kelvin" else self.c.last.brightness_cap


class RoomSensor(_Base):
    _attr_icon = "mdi:floor-plan"

    def __init__(self, c: Controller, entry_id: str, room_id: str, name: str) -> None:
        super().__init__(c, entry_id)
        self.room_id = room_id
        self._attr_unique_id = f"{entry_id}_room_{room_id}"
        self._attr_name = f"{name} status"

    @property
    def native_value(self) -> str:
        rs = self.c.state.rooms.get(self.room_id)
        if rs is None:
            return "starting"
        if rs.manual_since is not None:
            return "manual"
        if rs.scene_since is not None:
            return "scene"
        return "auto"

    @property
    def extra_state_attributes(self) -> dict:
        rs = self.c.state.rooms.get(self.room_id)
        targets = {}
        if self.c.last:
            room = next(r for r in self.c.rooms if r.room_id == self.room_id)
            for lc in room.lights:
                look, why = self.c.last.targets.get(lc.entity_id, (None, "-"))
                desc = why
                if look is not None:
                    desc += f" → {'on' if look.on else 'off'}" + (f" {look.brightness}%" if look.brightness is not None else "") \
                        + (f" {look.kelvin}K" if look.kelvin is not None else "")
                targets[lc.entity_id] = desc
        return {
            "live": self.c.live.get(self.room_id, False),
            "manual_since": rs.manual_since.isoformat() if rs and rs.manual_since else None,
            "auto_on": sorted(rs.auto_on) if rs else [],
            "targets": targets,
            "decisions": list(self.c.decisions[self.room_id]),
        }


class SuggestionsSensor(_Base):
    """What the overrides of the last 30 days suggest changing. Recomputed nightly."""

    _attr_icon = "mdi:school-outline"

    def __init__(self, c: Controller, entry_id: str) -> None:
        super().__init__(c, entry_id)
        self._attr_unique_id = f"{entry_id}_suggestions"
        self._attr_name = "Suggestions"

    @property
    def native_value(self) -> int:
        return len(self.c.journal.suggestions)

    @property
    def extra_state_attributes(self) -> dict:
        return {
            "suggestions": [{"key": s.key, "text": s.text, "confidence": round(s.confidence, 2), "votes": s.votes,
                             "against": s.against, "days": s.days} for s in self.c.journal.suggestions],
            "overrides_since_start": self.c.journal.override_count,
        }
