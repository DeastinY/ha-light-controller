"""Websocket commands for the panel: what the controller is doing and why, its journal, and learning.

light_controller/overview                    the current mode with its reasoning, every room and light with a sentence,
                                             who controls each light, the modifiers in force and what happens next
light_controller/journal   {hours}           mode changes, decisions and people's changes, each with a sentence
light_controller/learning  {days}            suggestions with evidence, plus statistics of people's changes
light_controller/suggestion {key, action}    accept | dismiss | restore a suggestion (accept edits the room config)
light_controller/import_overrides {records}  add past overrides (e.g. from tools/replay.py) to the journal, then relearn
light_controller/history_days                the days with light history
light_controller/history   {date}            one day of light history (see history.py), with names for people
light_controller/simulate  {date?}           a typical day run through the engine with the live configuration
light_controller/import_history {days, overwrite?}  store days of light history built elsewhere (never today)
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import timedelta
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .const import CONF_CONFIG, DOMAIN
from .engine.explain import MODE_INFO, TRIGGER_TEXT, override_text, target_text
from .engine.learn import apply

ORDER = ["away", "wake", "sleep", "beamer", "wind_down", "evening", "dull", "day"]


@callback
def async_register(hass: HomeAssistant) -> None:
    for fn in (ws_overview, ws_journal, ws_learning, ws_suggestion, ws_import, ws_history_days, ws_history, ws_simulate,
               ws_import_history):
        websocket_api.async_register_command(hass, fn)


def _entry(hass: HomeAssistant):
    for e in hass.config_entries.async_entries(DOMAIN):
        if getattr(e, "runtime_data", None) is not None:
            return e
    return None


def _name(hass: HomeAssistant, eid: str) -> str:
    st = hass.states.get(eid)
    return st.name if st is not None else eid.split(".", 1)[-1].replace("_", " ")


async def _users(hass: HomeAssistant, ids: set[str | None]) -> dict[str, str]:
    out = {}
    for uid in ids:
        if uid:
            u = await hass.auth.async_get_user(uid)
            out[uid] = u.name if u and u.name else "Someone"
    return out


def _iso(d) -> str | None:
    return d.isoformat() if d else None


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/overview"})
@callback
def ws_overview(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    entry = _entry(hass)
    if entry is None:
        connection.send_error(msg["id"], "not_ready", "Light Controller is not running")
        return
    c = entry.runtime_data
    reg = er.async_get(hass)
    res = c.last
    rooms = []
    for r in c.rooms:
        rs = c.state.rooms.get(r.room_id)
        manual_since = rs.manual_since if rs else None
        status = "manual" if manual_since else "scene" if rs and rs.scene_since else "auto"
        lights = []
        for lc in r.lights:
            st = hass.states.get(lc.entity_id)
            look, why = res.targets.get(lc.entity_id, (None, "-")) if res else (None, "-")
            a = st.attributes if st else {}
            b = a.get("brightness")
            is_on = st.state == "on" if st is not None and st.state in ("on", "off") else None
            control = _control(c, r, rs, lc, st, status)
            ls = c._light_state(lc.entity_id)
            rgb = a.get("rgb_color")
            if lc.colour_companions:
                rgb = next((cs.attributes.get("rgb_color") for cs in (hass.states.get(e) for e in lc.companions)
                            if cs is not None and cs.state == "on"), rgb)
            lights.append({
                "control": control, "can": "on/off" if not ls.dimmable else "brightness + colour" if ls.color_temp else "brightness",
                "colour_on_segments": bool(lc.colour_companions),
                "entity_id": lc.entity_id, "name": _name(hass, lc.entity_id),
                "state": st.state if st else "missing", "brightness": round(b / 2.55) if b is not None else None,
                "kelvin": ls.kelvin if ls.available else None, "rgb": rgb,
                "why": why, "text": target_text(why, look, is_on), "kind": why.partition(":")[0],
                "on_in": sorted(t.value for t in lc.on_in), "self_managed": lc.self_managed,
                "follow_curve": lc.follow_curve, "beamer_off": lc.beamer_off,
            })
        rooms.append({
            "room_id": r.room_id, "name": r.name, "kind": r.kind.value, "live": c.live.get(r.room_id, False),
            "live_entity": reg.async_get_entity_id("switch", DOMAIN, f"{entry.entry_id}_live_{r.room_id}"),
            "status": status, "manual_since": _iso(manual_since),
            "manual_until": _iso(manual_since + timedelta(hours=c.settings.manual_max_h)) if manual_since else None,
            "scene_since": _iso(rs.scene_since if rs else None), "lights": lights,
        })
    mode = res.mode.value if res else None
    connection.send_result(msg["id"], {
        "now": dt_util.now().isoformat(), "mode": mode, "mode_title": MODE_INFO.get(mode or "", ("", ""))[0],
        "mode_does": MODE_INFO.get(mode or "", ("", ""))[1], "mode_since": _iso(c.state.mode_since),
        "modes": [{"mode": m, "title": MODE_INFO[m][0], "does": MODE_INFO[m][1]} for m in ORDER],
        "ladder": c.ladder, "person": c.person_name,
        "curve": {"kelvin": res.kelvin if res else None, "cap": res.brightness_cap if res else None},
        "triggers": TRIGGER_TEXT, "rooms": rooms,
        "flags": res.flags if res else {}, "modifiers": _modifiers(c, res), "context": _context(hass, c),
        "next": c.projection, "today": _today_modes(c), "recent": _recent(c),
    })


CONTROL_TEXT = {
    "own": "The controller switched it on: it sets it and switches it off when the mode no longer wants it.",
    "dim": "Someone else switched it on: the controller leaves it on and only dims and warms it.",
    "idle": "As the mode wants it; nothing to do.",
    "hands": "Changed by hand: the controller leaves this room alone for now.",
    "scene": "A scene set the look: kept, only dimmed and warmed until the mode changes.",
    "self": "Has its own timer or app: not driven here.",
    "na": "Unavailable in Home Assistant.",
    "shadow": "The room is in shadow mode: the controller only shows what it would do.",
}


def _control(c, r, rs, lc, st, status: str) -> str:
    """Who has this light right now (see CONTROL_TEXT)."""
    if not c.live.get(r.room_id, False):
        return "shadow"
    if st is None or st.state not in ("on", "off"):
        return "na"
    if lc.self_managed:
        return "self"
    if status == "manual":
        return "hands"
    if status == "scene":
        return "scene"
    if st.state == "on":
        return "own" if rs and (lc.entity_id in rs.auto_on or lc.entity_id in rs.held_on) else "dim"
    return "idle"


def _modifiers(c, res) -> list[dict]:
    from .engine.engine import _between, _desk_day

    s, now = c.settings, dt_util.now()
    inp = c._last_inputs
    flags = res.flags if res else {}
    out = []
    if s.desk_settled_min is not None:
        window = f"{s.desk_settled_from:%H:%M}–{s.desk_settled_until:%H:%M}" if s.desk_settled_from and s.desk_settled_until else "daytime"
        out.append({"key": "settled", "title": "Settled at the desk", "active": bool(flags.get("settled")),
                    "text": f"at the desk ≥ {s.desk_settled_min} min, {window}, nobody else home → the other rooms fade out"})
    out.append({"key": "desk_away", "title": "Desk away", "active": bool(flags.get("desk_away")),
                "text": f"left the desk ≥ {s.desk_away_delay_min:g} min in the daytime → the rest of the flat gets bright"})
    if s.desk_until is not None or s.desk_days:
        hours = inp is not None and _desk_day(s, inp) and _between(now.time(), s.desk_from or now.time().min,
                                                                    s.desk_until or now.time().max)
        days = "Mon–Fri" if s.desk_days == frozenset({"mon", "tue", "wed", "thu", "fri"}) else ", ".join(sorted(s.desk_days))
        until = f" until {s.desk_until:%H:%M}" if s.desk_until else ""
        out.append({"key": "desk_hours", "title": "Desk hours", "active": bool(hours),
                    "text": f"{days}{until}: the desk lights follow presence; afterwards only the evening light"})
    cap = res.brightness_cap if res else 100
    out.append({"key": "cap", "title": "Brightness cap", "active": cap < 100,
                "text": f"wind-down / projector: lights stay below {cap} %" if cap < 100 else "wind-down / projector dimming"})
    return out


def _context(hass: HomeAssistant, c) -> list[list]:
    """Short chips: the inputs the decisions depend on."""
    i, out = c.inputs, []
    person = hass.states.get(i.get("person") or "")
    if person is not None:
        out.append([person.name.split(" ")[0], "home" if person.state == "home" else "away"])
    for e in c.others:
        st = hass.states.get(e)
        if st is not None:
            out.append([st.name.split(" ")[0], "home" if st.state == "home" else "away"])
    for r in c.rooms:
        rs = c.state.rooms.get(r.room_id)
        if r.presence_sensor and rs is not None:
            if rs.occupied and rs.occupied_since:
                m = int((dt_util.now() - rs.occupied_since).total_seconds() // 60)
                out.append(["At the desk", f"{m // 60} h {m % 60} min" if m >= 60 else f"{m} min"])
            else:
                out.append(["At the desk", "no"])
    if i.get("focus"):
        out.append(["Sleep Focus", "on" if c._value(i["focus"]) == "on" else "off"])
    if i.get("beamer"):
        out.append(["Projector", "on" if c._value(i["beamer"]) == "on" else "off"])
    sun = hass.states.get(i.get("sun", "sun.sun"))
    if sun is not None and sun.attributes.get("elevation") is not None:
        out.append(["Sun", f"{round(sun.attributes['elevation'])}° {'rising' if sun.attributes.get('rising') else 'setting'}"])
    if c.daylight_h is not None:
        h = c.daylight_h
        out.append(["Daylight", f"{int(h)} h {round((h % 1) * 60)} min"])
    return out


RECENT_H, RECENT_STEP = 6, 2   # the Right now chart: the last hours of samples, one in every few minutes


def _recent(c) -> dict | None:
    """The last RECENT_H hours of today's light history, every RECENT_STEP minutes: {"start": iso, "step": minutes,
    "lights": {entity: [null | -1 | 0 | [brightness, kelvin]]}, "modes": [...]} (today only: not before midnight)."""
    day, now = c.history.today, dt_util.now()
    if not day or day.get("date") != now.date().isoformat():
        return None
    m = now.hour * 60 + now.minute
    m0 = max(0, m - RECENT_H * 60)
    m0 -= m0 % RECENT_STEP

    def pick(arr: list) -> list:
        return arr[m0:m + 1:RECENT_STEP]

    return {"start": now.replace(hour=m0 // 60, minute=m0 % 60, second=0, microsecond=0).isoformat(), "step": RECENT_STEP,
            "lights": {e: pick(a) for e, a in day.get("lights", {}).items() if e in c.room_of},
            "modes": pick(day.get("modes") or [])}


def _today_modes(c) -> list[list]:
    """Today's modes so far as [start minute, end minute, mode] (from the light history)."""
    day = c.history.today
    if not day or day.get("date") != dt_util.now().date().isoformat():
        return []
    out: list[list] = []
    for m, mode in enumerate(day.get("modes") or []):
        if mode is None:
            continue
        if out and out[-1][2] == mode and out[-1][1] >= m - 5:
            out[-1][1] = m + 1
        else:
            out.append([m, m + 1, mode])
    return out


def _read(c, name: str, hours: float) -> list[dict]:
    c.journal._flush()
    out = c.journal.read(name, max(1, int(hours // 24) + 1))
    cutoff = dt_util.now() - timedelta(hours=hours)
    return [r for r in out if r["time"] >= cutoff]


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/journal", vol.Optional("hours", default=24): vol.Coerce(float)})
@websocket_api.async_response
async def ws_journal(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    entry = _entry(hass)
    if entry is None:
        connection.send_error(msg["id"], "not_ready", "Light Controller is not running")
        return
    c, hours = entry.runtime_data, msg["hours"]

    def work():
        # one day more of mode changes, so the timeline knows the mode at its left edge
        return _read(c, "modes", hours + 24), _read(c, "decisions", hours), _read(c, "overrides", hours)

    modes, decisions, overrides = await hass.async_add_executor_job(work)
    users = await _users(hass, {o.get("user") for o in overrides})
    for d in decisions:
        d["name"] = _name(hass, d["light"])
        reason = d.get("reason", "")
        kind_why = reason.split(": ", 1)[1] if ": " in reason else reason
        kind, _, why = kind_why.partition(" (")
        d["text"] = target_text(f"{kind}: {why.rstrip(')')}", None)
        d["time"] = d["time"].isoformat()
    for o in overrides:
        o.pop("inputs", None)
        o["name"] = _name(hass, o["light"])
        o["who"] = users.get(o.get("user")) if o.get("user") else None
        o["text"] = override_text(o, o["name"], o["who"])
        o["time"] = o["time"].isoformat()
    for m in modes:
        m["title"] = MODE_INFO.get(m["mode"], (m["mode"], ""))[0]
        m["time"] = m["time"].isoformat()
    connection.send_result(msg["id"], {"modes": modes, "decisions": decisions[-3000:], "overrides": overrides})


def _learned(c) -> dict:
    return c.config.setdefault("learned", {"dismissed": [], "applied": []})


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/learning", vol.Optional("days", default=30): vol.Coerce(int)})
@websocket_api.async_response
async def ws_learning(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    entry = _entry(hass)
    if entry is None:
        connection.send_error(msg["id"], "not_ready", "Light Controller is not running")
        return
    c = entry.runtime_data
    records = await hass.async_add_executor_job(lambda: (c.journal._flush(), c.journal.read("overrides", msg["days"]))[1])
    people = [r for r in records if r.get("kind") in ("human", "scene")]
    users = await _users(hass, {r.get("user") for r in people} | {e.get("user") for s in c.journal.suggestions for e in s.evidence})
    learned = _learned(c)
    sugg = []
    kinds = {lc.entity_id: r.kind.value for r in c.rooms for lc in r.lights}
    for s in c.journal.suggestions:
        name = _name(hass, s.light)
        mode = MODE_INFO.get(s.mode, (s.mode, ""))[0]
        # only offer a button when accepting really changes the configuration
        actionable = bool(s.trigger) and kinds.get(s.light) in ("ambient", "passage") and apply(json.loads(json.dumps(c.config)), s)
        other = {"bedroom": "the sunrise ramp", "desk": "the desk rules"}.get(kinds.get(s.light, ""), "another rule")
        if s.kind == "drop_trigger":
            title = f"{name} gets switched off by hand during {mode}"
            question = (f"Stop switching {name} on when {TRIGGER_TEXT.get(s.trigger, s.trigger)}?" if actionable
                        else f"{name} is driven by {other} here, which this cannot change with one click yet. Noted.")
        else:
            title = f"{name} gets switched on by hand during {mode}"
            question = (f"Switch {name} on automatically when {TRIGGER_TEXT.get(s.trigger, s.trigger)}?" if actionable
                        else f"There is no automatic 'on' for {name} during {mode}; noted as an observation.")
        sugg.append({
            "key": s.key, "kind": s.kind, "light": s.light, "name": name, "mode": s.mode, "mode_title": mode,
            "title": title, "question": question, "votes": s.votes, "against": s.against, "days": s.days,
            "hours": s.hours, "confidence": round(s.confidence, 2), "actionable": actionable,
            "dismissed": s.key in learned["dismissed"],
            "evidence": [{**e, "who": {"scene": "a scene"}.get(e["kind"]) or users.get(e.get("user")) or "someone"}
                         for e in s.evidence],
        })
    by_room = Counter(r["room"] for r in people)
    by_kind = Counter(r["kind"] for r in people)
    by_mode = Counter(r.get("mode", "?") for r in people)
    by_day = Counter(r["time"].date().isoformat() for r in people)
    agreed = sum(1 for r in people if (r["to"] == "on") == (r.get("target") in ("on", "set")) and r.get("target") in ("on", "set", "off"))
    connection.send_result(msg["id"], {
        "days": msg["days"], "total": len(people), "by_room": by_room, "by_kind": by_kind, "by_mode": by_mode,
        "by_day": by_day, "agreed": agreed, "suggestions": sugg, "applied": learned["applied"],
        "rooms": {r.room_id: r.name for r in c.rooms},
        "modes": {m: MODE_INFO[m][0] for m in ORDER},
    })


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/suggestion", vol.Required("key"): str,
                                  vol.Required("action"): vol.In(["accept", "dismiss", "restore"])})
@websocket_api.require_admin
@callback
def ws_suggestion(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    entry = _entry(hass)
    if entry is None:
        connection.send_error(msg["id"], "not_ready", "Light Controller is not running")
        return
    c = entry.runtime_data
    s = next((x for x in c.journal.suggestions if x.key == msg["key"]), None)
    if s is None:
        connection.send_error(msg["id"], "not_found", "No such suggestion (it may have been recomputed)")
        return
    config = json.loads(json.dumps(c.config))
    learned = config.setdefault("learned", {"dismissed": [], "applied": []})
    if msg["action"] == "accept":
        if not apply(config, s):
            connection.send_error(msg["id"], "nothing_to_change", "This suggestion does not change the configuration")
            return
        learned["applied"].append({"key": s.key, "time": dt_util.now().isoformat(timespec="minutes"), "light": s.light,
                                   "name": _name(hass, s.light), "kind": s.kind, "trigger": s.trigger, "votes": s.votes})
        c.journal.suggestions.remove(s)
    elif msg["action"] == "dismiss":
        if s.key not in learned["dismissed"]:
            learned["dismissed"].append(s.key)
    else:
        learned["dismissed"] = [k for k in learned["dismissed"] if k != s.key]
    hass.config_entries.async_update_entry(entry, options={**entry.options, CONF_CONFIG: json.dumps(config, indent=1)})
    c.apply_config(config)
    c._schedule_soon()
    connection.send_result(msg["id"], {"ok": True})


RECORD = vol.Schema({
    vol.Required("time"): str, vol.Required("light"): str, vol.Required("kind"): vol.In(["human", "scene", "automation"]),
    vol.Required("to"): vol.In(["on", "off"]), vol.Required("sim_on"): vol.Coerce(bool), vol.Required("mode"): str,
    vol.Required("target"): str, vol.Optional("why"): str, vol.Optional("scene"): vol.Any(str, None),
}, extra=vol.REMOVE_EXTRA)


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/import_overrides", vol.Required("records"): [dict]})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_import(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    entry = _entry(hass)
    if entry is None:
        connection.send_error(msg["id"], "not_ready", "Light Controller is not running")
        return
    c = entry.runtime_data
    added = 0
    for raw in msg["records"]:
        try:
            r = RECORD(raw)
            dt_util.parse_datetime(r["time"], raise_on_error=True)
        except (vol.Invalid, ValueError) as err:
            connection.send_error(msg["id"], "invalid_record", f"{raw}: {err}")
            return
        if r["light"] not in c.room_of:
            continue
        r.update(room=c.room_of[r["light"]], imported=True, user=None, live=False)
        c.journal._buf["overrides"].append(json.dumps(r))
        added += 1

    def sort_file() -> None:  # keep the journal in time order after an import of older records
        c.journal._flush()
        p = c.journal.path("overrides")
        lines = [ln for ln in p.read_text().splitlines() if ln]
        lines.sort(key=lambda ln: dt_util.parse_datetime(json.loads(ln)["time"]))
        p.write_text("\n".join(lines) + "\n")

    await hass.async_add_executor_job(sort_file)
    await c.journal.async_learn()
    connection.send_result(msg["id"], {"added": added, "suggestions": len(c.journal.suggestions)})


def _running(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]):
    entry = _entry(hass)
    if entry is None:
        connection.send_error(msg["id"], "not_ready", "Light Controller is not running")
        return None
    return entry.runtime_data


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/history_days"})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_history_days(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    c = _running(hass, connection, msg)
    if c is None:
        return
    days = await hass.async_add_executor_job(c.history.days)
    connection.send_result(msg["id"], {"days": days, "today": dt_util.now().date().isoformat()})


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/history", vol.Required("date"): str})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_history(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    c = _running(hass, connection, msg)
    if c is None:
        return
    day = await c.history.async_day(msg["date"])
    if day is None:
        connection.send_error(msg["id"], "not_found", f"No light history for {msg['date']}")
        return
    ids = {o[3] for o in day.get("ov", []) if len(o[3]) == 32}
    names = await _users(hass, ids)
    out = {**day, "ov": [[*o[:3], names.get(o[3], o[3]) or ("HomeKit / switch" if o[2] == "human" else o[2]), *o[4:]]
                         for o in day.get("ov", [])]}
    out["mode_info"] = {k: v[0] for k, v in MODE_INFO.items()}
    connection.send_result(msg["id"], out)


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/simulate", vol.Optional("date"): str})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_simulate(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    from datetime import date as date_cls
    from datetime import time as time_cls
    from zoneinfo import ZoneInfo

    from .controller import light_state
    from .engine.simulate import simulate

    c = _running(hass, connection, msg)
    if c is None:
        return
    if hass.config.latitude is None or hass.config.longitude is None:
        connection.send_error(msg["id"], "no_location", "Home Assistant has no home location")
        return
    try:
        d = date_cls.fromisoformat(msg["date"]) if msg.get("date") else dt_util.now().date()
    except ValueError:
        connection.send_error(msg["id"], "invalid_date", msg.get("date", ""))
        return
    caps = {e: light_state(hass.states.get(e)) for e in c.room_of}
    caps = {e: ls for e, ls in caps.items() if ls.available}
    sunrise = {}
    for day_name, eid in (c.inputs.get("sunrise_helpers") or {}).items():
        v = c._value(eid)
        try:
            sunrise[day_name] = time_cls.fromisoformat(v) if v else None
        except ValueError:
            pass
    tz = ZoneInfo(hass.config.time_zone)
    rec = await hass.async_add_executor_job(simulate, c.rooms, c.settings, c.curve, d, tz, hass.config.latitude,
                                            hass.config.longitude, caps, None, sunrise, c.routine)
    rec["names"] = {e: _name(hass, e) for e in c.room_of}
    rec["mode_info"] = {k: v[0] for k, v in MODE_INFO.items()}
    connection.send_result(msg["id"], rec)


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/import_history", vol.Required("days"): [dict],
                                  vol.Optional("overwrite", default=False): bool})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_import_history(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    c = _running(hass, connection, msg)
    if c is None:
        return
    stored = []
    for day in msg["days"]:
        if not isinstance(day.get("lights"), dict) or len(day.get("modes") or []) != 1440:
            connection.send_error(msg["id"], "invalid_day", f"{day.get('date')}: needs lights and 1440 modes")
            return
        if await c.history.async_import(day, msg["overwrite"]):
            stored.append(day["date"])
    connection.send_result(msg["id"], {"stored": stored})
