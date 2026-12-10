"""Glue between Home Assistant and the engine.

Reads the configured entities, runs the engine on every relevant change and at the interval the
engine asks for, publishes what it decided, and sends commands only for rooms that are switched live.
Rooms that are not live run in shadow mode: their decisions are shown, nothing is switched.
"""

from __future__ import annotations

import logging
from collections import deque
from dataclasses import fields
from datetime import datetime, time, timedelta
from typing import Any

from homeassistant.const import ATTR_ENTITY_ID, EVENT_CALL_SERVICE
from homeassistant.core import CALLBACK_TYPE, Context, Event, HomeAssistant, State, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.helpers.storage import Store
from homeassistant.util import color as color_util
from homeassistant.util import dt as dt_util

from .const import ECHO_WINDOW_S, REPEAT_S, SIGNAL_UPDATE
from .engine.config import rooms_from_list, sensor_entities
from .engine.curve import CurveSettings
from .engine.engine import step
from .engine.explain import mode_ladder
from .engine.model import Command, EngineState, Inputs, LightState, Result, RoomConfig, Settings
from .engine.sun import daylight_hours
from .history import History
from .journal import Journal

_LOGGER = logging.getLogger(__name__)
COFFEE_OFF = {"off", "sleep", "standby", "unavailable", "unknown", "false", "none", ""}


def _settings_from(cls, d: dict[str, Any]):
    """Build a frozen settings dataclass from a dict of overrides (times as 'HH:MM')."""
    kw = {}
    for f in fields(cls):
        if f.name not in d:
            continue
        v = d[f.name]
        default = getattr(cls(), f.name)
        if (isinstance(default, time) or "time" in str(f.type)) and isinstance(v, str):
            h, m, *_ = (int(x) for x in v.split(":"))
            v = time(h, m)
        elif isinstance(default, frozenset):
            v = frozenset(v)
        elif isinstance(default, tuple):
            v = tuple(v)
        kw[f.name] = v
    return cls(**kw)


def light_state(st: State | None) -> LightState:
    if st is None or st.state in ("unavailable", "unknown"):
        return LightState(available=False)
    a = st.attributes
    modes = list(a.get("supported_color_modes") or ["onoff"])
    b = a.get("brightness")
    return LightState(
        available=True,
        on=st.state == "on",
        brightness=round(b / 2.55) if b is not None else None,
        kelvin=a.get("color_temp_kelvin"),
        dimmable=modes != ["onoff"],
        color_temp="color_temp" in modes,
        min_kelvin=a.get("min_color_temp_kelvin") or 2000,
        max_kelvin=a.get("max_color_temp_kelvin") or 6500,
    )


_WHITES = [(k, color_util.color_temperature_to_rgb(k)) for k in range(1500, 6551, 50)]


def kelvin_of_rgb(rgb: tuple | list | None) -> int | None:
    """The colour temperature an RGB colour shows, or None if it is not a white (a real colour someone picked)."""
    if not rgb or max(rgb) == 0:
        return None
    m = max(rgb)
    r, g, b = (c * 255 / m for c in rgb[:3])

    def dist(w: tuple) -> float:
        wm = max(w)
        return sum((x - y * 255 / wm) ** 2 for x, y in zip((r, g, b), w, strict=True)) ** 0.5

    k, d = min(((k, dist(w)) for k, w in _WHITES), key=lambda x: x[1])
    return k if d <= 25 else None


def with_companion_colour(ls: LightState, companions: list[State | None]) -> LightState:
    """A light whose colour lives on its companions (WLED main + segments): colour read from the first lit segment."""
    if not ls.available:
        return ls
    rgb = next((c.attributes.get("rgb_color") for c in companions if c is not None and c.state == "on"), None)
    return LightState(available=True, on=ls.on, brightness=ls.brightness, kelvin=kelvin_of_rgb(rgb), dimmable=ls.dimmable,
                      color_temp=True, min_kelvin=2000, max_kelvin=6500)


class Controller:
    def __init__(self, hass: HomeAssistant, options: dict[str, Any]) -> None:
        self.hass = hass
        self.state = EngineState()
        self.live: dict[str, bool] = {}
        self.routine = False  # the sleep routine (switch.light_controller_sleep_routine)
        self._brighter: set[str] = set()  # lights a person switched on or made brighter since the last tick
        self._asked: dict[str, datetime] = {}  # room -> when we last asked about it on the phone
        self.decisions: dict[str, deque[str]] = {}
        self.last: Result | None = None
        self.ladder: list[dict] = []
        self.apply_config(options)
        self._own_contexts: deque[str] = deque(maxlen=500)
        self._own_until: dict[str, datetime] = {}
        self._own_on: dict[str, bool] = {}  # what our last command wanted: on or off
        self._sent: dict[str, tuple[tuple, datetime]] = {}  # last command per light, to drop identical repeats
        self._sleep_store: Store = Store(hass, 1, "light_controller.sleep")  # tonight's sleep onset survives a restart
        self._sleep_saved: dict | None = None
        # which lights we switched on, and rooms a person or scene took over, survive a restart
        self._rooms_store: Store = Store(hass, 1, "light_controller.rooms")
        self._rooms_saved: dict | None = None
        self.projection: dict | None = None  # what happens next if nothing else changes (engine/project.py)
        self._projecting = False
        self._projected_at: datetime | None = None
        self._last_inputs: Inputs | None = None
        self._scene_contexts: dict[str, datetime] = {}
        self._scene_names: dict[str, str] = {}
        self._foreign: set[str] = set()
        self._pending: list[dict] = []  # overrides waiting for the next tick (needs the targets of the last one)
        self.journal = Journal(hass)
        self.history = History(hass, self, int(options.get("settings", {}).get("history_days", 400)))
        self._scenes: dict[str, str] = {}
        self._unsubs: list[CALLBACK_TYPE] = []
        self._timer: CALLBACK_TYPE | None = None
        self._soon: CALLBACK_TYPE | None = None

    def apply_config(self, options: dict[str, Any]) -> None:
        """(Re)read the configuration. Used at start and when a learned suggestion is accepted (no reload, state kept)."""
        self.config = options
        self.rooms: tuple[RoomConfig, ...] = rooms_from_list(options["rooms"])
        self.inputs: dict[str, Any] = options["inputs"]
        self.settings = _settings_from(Settings, options.get("settings", {}))
        self.curve = _settings_from(CurveSettings, options.get("curve", {}))
        self.room_of = {lc.entity_id: r.room_id for r in self.rooms for lc in r.lights}
        self.self_managed = {lc.entity_id for r in self.rooms for lc in r.lights if lc.self_managed}
        self.activity_sensors = {r.activity_sensor for r in self.rooms if r.activity_sensor}
        self.colour_on = {lc.entity_id: lc.companions for r in self.rooms for lc in r.lights
                          if lc.colour_companions and lc.companions}
        for r in self.rooms:
            self.live.setdefault(r.room_id, False)
            self.decisions.setdefault(r.room_id, deque(maxlen=25))

    @property
    def daylight_h(self) -> float | None:
        """Today's day length at the home's location (cached per day)."""
        lat, lon = self.hass.config.latitude, self.hass.config.longitude
        if lat is None or lon is None:
            return None
        today = dt_util.now().replace(hour=0, minute=0, second=0, microsecond=0)
        cached = getattr(self, "_daylight", None)
        if cached is None or cached[0] != today:
            self._daylight = (today, daylight_hours(today, lat, lon))
        return self._daylight[1]

    @property
    def person_name(self) -> str:
        st = self.hass.states.get(self.inputs.get("person") or "")
        return st.name if st is not None else "You"

    # ------------------------------------------------------------------ lifecycle

    @property
    def watched(self) -> list[str]:
        ents = set(self.room_of) | sensor_entities(self.rooms)
        i = self.inputs
        ents |= {e for e in (i.get("person"), i.get("focus"), i.get("beamer"), i.get("sun", "sun.sun")) if e}
        ents |= set(self.coffee)
        ents |= set(self.others)
        return sorted(ents)

    @property
    def coffee(self) -> list[str]:
        """The coffee machine (inputs.coffee: one entity or a list). On = any state but off/sleep/unavailable."""
        c = self.inputs.get("coffee") or []
        return [c] if isinstance(c, str) else list(c)

    @property
    def others(self) -> list[str]:
        """The other people living here (inputs.others: one entity or a list)."""
        o = self.inputs.get("others") or []
        return [o] if isinstance(o, str) else list(o)

    async def async_start(self) -> None:
        self._unsubs.append(async_track_state_change_event(self.hass, self.watched, self._on_state))
        self._unsubs.append(self.hass.bus.async_listen(EVENT_CALL_SERVICE, self._on_call_service))
        self._unsubs.append(self.hass.bus.async_listen("mobile_app_notification_action", self._on_notification_action))
        await self.journal.async_start()
        await self.history.async_start()
        await self._load_sleep()
        await self._load_rooms()
        await self._load_adopt_hint()
        self._seed()
        await self._seed_away_from_history()
        self._tick()

    async def _seed_away_from_history(self) -> None:
        """A restart resets the person's last_changed; the recorder knows when they really left."""
        eid = self.inputs.get("person")
        if not eid or self.state.away_since is None or "recorder" not in self.hass.config.components:
            return
        try:
            from homeassistant.components.recorder import get_instance, history

            states = (await get_instance(self.hass).async_add_executor_job(
                history.get_last_state_changes, self.hass, 20, eid)).get(eid, [])
        except Exception:  # history is a nice-to-have
            _LOGGER.debug("no history for %s", eid, exc_info=True)
            return
        left = None
        for st in sorted(states, key=lambda x: x.last_changed):
            if st.state == "home":
                left = None
            elif st.state not in ("unavailable", "unknown") and left is None:
                left = st.last_changed
        if left is not None:
            self.state.away_since = min(self.state.away_since, dt_util.as_local(left))

    async def _load_sleep(self) -> None:
        data = await self._sleep_store.async_load() or {}
        start = dt_util.parse_datetime(data.get("sleep_start") or "")
        self.state.sleep_start = dt_util.as_local(start) if start else None
        self.state.sleep_kept = bool(data.get("kept"))
        if data.get("asleep") and self.state.sleep_start is not None:
            focus = self.hass.states.get(self.inputs.get("focus") or "")
            self.state.asleep = focus is not None and focus.state == "on"
        for key in ("morning_start", "coffee_at"):
            t = dt_util.parse_datetime(data.get(key) or "")
            setattr(self.state, key, dt_util.as_local(t) if t else None)
        self.state.morning_over = data.get("morning_over")
        self._sleep_saved = self._sleep_snapshot()

    async def _load_rooms(self) -> None:
        from .engine.model import RoomState

        data = await self._rooms_store.async_load()
        self.state.adopt = True  # also with a saved record: lights the mode wants on may have been switched on meanwhile
        if not data:
            return
        known = {r.room_id for r in self.rooms}
        for rid, d in (data.get("rooms") or {}).items():
            if rid not in known:
                continue
            rs = self.state.rooms.setdefault(rid, RoomState())
            rs.auto_on = set(d.get("auto_on") or [])
            rs.held_on = set(d.get("held_on") or [])
            for key in ("manual_since", "scene_since", "occupied_since", "empty_since"):
                t = dt_util.parse_datetime(d.get(key) or "")
                setattr(rs, key, dt_util.as_local(t) if t else None)
            rs.occupied = bool(d.get("occupied"))
            rs.manual_hold_min = d.get("manual_hold_min")
        self.state.morning_lit = set(data.get("morning_lit") or [])
        self._rooms_saved = self._rooms_snapshot()

    async def _load_adopt_hint(self) -> None:
        """Who switched each light on last (past day of the journal): the controller or a scene -> ours, a person -> not."""
        def work() -> dict[str, bool]:
            events = [(r["time"], r["light"], r.get("on") is True)
                      for r in self.journal.read("decisions", 1) if r.get("live") and "light" in r]
            events += [(r["time"], r["light"], r.get("kind") == "scene" and r.get("to") == "on")
                       for r in self.journal.read("overrides", 1) if "light" in r]
            hint: dict[str, bool] = {}
            for _t, light, ours in sorted(events, key=lambda x: x[0]):
                hint[light] = ours
            return hint

        try:
            self.state.adopt_hint = await self.hass.async_add_executor_job(work)
        except Exception:  # a hint only
            _LOGGER.debug("no adoption hint from the journal", exc_info=True)

    def _rooms_snapshot(self) -> dict:
        def iso(t: datetime | None) -> str | None:
            return t.isoformat() if t else None

        return {"rooms": {rid: {"auto_on": sorted(rs.auto_on), "held_on": sorted(rs.held_on),
                                "manual_since": iso(rs.manual_since), "scene_since": iso(rs.scene_since),
                                "occupied": rs.occupied, "occupied_since": iso(rs.occupied_since),
                                "empty_since": iso(rs.empty_since), "manual_hold_min": rs.manual_hold_min}
                          for rid, rs in self.state.rooms.items()},
                "morning_lit": sorted(self.state.morning_lit)}

    def _save_rooms(self) -> None:
        snap = self._rooms_snapshot()
        if snap == self._rooms_saved:
            return
        self._rooms_saved = snap
        self._rooms_store.async_delay_save(lambda: snap, 5)

    def _sleep_snapshot(self) -> dict:
        st = self.state

        def iso(t: datetime | None) -> str | None:
            return t.isoformat() if t else None

        return {"sleep_start": iso(st.sleep_start), "kept": st.sleep_kept, "asleep": st.asleep,
                "morning_start": iso(st.morning_start), "coffee_at": iso(st.coffee_at), "morning_over": st.morning_over}

    def _save_sleep(self) -> None:
        snap = self._sleep_snapshot()
        if snap == self._sleep_saved:
            return
        self._sleep_saved = snap
        self._sleep_store.async_delay_save(lambda: snap, 5)

    def _seed(self) -> None:
        """After a restart, take 'away since' and 'desk empty since' from the entities instead of starting at zero."""
        from .engine.model import RoomKind, RoomState

        person = self.hass.states.get(self.inputs.get("person") or "")
        if person is not None and person.state not in ("home", "unavailable", "unknown"):
            self.state.away_since = dt_util.as_local(person.last_changed)
        for r in self.rooms:
            if r.kind is RoomKind.DESK and r.presence_sensor:
                ps = self.hass.states.get(r.presence_sensor)
                if ps is None or ps.state not in ("on", "off"):
                    continue
                rs = self.state.rooms.setdefault(r.room_id, RoomState())
                occupied = ps.state == "on"
                kept = rs.occupied_since if occupied else rs.empty_since
                if rs.occupied == occupied and kept is not None:
                    continue  # saved before the restart and still true: keep when you really sat down / left
                rs.occupied = occupied
                since = dt_util.as_local(ps.last_changed)
                rs.occupied_since, rs.empty_since = (since, None) if occupied else (None, since)

    async def async_stop(self) -> None:
        await self._rooms_store.async_save(self._rooms_snapshot())
        await self.journal.async_stop()
        await self.history.async_stop()
        for u in self._unsubs:
            u()
        self._unsubs.clear()
        for t in (self._timer, self._soon):
            if t:
                t()

    def set_live(self, room_id: str, live: bool) -> None:
        self.live[room_id] = live
        self._schedule_soon()

    def set_routine(self, on: bool) -> None:
        self.routine = on
        self._schedule_soon()

    # ------------------------------------------------------------------ the phone question (sleep routine)

    def _ask(self, rooms: list[str]) -> None:
        """A person took over rooms during the bedtime routine: ask how long to leave them (inputs.notify)."""
        target = self.inputs.get("notify")
        if not target or not rooms:
            return
        now = dt_util.utcnow()
        rooms = [r for r in rooms if now - self._asked.get(r, now - timedelta(hours=1)) > timedelta(minutes=2)]
        if not rooms:
            return
        for r in rooms:
            self._asked[r] = now
        names = {r.room_id: r.name for r in self.rooms}
        what = ", ".join(names.get(r, r) for r in rooms)
        key = ",".join(rooms)
        holds = [int(m) for m in self.settings.routine_ask_holds_min]
        usual = self.settings.manual_max_h
        actions = [{"action": f"LC_HOLD|{m}|{key}", "title": f"Keep {m} min" if m < 60 else f"Keep {m // 60} h"}
                   for m in holds]
        actions.append({"action": f"LC_HOLD|0|{key}", "title": f"As usual ({usual:g} h)"})
        domain, _, service = target.partition(".")
        data = {"title": "Bedtime", "message": f"{what}: changed by hand during the bedtime fade. How long should it stay?",
                "data": {"actions": actions, "tag": f"light_controller_{key}", "group": "light_controller",
                         "push": {"interruption-level": "time-sensitive"}}}
        self.hass.async_create_task(self.hass.services.async_call(domain or "notify", service, data))
        for r in rooms:
            self.decisions[r].appendleft(f"{dt_util.now():%H:%M:%S} asked on the phone how long to leave it")

    @callback
    def _on_notification_action(self, event: Event) -> None:
        action = str(event.data.get("action") or "")
        if not action.startswith("LC_HOLD|"):
            return
        try:
            _, minutes, key = action.split("|", 2)
            hold = int(minutes) or None
        except ValueError:
            return
        now = dt_util.now()
        for rid in key.split(","):
            rs = self.state.rooms.get(rid)
            if rs is None or rs.manual_since is None:
                continue  # the hand-off is over already (a mode change, e.g. sleep)
            rs.manual_since, rs.manual_hold_min = now, hold
            self.decisions[rid].appendleft(
                f"{now:%H:%M:%S} phone: leave it {f'{hold} min' if hold else f'{self.settings.manual_max_h:g} h (as usual)'}"
                + (", then the bedtime fade picks it up again" if hold else ""))
            _LOGGER.info("sleep routine: %s left alone for %s min (phone)", rid, hold or self.settings.manual_max_h * 60)
        self._schedule_soon()

    # ------------------------------------------------------------------ events

    @callback
    def _on_call_service(self, event: Event) -> None:
        if event.data.get("domain") == "scene":
            now = dt_util.utcnow()
            ids = (event.data.get("service_data") or {}).get(ATTR_ENTITY_ID) or []
            self._scene_contexts[event.context.id] = now
            self._scene_names[event.context.id] = ", ".join(
                self._name(e) for e in ([ids] if isinstance(ids, str) else ids)) or "a scene"
            for k in [k for k, t in self._scene_contexts.items() if now - t > timedelta(seconds=30)]:
                del self._scene_contexts[k]
                self._scene_names.pop(k, None)

    def _name(self, eid: str) -> str:
        st = self.hass.states.get(eid)
        return st.name if st is not None else eid

    @callback
    def _on_state(self, event: Event) -> None:
        eid = event.data["entity_id"]
        if eid in self.room_of:
            self._classify(eid, event.data.get("old_state"), event.data.get("new_state"))
        self._schedule_soon()

    def _classify(self, eid: str, old: State | None, new: State | None) -> None:
        if old is None or new is None or "unavailable" in (old.state, new.state) or "unknown" in (old.state, new.state):
            return
        ctx = new.context
        if ctx.id in self._own_contexts or (ctx.parent_id and ctx.parent_id in self._own_contexts):
            return
        o, n = light_state(old), light_state(new)
        until = self._own_until.get(eid)
        if until and dt_util.utcnow() < until and ctx.user_id is None and n.on == self._own_on.get(eid, n.on):
            # an echo of our own command (groups and slow fades lose the context). A change by a signed-in user, or
            # one that flips the light against what we just asked for, is a person: fades must not swallow it.
            return
        if n.on and (not o.on or (o.brightness is not None and n.brightness is not None and n.brightness > o.brightness + 3)):
            self._brighter.add(eid)
        changed = (o.on != n.on
                   or (n.on and o.brightness is not None and n.brightness is not None and abs(o.brightness - n.brightness) > 3)
                   or (n.on and o.kelvin and n.kelvin and abs(o.kelvin - n.kelvin) > 150))
        if not changed:
            return
        scene = ctx.id in self._scene_contexts or (ctx.parent_id or "") in self._scene_contexts
        automation = ctx.user_id is None and ctx.parent_id is not None
        if automation and not scene and not self.live.get(self.room_of[eid]):
            return  # shadow room: the old automations are not people
        self._foreign.add(eid)
        if scene:
            self._scenes[eid] = "scene"
        if eid in self.self_managed:
            return
        kind = "scene" if scene else "automation" if automation else "human"
        self._pending.append({
            "time": dt_util.now().isoformat(timespec="seconds"), "light": eid, "room": self.room_of[eid], "kind": kind,
            "to": "on" if n.on else "off", "sim_on": o.on, "brightness_from": o.brightness, "brightness_to": n.brightness,
            "kelvin_from": o.kelvin, "kelvin_to": n.kelvin, "user": ctx.user_id, "live": self.live.get(self.room_of[eid], False),
            "scene": (self._scene_names.get(ctx.id) or self._scene_names.get(ctx.parent_id or "")) if scene else None,
        })

    def _schedule_soon(self) -> None:
        if self._soon is None:
            self._soon = async_call_later(self.hass, 0.5, self._soon_cb)

    @callback
    def _soon_cb(self, _now: datetime) -> None:
        self._soon = None
        self._tick()

    @callback
    def _timer_cb(self, _now: datetime) -> None:
        self._timer = None
        self._tick()

    # ------------------------------------------------------------------ tick

    def _value(self, eid: str | None) -> str | None:
        if not eid:
            return None
        st = self.hass.states.get(eid)
        return None if st is None else st.state

    def _inputs(self) -> Inputs:
        now = dt_util.now()
        i = self.inputs
        sun = self.hass.states.get(i.get("sun", "sun.sun"))
        sensors: dict[str, float | bool | None] = {}
        for e in sensor_entities(self.rooms):
            v = self._value(e)
            if v in (None, "unavailable", "unknown"):
                sensors[e] = None
            elif v in ("on", "off"):
                sensors[e] = v == "on"
            elif e in self.activity_sensors:
                sensors[e] = v == "active"  # active | idle | locked | asleep | off ...
            else:
                try:
                    sensors[e] = float(v)
                except ValueError:
                    sensors[e] = None
        foreign, scenes = frozenset(self._foreign), dict(self._scenes)
        self._foreign.clear()
        self._scenes.clear()
        return Inputs(
            now=now,
            sun_elevation=sun.attributes.get("elevation") if sun else None,
            sun_rising=bool(sun.attributes.get("rising")) if sun else False,
            home=self._value(i.get("person")) == "home",
            focus=self._value(i.get("focus")) == "on",
            beamer=self._value(i.get("beamer")) == "on",
            lights={e: self._light_state(e) for e in self.room_of},
            sensors=sensors,
            foreign_changes=foreign,
            scene_changes=scenes,
            others_home=any(self._value(e) == "home" for e in self.others),
            coffee=frozenset(e for e in self.coffee if (self._value(e) or "off").lower() not in COFFEE_OFF),
            daylight_h=self.daylight_h,
            routine=self.routine,
        )

    @callback
    def _tick(self) -> None:
        if self._timer:
            self._timer()
            self._timer = None
        try:
            self._last_inputs = self._inputs()
            res = step(self.rooms, self.settings, self.curve, self._last_inputs, self.state)
        except Exception:  # never let one bad tick stop the controller
            _LOGGER.exception("light controller step failed")
            self._timer = async_call_later(self.hass, 60, self._timer_cb)
            return
        self._save_sleep()
        self._save_rooms()
        self._maybe_project(res)
        prev = self.last
        self.last = res
        try:
            self.ladder = mode_ladder(self.rooms, self.settings, self._last_inputs, self.state, res.mode, self.person_name)
        except Exception:  # explanations must never break the controller
            _LOGGER.exception("light controller explanation failed")
            self.ladder = []
        if prev is None or prev.mode is not res.mode:
            why = next((r["text"] for r in self.ladder if r["hit"]), "")
            self.journal.mode({"time": dt_util.now().isoformat(timespec="seconds"), "mode": res.mode.value,
                               "from": prev.mode.value if prev else None, "why": why})
        stamp = dt_util.now().strftime("%H:%M:%S")
        for rec in self._pending:
            look, why = (prev.targets.get(rec["light"], (None, "-")) if prev else (None, "-"))
            rec.update(mode=prev.mode.value if prev else res.mode.value, target=why.split(":")[0], why=why,
                       curve_kelvin=res.kelvin, curve_cap=res.brightness_cap, inputs=self._snapshot())
            self.journal.override(rec)
            self.history.override(rec, rec.get("user") or "")
        self._pending.clear()
        if res.ask:
            brighter = {self.room_of[e] for e in self._brighter if e in self.room_of}
            self._ask([r for r in res.ask if r in brighter and self.live.get(r, False)])
        self._brighter.clear()
        now = dt_util.utcnow()
        for c in res.commands:
            room = self.room_of[c.entity_id]
            live = self.live.get(room, False)
            key = (live, c.look.on, c.look.brightness, c.look.kelvin)
            last = self._sent.get(c.entity_id)
            if last is not None and last[0] == key and (now - last[1]).total_seconds() < REPEAT_S:
                continue  # the light has not caught up yet (slow transition) or ignores us: do not hammer it
            self._sent[c.entity_id] = (key, now)
            self.decisions[room].appendleft(f"{stamp} {'' if live else '(shadow) '}{_describe(c)}")
            self.journal.decision({"time": dt_util.now().isoformat(timespec="seconds"), "light": c.entity_id, "room": room,
                                   "live": live, "on": c.look.on, "brightness": c.look.brightness, "kelvin": c.look.kelvin,
                                   "reason": c.reason, "mode": res.mode.value})
            if live:
                self._send(c)
        async_dispatcher_send(self.hass, SIGNAL_UPDATE)
        self._timer = async_call_later(self.hass, res.next_tick_s, self._timer_cb)

    def history_inputs(self) -> dict[str, bool | None]:
        """The inputs drawn under the light history, one value per minute."""
        i = self.inputs

        def on(eid: str | None, value: str = "on") -> bool | None:
            v = self._value(eid) if eid else None
            return None if v in (None, "unavailable", "unknown") else v == value

        out: dict[str, bool | None] = {
            "Focus": on(i.get("focus")),
            "Asleep": self.state.asleep,
            "You home": on(i.get("person"), "home"),
        }
        if self.others:
            out["Others home"] = any(self._value(e) == "home" for e in self.others)
        if i.get("beamer"):
            out["Projector"] = on(i.get("beamer"))
        for r in self.rooms:
            if r.presence_sensor:
                out[f"{r.name} occupied"] = on(r.presence_sensor)
            if r.motion_sensor:
                out[f"{r.name} motion"] = on(r.motion_sensor)
        return out

    def _snapshot(self) -> dict[str, Any]:
        """The inputs worth keeping next to an override (for learning thresholds later)."""
        i = self.inputs
        sun = self.hass.states.get(i.get("sun", "sun.sun"))
        snap: dict[str, Any] = {"sun_elevation": sun.attributes.get("elevation") if sun else None,
                                "home": self._value(i.get("person")), "focus": self._value(i.get("focus")),
                                "beamer": self._value(i.get("beamer"))}
        for e in sensor_entities(self.rooms):
            snap[e] = self._value(e)
        return snap

    def _maybe_project(self, res: Result) -> None:
        """Refresh the look-ahead at most once a minute (and at once after a mode change), off the event loop."""
        now = dt_util.utcnow()
        stale = self._projected_at is None or now - self._projected_at >= timedelta(seconds=60) or (
            self.last is not None and self.last.mode is not res.mode)
        if self._projecting or not stale or self._last_inputs is None:
            return
        import copy
        from dataclasses import replace

        from .engine.project import project

        self._projecting, self._projected_at = True, now
        inp = replace(self._last_inputs, lights={e: self._light_state(e) for e in self.room_of})
        st = copy.deepcopy(self.state)
        lat, lon = self.hass.config.latitude, self.hass.config.longitude

        async def run() -> None:
            try:
                out = await self.hass.async_add_executor_job(project, self.rooms, self.settings, self.curve, inp, st, lat, lon)
                names = {e: self._name(e) for e in self.room_of}
                for ev in out["events"]:
                    for k in ("on", "off", "dim", "bright"):
                        ev[k] = [{"entity_id": e, "name": names.get(e, e)} for e in ev[k]]
                out["assumes"] = "if nothing else changes: presence, Focus and projector stay as they are and nobody touches a switch"
                out["at"] = dt_util.now().isoformat()
                self.projection = out
            except Exception:  # the look-ahead must never break the controller
                _LOGGER.exception("light controller projection failed")
            finally:
                self._projecting = False

        self.hass.async_create_task(run())

    def _light_state(self, eid: str) -> LightState:
        ls = light_state(self.hass.states.get(eid))
        comp = self.colour_on.get(eid)
        return with_companion_colour(ls, [self.hass.states.get(e) for e in comp]) if comp else ls

    def _send(self, c: Command) -> None:
        ctx = Context()
        self._own_contexts.append(ctx.id)
        targets = [c.entity_id, *c.companions]
        until = dt_util.utcnow() + timedelta(seconds=ECHO_WINDOW_S + (c.look.transition or 0))
        for e in targets:
            self._own_until[e] = until
            self._own_on[e] = c.look.on
        if not c.look.on:
            data: dict[str, Any] = {ATTR_ENTITY_ID: c.entity_id}
            if c.look.transition:
                data["transition"] = c.look.transition
            self.hass.async_create_task(self.hass.services.async_call("light", "turn_off", data, context=ctx))
            return
        colour_on_companions = c.entity_id in self.colour_on
        data = {ATTR_ENTITY_ID: c.entity_id}
        if c.look.brightness is not None:
            data["brightness_pct"] = c.look.brightness
        if c.look.kelvin is not None and not colour_on_companions:
            data["color_temp_kelvin"] = c.look.kelvin
        if c.look.transition:
            data["transition"] = c.look.transition
        colour_only = colour_on_companions and c.look.brightness is None and self.hass.states.is_state(c.entity_id, "on")
        if not colour_only:  # a colour-only change goes to the segments alone
            self.hass.async_create_task(self.hass.services.async_call("light", "turn_on", data, context=ctx))
        if c.companions:
            cdata: dict[str, Any] = {ATTR_ENTITY_ID: list(c.companions)}
            if colour_on_companions and c.look.kelvin is not None:
                cdata["color_temp_kelvin"] = c.look.kelvin  # HA turns it into RGB for the segments
                if c.look.transition:
                    cdata["transition"] = c.look.transition
            self.hass.async_create_task(self.hass.services.async_call("light", "turn_on", cdata, context=ctx))


def _describe(c: Command) -> str:
    lk = c.look
    parts = [c.entity_id, "on" if lk.on else "off"]
    if lk.brightness is not None:
        parts.append(f"{lk.brightness}%")
    if lk.kelvin is not None:
        parts.append(f"{lk.kelvin}K")
    return " ".join(parts) + f"  [{c.reason}]"
