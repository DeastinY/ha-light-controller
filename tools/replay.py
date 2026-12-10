"""Replay recorded history through the engine, as if the controller had replaced the old automations.

The simulated lights start from the real states. From then on they change only through
  - the engine's commands (applied at once), and
  - changes a person made (logbook: a user context, or no context = wall switch / device),
while changes made by the old automations are ignored. Availability comes from the history.

usage: python tools/replay.py local/rooms.json local/history-....json [--day 2026-11-30] [--events]
prints per day: mode timeline, then per light real vs simulated on-time and switch counts.
"""

from __future__ import annotations

import argparse
import bisect
import json
import sys
from collections import defaultdict
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom_components" / "light_controller"))
from engine.config import rooms_from_list, sensor_entities  # noqa: E402
from engine.curve import CurveSettings  # noqa: E402
from engine.engine import step  # noqa: E402
from engine.model import EngineState, Inputs, LightState, Settings  # noqa: E402
from engine.sun import daylight_hours, elevation  # noqa: E402

TZ = ZoneInfo("UTC")  # replaced by site.json time_zone in main()
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def ts(s: str) -> datetime:
    return datetime.fromisoformat(s).astimezone(TZ)


CAPS: dict[str, dict] = {}


def light_state(rec: dict | None, eid: str | None = None) -> LightState:
    if rec is None or rec["s"] in ("unavailable", "unknown"):
        return LightState(available=False)
    a = {**CAPS.get(eid or "", {}), **{k: v for k, v in rec["a"].items() if v is not None}}
    modes = a.get("supported_color_modes") or ["onoff"]
    b = a.get("brightness")
    return LightState(
        available=True, on=rec["s"] == "on",
        brightness=round(b / 2.55) if b is not None else (100 if rec["s"] == "on" and modes != ["onoff"] else None),
        kelvin=a.get("color_temp_kelvin"),
        dimmable=modes != ["onoff"], color_temp="color_temp" in modes,
        min_kelvin=a.get("min_color_temp_kelvin") or 2000, max_kelvin=a.get("max_color_temp_kelvin") or 6500)


class Series:
    def __init__(self, recs: list[dict]):
        self.recs = recs
        self.t = [ts(r["t"]) for r in recs]

    def at(self, when: datetime) -> dict | None:
        i = bisect.bisect_right(self.t, when) - 1
        return self.recs[i] if i >= 0 else None


def classify(book: list[dict], groups: dict[str, str]) -> dict[str, list[tuple[datetime, str]]]:
    """light -> [(time, 'human' | 'scene' | 'automation')]"""
    out: dict[str, list[tuple[datetime, str]]] = defaultdict(list)
    for e in book:
        eid = groups.get(e["entity_id"], e["entity_id"])
        if e.get("state") is None:
            continue
        if e.get("context_event_type") == "automation_triggered":
            kind = "automation"
        elif (e.get("context_entity_id") or "").startswith("scene.") or e.get("context_domain") == "scene":
            kind = "scene"
        else:
            kind = "human"
        out[eid].append((ts(e["when"]), kind))
    for v in out.values():
        v.sort()
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("rooms")
    ap.add_argument("history")
    ap.add_argument("--day", action="append")
    ap.add_argument("--events", action="store_true")
    ap.add_argument("--light", action="append")
    ap.add_argument("--overrides", help="write every change a person made (with mode and engine target) to this CSV")
    args = ap.parse_args()

    cfg = json.loads(Path(args.rooms).read_text())
    site = json.loads((Path(args.rooms).parent / "site.json").read_text())  # {"latitude", "longitude", "time_zone"}
    _dl: dict = {}

    def daylight(now: datetime) -> float:
        d = now.date()
        if d not in _dl:
            _dl[d] = daylight_hours(now.replace(hour=0, minute=0, second=0, microsecond=0), site["latitude"], site["longitude"])
        return _dl[d]
    global TZ
    TZ = ZoneInfo(site.get("time_zone", "UTC"))
    h = json.loads(Path(args.history).read_text())
    CAPS.update(h.get("caps") or {})
    rooms = rooms_from_list(cfg["rooms"])
    inp_cfg = cfg["inputs"]
    series = {k: Series(v) for k, v in h["states"].items()}
    lights = [lc.entity_id for r in rooms for lc in r.lights]
    groups = {}
    for e in lights:
        rec = series[e].recs[0] if e in series and series[e].recs else None
        for m in (rec or {}).get("a", {}).get("entity_id") or []:
            groups[m] = e
    kinds = classify(h["logbook"], groups)
    s, cs = Settings(), CurveSettings()

    start, end = ts(h["start"]), ts(h["end"])
    # all change times of everything, to step on
    events = sorted({t for sr in series.values() for t in sr.t if start <= t <= end})
    sim: dict[str, LightState] = {e: light_state(series[e].at(start), e) if e in series else LightState(available=False)
                                  for e in lights}
    last_real: dict[str, dict | None] = {e: series[e].at(start) if e in series else None for e in lights}
    st = EngineState()
    now = start
    ei = bisect.bisect_right(events, start)
    stats = defaultdict(lambda: defaultdict(lambda: [0.0, 0.0, 0, 0]))  # day -> light -> [real_on_s, sim_on_s, real_sw, sim_sw]
    modes = defaultdict(list)
    log = defaultdict(list)
    overrides: list[dict] = []
    prev_targets: dict = {}
    seen: set = set()
    sens: dict = {}
    self_managed = {lc.entity_id for r in rooms for lc in r.lights if lc.self_managed}
    desk_lux = next((r.lux_sensor for r in rooms if r.kind.value == "desk"), None)
    next_s = 60.0
    prev_t = now
    while now < end:
        nxt_tick = now + timedelta(seconds=next_s)
        nxt_ev = events[ei] if ei < len(events) else end
        t = min(nxt_tick, nxt_ev, end)
        if t <= now:
            t = now + timedelta(seconds=1)
        # account on-time for the interval [prev_t, t)
        dt = (t - prev_t).total_seconds()
        day = prev_t.date().isoformat()
        for e in lights:
            real = light_state(series[e].at(prev_t), e) if e in series else LightState(available=False)
            stats[day][e][0] += dt if real.on else 0
            stats[day][e][1] += dt if sim[e].on else 0
        prev_t = now = t
        while ei < len(events) and events[ei] <= now:
            ei += 1

        foreign, scenes = set(), {}
        for e in lights:
            rec = series[e].at(now) if e in series else None
            if rec is last_real[e]:
                continue
            old, last_real[e] = last_real[e], rec
            new = light_state(rec, e)
            if old is not None and light_state(old).on != new.on and new.available:
                stats[now.date().isoformat()][e][2] += 1
            if not new.available:
                sim[e] = new
                continue
            if not sim[e].available:
                sim[e] = new
                continue
            # who changed it? look for a logbook entry within 3 s
            kind = None
            for (when, k) in kinds.get(e, []):
                if abs((when - now).total_seconds()) <= 3:
                    kind = k
                    break
            if kind in ("human", "scene"):  # automation changes and attribute-only changes are ignored
                look, why = prev_targets.get(e, (None, "-"))
                rec_key = (now.replace(microsecond=0), e)
                if e not in self_managed and rec_key not in seen:
                    seen.add(rec_key)
                    overrides.append({"time": now.isoformat(timespec="seconds"), "light": e, "kind": kind,
                                      "to": "on" if new.on else "off", "sim_on": int(sim[e].on),
                                      "mode": st.mode.value, "target": why.split(":")[0],
                                      "lux": sens.get(desk_lux) if desk_lux else ""})
                if new.on != sim[e].on or kind == "scene":
                    sim[e] = new
                    foreign.add(e)
                    if kind == "scene":
                        scenes[e] = "scene"
                    if args.events:
                        log[now.date().isoformat()].append(f"{now:%H:%M:%S}  {kind:10s} {e} -> {'on' if new.on else 'off'}"
                                                             f"{f' {new.brightness}%' if new.on and new.brightness else ''}")

        def val(e: str, now: datetime = now):
            rec = series[e].at(now) if e in series else None
            return None if rec is None else rec["s"]

        sens = {}
        for e in sensor_entities(rooms):
            v = val(e)
            if v in (None, "unavailable", "unknown"):
                sens[e] = None
            elif v in ("on", "off"):
                sens[e] = v == "on"
            else:
                try:
                    sens[e] = float(v)
                except ValueError:
                    sens[e] = None
        sun_el, sun_rising = elevation(now, site["latitude"], site["longitude"])
        coffee = inp_cfg.get("coffee") or []
        coffee_on = frozenset(e for e in ([coffee] if isinstance(coffee, str) else coffee)
                              if (val(e) or "off").lower() not in ("off", "sleep", "standby", "unavailable", "unknown"))
        inputs = Inputs(
            now=now, sun_elevation=sun_el, sun_rising=sun_rising,
            home=val(inp_cfg["person"]) == "home", focus=val(inp_cfg["focus"]) == "on", beamer=val(inp_cfg["beamer"]) == "on",
            coffee=coffee_on, lights=dict(sim), sensors=sens, foreign_changes=frozenset(foreign), scene_changes=scenes,
            daylight_h=daylight(now))
        res = step(rooms, s, cs, inputs, st)
        next_s = res.next_tick_s
        prev_targets = res.targets
        dkey = now.date().isoformat()
        if not modes[dkey] or modes[dkey][-1][1] != res.mode.value:
            modes[dkey].append((now, res.mode.value))
        for c in res.commands:
            old = sim[c.entity_id]
            new = replace(old, on=c.look.on,
                          brightness=c.look.brightness if c.look.brightness is not None else old.brightness,
                          kelvin=c.look.kelvin if c.look.kelvin is not None else old.kelvin)
            if old.on != new.on:
                stats[dkey][c.entity_id][3] += 1
            sim[c.entity_id] = new
            if args.events and (not args.light or c.entity_id in args.light):
                lk = c.look
                log[dkey].append(f"{now:%H:%M:%S}  engine     {c.entity_id} -> {'on' if lk.on else 'off'}"
                                 f"{f' {lk.brightness}%' if lk.brightness is not None else ''}"
                                 f"{f' {lk.kelvin}K' if lk.kelvin is not None else ''}  [{c.reason}]")

    if args.overrides:
        import csv
        with open(args.overrides, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(overrides[0].keys()) if overrides else ["time"])
            w.writeheader()
            w.writerows(overrides)
        print("overrides:", len(overrides), "->", args.overrides)

    for day in sorted(stats):
        if args.day and day not in args.day:
            continue
        print(f"\n=== {day}  modes: " + "  ".join(f"{t:%H:%M} {m}" for t, m in modes[day]))
        print(f"  {'light':42s} {'real h':>7s} {'sim h':>7s} {'real sw':>8s} {'sim sw':>7s}")
        for e in lights:
            if args.light and e not in args.light:
                continue
            r = stats[day][e]
            print(f"  {e:42s} {r[0] / 3600:7.1f} {r[1] / 3600:7.1f} {r[2]:8d} {r[3]:7d}")
        if args.events:
            for line in log[day]:
                print("   ", line)


if __name__ == "__main__":
    main()
