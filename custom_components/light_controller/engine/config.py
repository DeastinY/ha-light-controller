"""Room configuration <-> plain dicts (config entry options, replay files)."""

from __future__ import annotations

from datetime import time
from typing import Any

from .model import LightConfig, RoomConfig, RoomKind, Trigger

TRIGGERS = {t.value for t in Trigger}


def _time(v: str | None) -> time | None:
    if not v:
        return None
    h, m, *_ = (int(x) for x in v.split(":"))
    return time(h, m)


def light_from_dict(d: dict[str, Any]) -> LightConfig:
    return LightConfig(
        entity_id=d["entity_id"],
        on_in=frozenset(Trigger(t) for t in d.get("on_in", []) if t in TRIGGERS),  # unknown (old "wake"): ignored
        follow_curve=d.get("follow_curve", True),
        beamer_off=d.get("beamer_off", False),
        off_at=_time(d.get("off_at")),
        on_delay_s=int(d.get("on_delay_s", 0)),
        evening_light=d.get("evening_light", False),
        companions=tuple(d.get("companions", [])),
        colour_companions=d.get("colour_companions", False),
        self_managed=d.get("self_managed", False),
    )


def room_from_dict(d: dict[str, Any]) -> RoomConfig:
    return RoomConfig(
        room_id=d["room_id"],
        name=d.get("name", d["room_id"]),
        kind=RoomKind(d["kind"]),
        lights=tuple(light_from_dict(x) for x in d.get("lights", [])),
        motion_sensor=d.get("motion_sensor"),
        lux_sensor=d.get("lux_sensor"),
        presence_sensor=d.get("presence_sensor"),
        activity_sensor=d.get("activity_sensor"),
    )


def rooms_from_list(items: list[dict[str, Any]]) -> tuple[RoomConfig, ...]:
    return tuple(room_from_dict(x) for x in items)


def sensor_entities(rooms: tuple[RoomConfig, ...]) -> set[str]:
    out: set[str] = set()
    for r in rooms:
        out |= {e for e in (r.motion_sensor, r.lux_sensor, r.presence_sensor, r.activity_sensor) if e}
    return out
