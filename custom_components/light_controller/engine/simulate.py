"""Simulate one typical day through the engine: what the configuration does, minute by minute.

Pure Python (no Home Assistant). Returns a record in the same shape as a day of light history (see history.py), so the
panel draws both the same way. The day is a made-up but typical one: you are home, nobody else is, a dull December or
a bright June according to the date, and the times below.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from .curve import CurveSettings
from .engine import DAY_NAMES, step
from .model import EngineState, Inputs, LightState, RoomConfig, RoomKind, Settings
from .sun import daylight_hours, elevation


@dataclass(frozen=True)
class Scenario:
    """Times as minutes after midnight."""

    up: int = 8 * 60 + 30  # the Focus ends
    coffee: int = 8 * 60 + 45  # the coffee machine wakes up (for 20 min)
    bed: int = 23 * 60 + 30  # the Focus starts again
    desk: tuple[tuple[int, int], ...] = ((9 * 60, 12 * 60 + 30), (13 * 60 + 15, 17 * 60 + 45))
    walks: tuple[int, ...] = (6 * 60 + 55, 12 * 60 + 35, 13 * 60 + 10, 18 * 60, 19 * 60 + 30, 23 * 60 + 40)
    others_home: bool = False
    beamer: tuple[tuple[int, int], ...] = ()

    def describe(self) -> str:
        hm = lambda m: f"{m // 60:02d}:{m % 60:02d}"  # noqa: E731
        desk = ", ".join(f"{hm(a)}–{hm(b)}" for a, b in self.desk) or "never"
        return (f"You are home{'' if not self.others_home else ' with others'}; the Focus ends at {hm(self.up)} and starts at "
                f"{hm(self.bed)}; coffee at {hm(self.coffee)}; at the desk {desk}; a few walks through the hall; "
                f"{'projector ' + ', '.join(f'{hm(a)}–{hm(b)}' for a, b in self.beamer) if self.beamer else 'no projector'}.")


WEEKDAY = Scenario()
WEEKEND = Scenario(up=9 * 60 + 30, coffee=9 * 60 + 50, desk=((11 * 60, 12 * 60),),
                   walks=(9 * 60 + 35, 12 * 60 + 5, 14 * 60, 18 * 60, 19 * 60 + 30, 23 * 60 + 40))


@dataclass
class _Sim:
    lights: dict[str, LightState] = field(default_factory=dict)


def default_scenario(d: date, s: Settings) -> Scenario:
    return WEEKDAY if DAY_NAMES[d.weekday()] in s.desk_days and d.weekday() < 5 else WEEKEND


def simulate(rooms: tuple[RoomConfig, ...], s: Settings, cs: CurveSettings, d: date, tz: ZoneInfo, latitude: float,
             longitude: float, caps: dict[str, LightState] | None = None, scenario: Scenario | None = None,
             routine: bool = False) -> dict:
    """Run d (plus two hours of the evening before, so the night is right) and return a day record."""
    sc = scenario or default_scenario(d, s)
    caps = caps or {}
    lights = {lc.entity_id: replace(caps.get(lc.entity_id, LightState(color_temp=lc.follow_curve)), available=True, on=False,
                                    brightness=None, kelvin=None)
              for r in rooms for lc in r.lights}
    passage = [r.motion_sensor for r in rooms if r.kind is RoomKind.PASSAGE and r.motion_sensor]
    desk = [r.presence_sensor for r in rooms if r.kind is RoomKind.DESK and r.presence_sensor]
    lux = [e for r in rooms for e in (r.lux_sensor,) if e]
    st = EngineState()
    day0 = datetime(d.year, d.month, d.day, tzinfo=tz)
    rec = {"date": d.isoformat(), "v": 1, "names": {}, "lights": {e: [] for e in lights}, "modes": [], "ctx": {},
           "ov": [], "scenario": sc.describe()}
    ctx_names = ("Focus", "Asleep", "Desk occupied", "Hall motion")
    for n in ctx_names:
        rec["ctx"][n] = []
    daylight = {}
    t = day0 - timedelta(hours=2)
    while t < day0 + timedelta(days=1):
        today = t.date() == d
        m = t.hour * 60 + t.minute
        if t.date() not in daylight:
            daylight[t.date()] = daylight_hours(datetime(t.year, t.month, t.day, tzinfo=tz), latitude, longitude)
        el, rising = elevation(t, latitude, longitude)
        focus = (not today and m >= sc.bed) or (today and (m < sc.up or m >= sc.bed))
        at_desk = today and any(a <= m < b for a, b in sc.desk)
        walking = today and any(a <= m < a + 2 for a in sc.walks)
        sensors: dict = {e: walking for e in passage} | {e: at_desk for e in desk} | {e: 20.0 for e in lux}
        coffee = frozenset({"coffee"}) if today and sc.coffee <= m < sc.coffee + 20 else frozenset()
        inp = Inputs(now=t, sun_elevation=el, sun_rising=rising, home=True, focus=focus,
                     beamer=today and any(a <= m < b for a, b in sc.beamer), lights=dict(lights), coffee=coffee,
                     sensors=sensors, others_home=sc.others_home, daylight_h=daylight[t.date()],
                     routine=routine)
        res = step(rooms, s, cs, inp, st)
        for c in res.commands:
            o = lights[c.entity_id]
            lights[c.entity_id] = replace(
                o, on=c.look.on,
                brightness=(c.look.brightness if c.look.brightness is not None else (o.brightness or 100)) if c.look.on else None,
                kelvin=(c.look.kelvin if c.look.kelvin is not None else o.kelvin) if c.look.on else o.kelvin)
        if today:
            rec["modes"].append(res.mode.value)
            for e, ls in lights.items():
                rec["lights"][e].append([ls.brightness or 100, ls.kelvin if ls.color_temp else None] if ls.on else 0)
            for n, v in zip(ctx_names, (focus, st.asleep, at_desk, walking), strict=True):
                rec["ctx"][n].append(v)
        t += timedelta(minutes=1)
    rec["daylight_h"] = round(daylight[d], 2)
    return rec
