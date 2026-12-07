"""Look ahead from now: what the controller will do next if nothing else changes.

Pure Python. Starts from a copy of the live engine state and the current inputs, then steps minute by minute with only
the clock and the sun moving: presence, Focus, projector and the other people stay as they are now, nobody walks
through the hall and nobody touches a switch. The first minute in which the mode changes or a light is switched on or
off (or clearly dimmed or brightened) is the next change.
"""

from __future__ import annotations

import copy
from dataclasses import replace
from datetime import datetime, timedelta

from .curve import CurveSettings
from .engine import step
from .model import EngineState, Inputs, RoomConfig, RoomKind, Settings
from .sun import daylight_hours, elevation

BIG_STEP = 15  # brightness points that count as a visible dim/brighten


def project(rooms: tuple[RoomConfig, ...], s: Settings, cs: CurveSettings, inp: Inputs, st: EngineState,
            latitude: float | None, longitude: float | None, hours: float = 12) -> dict:
    """Return {"events": [...], "modes": [[iso, mode], ...], "start": iso, "levels": {...}} for the next `hours`.

    `levels` is each light's planned level where it changes, as [minutes after `start`, level]: -1 unavailable,
    0 off, else brightness in % (a fade shows as the steps it is made of)."""
    st = copy.deepcopy(st)
    lights = dict(inp.lights)
    motion = {r.motion_sensor for r in rooms if r.kind is RoomKind.PASSAGE and r.motion_sensor}
    sensors = {k: (False if k in motion else v) for k, v in inp.sensors.items()}
    t = inp.now.replace(second=0, microsecond=0) + timedelta(minutes=1)
    end = inp.now + timedelta(hours=hours)
    daylight: dict = {}
    events: list[dict] = []
    modes: list[list] = []
    last_mode = st.mode
    start = t
    levels = {e: [[0, _level(ls)]] for e, ls in lights.items()}
    while t <= end:
        if latitude is not None and longitude is not None:
            el, rising = elevation(t, latitude, longitude)
            if t.date() not in daylight:
                daylight[t.date()] = daylight_hours(datetime(t.year, t.month, t.day, tzinfo=t.tzinfo), latitude, longitude)
            dl = daylight[t.date()]
        else:
            el, rising, dl = inp.sun_elevation, inp.sun_rising, inp.daylight_h
        step_inp = replace(inp, now=t, sun_elevation=el, sun_rising=rising, lights=dict(lights), sensors=sensors,
                           foreign_changes=frozenset(), scene_changes={}, coffee=False, daylight_h=dl)
        res = step(rooms, s, cs, step_inp, st)
        ev: dict = {"time": t.isoformat(), "mode": None, "on": [], "off": [], "dim": [], "bright": []}
        if res.mode is not last_mode:
            ev["mode"] = res.mode.value
            modes.append([t.isoformat(), res.mode.value])
            last_mode = res.mode
        for c in res.commands:
            old = lights.get(c.entity_id)
            if old is None or not old.available:
                continue
            if c.look.on != old.on:
                ev["on" if c.look.on else "off"].append(c.entity_id)
            elif c.look.on and c.look.brightness is not None and old.brightness is not None:
                d = c.look.brightness - old.brightness
                if abs(d) >= BIG_STEP:
                    ev["bright" if d > 0 else "dim"].append(c.entity_id)
            lights[c.entity_id] = replace(
                old, on=c.look.on,
                brightness=(c.look.brightness if c.look.brightness is not None else (old.brightness or 100)) if c.look.on else None,
                kelvin=(c.look.kelvin if c.look.kelvin is not None else old.kelvin) if c.look.on else old.kelvin)
        if ev["mode"] or ev["on"] or ev["off"] or ev["dim"] or ev["bright"]:
            events.append(ev)
        minute = int((t - start).total_seconds() // 60)
        for c in res.commands:
            if c.entity_id in levels and levels[c.entity_id][-1][1] != (lv := _level(lights[c.entity_id])):
                levels[c.entity_id].append([minute, lv])
        t += timedelta(minutes=1)
    return {"events": _merge(events), "modes": modes, "start": start.isoformat(), "levels": levels}


def _level(ls) -> int:
    if ls is None or not ls.available:
        return -1
    return (ls.brightness if ls.brightness is not None else 100) if ls.on else 0


def _merge(events: list[dict]) -> list[dict]:
    """Fades take several minutes: fold events of the same lights within 5 minutes into the first one."""
    out: list[dict] = []
    for ev in events:
        prev = out[-1] if out else None
        if prev and not ev["mode"] and not (ev["on"] or ev["off"]):
            close = datetime.fromisoformat(ev["time"]) - datetime.fromisoformat(prev["time"]) <= timedelta(minutes=5)
            if close and set(ev["dim"] + ev["bright"]) <= set(prev["dim"] + prev["bright"] + prev["off"]):
                continue
        out.append(ev)
    return out
