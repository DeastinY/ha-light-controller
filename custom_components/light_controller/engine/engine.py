"""The light controller engine: inputs + memory -> flat mode, per-light targets, commands.

`step()` is a pure function apart from mutating the EngineState it is given. It runs on every input
change and at least every `Result.next_tick_s` seconds. The HA glue and the replay tool both call it.

Per light the engine decides one of:
  on      switch on with this look if it is off; if it is already on, only adjust it
  off     switch off if it is on
  adjust  leave on/off alone; if on, apply the curve and the brightness caps
  set     drive exactly to this look (ramps and fades)
  None    not managed right now (manual room, or nothing to do)
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta

from .curve import CurveSettings, beamer_cap, brightness_cap, kelvin
from .model import (
    Command,
    EngineState,
    Inputs,
    LightConfig,
    LightState,
    Look,
    Mode,
    Result,
    RoomConfig,
    RoomKind,
    RoomState,
    Settings,
    Trigger,
)

FAST_TICK = 15.0
SLOW_TICK = 60.0


@dataclass
class Target:
    kind: str  # on | off | adjust | set | hold
    look: Look | None
    reason: str


PRESENCE_UNKNOWN_HOLD = timedelta(minutes=10)  # how long an unavailable presence sensor keeps the last state

def _t(now: datetime) -> time:
    return now.time()


def _between(t: time, start: time, end: time) -> bool:
    """start <= t < end, wrapping over midnight."""
    if start <= end:
        return start <= t < end
    return t >= start or t < end


def _at(now: datetime, t: time) -> datetime:
    return now.replace(hour=t.hour, minute=t.minute, second=0, microsecond=0)


@dataclass
class Context:
    rooms: tuple[RoomConfig, ...]
    s: Settings
    cs: CurveSettings
    inp: Inputs
    st: EngineState
    mode: Mode
    kelvin: int
    cap: int
    prev_kelvin: int
    desk_away: bool
    settled: bool = False
    fast: bool = False


# --------------------------------------------------------------------------- mode


SLEEP_NIGHT_FROM, SLEEP_NIGHT_UNTIL = time(18, 0), time(6, 0)  # a sleep onset outside this is a nap, not the night
SLEEP_STALE = timedelta(hours=16)
SLEEP_REAL = timedelta(hours=2)


COFFEE_EARLY = timedelta(minutes=15)  # the coffee machine woke this long before the Focus ended: it still counts


def morning_active(inp: Inputs, st: EngineState) -> bool:
    """The morning runs: the Sleep Focus ended today and the day has not taken over yet."""
    today = inp.now.date().isoformat()
    return (st.morning_start is not None and st.morning_start.date().isoformat() == today
            and st.morning_over != today)


def _update_morning(s: Settings, inp: Inputs, st: EngineState) -> None:
    """Start, coffee and end of the morning (called once per tick, after the sleep state is updated).

    Start: the Focus is off after a night's sleep (st.sleep_start is only kept for a real night), between morning_from and
    wake_end. Coffee: a coffee entity switches on (the machine wakes) while the morning waits for it. End: the fade and
    the hold are over, nobody made coffee by wake_end, or the person left."""
    now, today = inp.now, inp.now.date().isoformat()
    prev = st.coffee_prev if st.coffee_prev is not None else inp.coffee
    if inp.coffee - prev:
        st.coffee_rise = now
    st.coffee_prev = inp.coffee
    if (not morning_active(inp, st) and st.morning_over != today and not inp.focus and inp.home
            and st.sleep_start is not None and now - st.sleep_start < SLEEP_STALE
            and _between(_t(now), s.morning_from, s.wake_end)
            and (st.morning_start is None or st.morning_start.date().isoformat() != today)):
        st.morning_start, st.coffee_at = now, None
    if not morning_active(inp, st):
        return
    assert st.morning_start is not None
    if st.coffee_at is None and st.coffee_rise is not None and st.coffee_rise >= st.morning_start - COFFEE_EARLY \
            and inp.coffee:
        st.coffee_at = now
    if st.coffee_at is not None:
        over = now >= st.coffee_at + timedelta(minutes=s.morning_fade_min + s.morning_hold_min)
    else:
        over = now >= _at(now, s.wake_end)
    if over or not inp.home:
        st.morning_over = today


def morning_level(s: Settings, inp: Inputs, st: EngineState) -> tuple[int, float, str]:
    """(brightness, transition, why) of the morning lights right now."""
    if st.coffee_at is None:
        return s.morning_brightness, 2.0, "morning: waiting for the coffee"
    end = st.coffee_at + timedelta(minutes=s.morning_fade_min)
    if inp.now >= end:
        return 100, 30.0, "morning: coffee, all lights up"
    p, sec = _fade(inp.now, st.coffee_at, end)
    return max(s.morning_brightness, round(100 * p)), sec, "morning: coffee, fading in"


def _bed_times(inp: Inputs, s: Settings, st: EngineState) -> tuple[datetime, datetime] | None:
    """The bedtime fade (start, bedtime) this night belongs to, while it is between the fade start and the morning
    (dull_start, or earlier once this morning has started)."""
    if not inp.routine:
        return None
    t = _t(inp.now)
    if not _between(t, s.routine_bed_fade_from, s.dull_start):
        return None
    if t < s.routine_bed_fade_from and st.morning_start is not None and st.morning_start.date() == inp.now.date():
        return None
    day = inp.now if t >= s.routine_bed_fade_from else inp.now - timedelta(days=1)
    start, bed = _at(day, s.routine_bed_fade_from), _at(day, s.routine_bedtime)
    return start, bed if bed >= start else bed + timedelta(days=1)


def bedtime_window(inp: Inputs, s: Settings, mode: Mode, st: EngineState) -> bool:
    """The bedtime routine is in charge (people taking over a room are asked how long)."""
    return _bed_times(inp, s, st) is not None and mode not in (Mode.AWAY, Mode.SLEEP, Mode.WAKE)


DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


FADE_STEPS = 20


def _fade(now: datetime, a: datetime, b: datetime) -> tuple[float, float]:
    """A fade from a to b in FADE_STEPS steps: (progress 0..1 at the end of the current step, seconds per step).
    Each step is sent once with the step length as its transition, so the light moves evenly without a command per tick."""
    if b <= a:
        return 1.0, 0.0
    p = min(max((now - a) / (b - a), 0.0), 1.0)
    return min(1.0, (int(p * FADE_STEPS) + 1) / FADE_STEPS), (b - a).total_seconds() / FADE_STEPS


def dark_season(inp: Inputs, s: Settings) -> bool:
    """The darker time of the year: today has less daylight than dark_season_daylight_h."""
    return inp.daylight_h is not None and inp.daylight_h < s.dark_season_daylight_h


def _asleep(rooms: tuple[RoomConfig, ...], s: Settings, inp: Inputs, st: EngineState) -> bool:
    """The Focus counts as sleep: it is on and (with sleep_quiet_min) the flat has been quiet long enough."""
    if not inp.focus:
        if st.asleep and st.sleep_start is not None:
            if inp.now - st.sleep_start >= SLEEP_REAL:
                st.sleep_kept = True  # a real night: getting up briefly does not move the onset
            elif not st.sleep_kept:
                st.sleep_start = None  # a short Focus (a nap, a mistake) is not the night
        st.quiet_since, st.asleep = None, False
        return False
    if st.asleep:
        return True
    if s.sleep_quiet_min is None:
        _fell_asleep(st, inp.now, inp.now)
        return True
    busy = inp.beamer or any(
        inp.sensors.get(e) is True
        for r in rooms for e in (r.motion_sensor if r.kind is RoomKind.PASSAGE else None,
                                 r.presence_sensor if r.kind is RoomKind.DESK else None) if e)
    if busy:
        st.quiet_since = None
    else:
        st.quiet_since = st.quiet_since or inp.now
        if inp.now - st.quiet_since >= timedelta(minutes=s.sleep_quiet_min):
            _fell_asleep(st, st.quiet_since, inp.now)
    return st.asleep


def _fell_asleep(st: EngineState, onset: datetime, now: datetime) -> None:
    st.asleep = True
    t = onset.time()
    if not (t >= SLEEP_NIGHT_FROM or t < SLEEP_NIGHT_UNTIL):
        return
    if st.sleep_start is not None and st.sleep_kept and now - st.sleep_start <= SLEEP_STALE:
        return  # back to sleep after getting up in the night
    st.sleep_start, st.sleep_kept = onset, False


def _desk_day(s: Settings, inp: Inputs) -> bool:
    return DAY_NAMES[inp.now.weekday()] in s.desk_days


def flat_mode(rooms: tuple[RoomConfig, ...], s: Settings, inp: Inputs, st: EngineState) -> Mode:
    now, t = inp.now, _t(inp.now)
    asleep = _asleep(rooms, s, inp, st)
    _update_morning(s, inp, st)
    if inp.home:
        st.away_since = st.someone_home_until = None
    else:
        st.away_since = st.away_since or now
        someone = st.someone_home_until is not None and now < st.someone_home_until
        if now - st.away_since >= timedelta(minutes=s.away_delay_min) and not someone:
            return Mode.AWAY
    if morning_active(inp, st):
        return Mode.WAKE
    # With the sleep routine on, a Sleep Focus during the bedtime fade lets the fade run to its end: sleep (all
    # off at once) only from bedtime on. The phone's Sleep Focus starting at the fade's start would cut it short.
    bt = _bed_times(inp, s, st)
    fading = bt is not None and bt[0] <= now < bt[1]
    night = st.sleep_start is not None and now - st.sleep_start < SLEEP_STALE
    if asleep and (t >= s.sleep_from or (night and t < s.wake_end)) and not fading:
        return Mode.SLEEP
    if inp.beamer:
        return Mode.BEAMER
    # after this morning's coffee the day has started, also before dull_start
    up = st.morning_start is not None and st.morning_start.date() == now.date()
    if t >= s.wind_down_start or (t < s.dull_start and not up):
        return Mode.WIND_DOWN
    if t.hour >= 12 and inp.sun_elevation is not None and inp.sun_elevation < s.evening_sun:
        return Mode.EVENING
    if dark_season(inp, s):
        return Mode.DULL
    return Mode.DAY


# --------------------------------------------------------------------------- rooms
# (desk occupancy is updated inside _desk; mode and desk-away use the previous tick, which is fine)


def _desk_away(c_rooms: tuple[RoomConfig, ...], s: Settings, inp: Inputs, st: EngineState, mode: Mode) -> bool:
    if mode not in (Mode.DAY, Mode.DULL) or not inp.home:
        return False
    if not _between(_t(inp.now), s.desk_away_from, s.desk_away_until):
        return False
    desk = next((r for r in c_rooms if r.kind is RoomKind.DESK), None)
    if desk is None:
        return False
    rs = st.rooms.get(desk.room_id)
    return (rs is not None and not rs.occupied and rs.empty_since is not None
            and inp.now - rs.empty_since >= timedelta(minutes=s.desk_away_delay_min))


def _desk_settled(c_rooms: tuple[RoomConfig, ...], s: Settings, inp: Inputs, st: EngineState, mode: Mode) -> bool:
    """At the desk for a while: the rest of the flat is not needed."""
    # daytime only: in the evening either everyone is out or everyone is home, so the flat stays lit
    if s.desk_settled_min is None or mode not in (Mode.DAY, Mode.DULL):
        return False
    if inp.others_home:  # the rest of the flat is someone else's too
        return False
    if not _desk_day(s, inp):
        return False
    if (s.desk_settled_from is not None or s.desk_settled_until is not None) and not _between(
            _t(inp.now), s.desk_settled_from or time(0, 0), s.desk_settled_until or time(23, 59, 59)):
        return False
    desk = next((r for r in c_rooms if r.kind is RoomKind.DESK), None)
    rs = st.rooms.get(desk.room_id) if desk is not None else None
    if rs is None:
        return False
    if rs.occupied:
        return rs.occupied_since is not None and inp.now - rs.occupied_since >= timedelta(minutes=s.desk_settled_min)
    # a short trip away from the desk does not bring the flat back at once
    return rs.settled and rs.empty_since is not None and inp.now - rs.empty_since < timedelta(seconds=s.desk_empty_s)


def _active_triggers(ctx: Context) -> set[Trigger]:
    s, mode, now = ctx.s, ctx.mode, ctx.inp.now
    active: set[Trigger] = set()
    if mode is Mode.DULL:
        active.add(Trigger.DULL)
    if mode is Mode.EVENING:
        active.add(Trigger.EVENING)
    if ctx.desk_away:
        active.add(Trigger.DESK_AWAY)
    if mode is Mode.BEAMER and _t(now) >= s.beamer_bedtime:
        active.add(Trigger.BEAMER_BEDTIME)
    return active


def _ambient(ctx: Context, room: RoomConfig, rs: RoomState) -> dict[str, Target]:
    s, mode, now = ctx.s, ctx.mode, ctx.inp.now
    out: dict[str, Target] = {}
    active = _active_triggers(ctx)
    for lc in room.lights:
        k = ctx.kelvin if lc.follow_curve else None
        if mode in (Mode.AWAY, Mode.SLEEP):
            out[lc.entity_id] = Target("off", None, mode.value)
            continue
        if lc.off_at is not None and _between(_t(now), lc.off_at, time(12, 0)):
            out[lc.entity_id] = Target("off", None, f"off after {lc.off_at:%H:%M}")
            continue
        if mode is Mode.BEAMER and lc.beamer_off:
            out[lc.entity_id] = Target("off", None, "beamer")
            continue
        if ctx.settled:
            out[lc.entity_id] = (Target("off", Look(False, transition=s.desk_settled_fade_s), "settled at the desk")
                                 if lc.entity_id in rs.auto_on else Target("adjust", None, "settled at the desk"))
            continue
        hit = sorted(t.value for t in active & lc.on_in)
        if hit:
            trig = hit[0]
            if trig == Trigger.BEAMER_BEDTIME:
                look = Look(True, s.beamer_bedtime_brightness, ctx.cs.night_kelvin if lc.follow_curve else None)
            elif trig == Trigger.EVENING:
                b = s.evening_late_brightness if _t(now) >= s.evening_dim_after else 100
                look = Look(True, min(b, ctx.cap), k)
            else:
                look = Look(True, min(100, ctx.cap), k)
            out[lc.entity_id] = Target("on", look, trig)
            continue
        if lc.entity_id in rs.auto_on and mode is Mode.DAY and Trigger.DESK_AWAY in lc.on_in:
            out[lc.entity_id] = Target("off", None, "back at the desk / bright again")
            continue
        out[lc.entity_id] = Target("adjust", None, mode.value)
    return out


def _bedroom(ctx: Context, room: RoomConfig, rs: RoomState) -> dict[str, Target]:
    """Off while asleep or away; the morning layer switches it on (see _morning_layer); otherwise only adjusted."""
    out: dict[str, Target] = {}
    for lc in room.lights:
        if ctx.mode in (Mode.AWAY, Mode.SLEEP):
            out[lc.entity_id] = Target("off", None, ctx.mode.value)
        else:
            out[lc.entity_id] = Target("adjust", None, ctx.mode.value)
    return out


def _house_brightness(ctx: Context) -> int | None:
    best = None
    for room in ctx.rooms:
        if room.kind not in (RoomKind.AMBIENT, RoomKind.BEDROOM):
            continue
        for lc in room.lights:
            ls = ctx.inp.lights.get(lc.entity_id)
            if ls and ls.on and ls.dimmable and ls.brightness is not None:
                best = max(best or 0, ls.brightness)
    return best


def _passage(ctx: Context, room: RoomConfig, rs: RoomState) -> dict[str, Target]:
    s, inp, now = ctx.s, ctx.inp, ctx.inp.now
    t = _t(now)
    motion = bool(inp.sensors.get(room.motion_sensor)) if room.motion_sensor else False
    lux = inp.sensors.get(room.lux_sensor) if room.lux_sensor else None
    if motion:
        rs.last_motion = now
    # in wake mode someone is up: the small-hours block and the nightlight end early
    waking = ctx.mode is Mode.WAKE
    blocked = (_between(t, time(0, 0), s.night_end) and not waking) or (inp.focus and t >= s.focus_block_after)
    night = _between(t, s.night_start, s.night_end) and not waking
    out: dict[str, Target] = {}
    any_on = any(inp.lights.get(lc.entity_id, LightState()).on for lc in room.lights)
    active = _active_triggers(ctx)
    for lc in room.lights:
        ls = inp.lights.get(lc.entity_id, LightState(available=False))
        hit = sorted(t.value for t in active & lc.on_in)
        if ctx.mode is Mode.AWAY or (ctx.mode is Mode.SLEEP and not motion):
            out[lc.entity_id] = Target("off", None, ctx.mode.value)
        elif hit and ctx.settled and ls.on and not motion and lc.entity_id in rs.held_on:
            out[lc.entity_id] = Target("off", Look(False, transition=s.desk_settled_fade_s), "settled at the desk")
        elif hit and not blocked and not ctx.settled:
            rs.auto_on.discard(lc.entity_id)  # held on by the mode, not by motion: no motion timeout
            look = Look(True, min(_house_brightness(ctx) or 100, ctx.cap), ctx.kelvin if lc.follow_curve else None)
            out[lc.entity_id] = Target("on", look, hit[0])
            rs.held_on.add(lc.entity_id)
        elif motion and not any_on and not blocked and (lux is None or lux < s.passage_lux):
            if night:
                look = Look(True, s.nightlight_brightness, s.nightlight_kelvin)
            else:
                look = Look(True, _house_brightness(ctx) or s.passage_dim_level, ctx.kelvin if lc.follow_curve else None)
            out[lc.entity_id] = Target("on", look, "motion")
        elif ls.on and lc.entity_id in rs.auto_on and not motion and rs.last_motion is not None \
                and now - rs.last_motion >= timedelta(minutes=s.passage_off_delay_min):
            out[lc.entity_id] = Target("off", None, "no motion")
        elif lc.entity_id in rs.auto_on:
            out[lc.entity_id] = Target("hold", None, "motion light on")
        else:
            out[lc.entity_id] = Target("adjust", None, ctx.mode.value)
    return out


def _desk(ctx: Context, room: RoomConfig, rs: RoomState) -> dict[str, Target]:
    s, inp, now = ctx.s, ctx.inp, ctx.inp.now
    t = _t(now)
    raw = inp.sensors.get(room.presence_sensor) if room.presence_sensor else False
    if raw is None:
        # Unknown is not empty: while Home Assistant starts the sensor is unavailable for a moment, and taking that as
        # "left" would restart the time at the desk (and undo the settled fade). Keep what it was, for a while.
        rs.presence_unknown_since = rs.presence_unknown_since or now
        present = rs.occupied and now - rs.presence_unknown_since < PRESENCE_UNKNOWN_HOLD
    else:
        rs.presence_unknown_since = None
        present = bool(raw)
    active = bool(room.activity_sensor and inp.sensors.get(room.activity_sensor) is True)
    if active and not rs.activity_prev and not present:
        # input on the computer after a pause: that is a person sitting down, before the presence sensor notices
        rs.activity_until = now + timedelta(seconds=s.desk_activity_hold_s)
        rs.by_activity = not rs.occupied
    rs.activity_prev = active
    occupied = present or (rs.activity_until is not None and now < rs.activity_until)
    lux = inp.sensors.get(room.lux_sensor) if room.lux_sensor else None
    states = {lc.entity_id: inp.lights.get(lc.entity_id, LightState(available=False)) for lc in room.lights}
    dimmables = [lc for lc in room.lights if states[lc.entity_id].dimmable]
    out: dict[str, Target] = {}

    if occupied and not rs.occupied:
        rs.occupied, rs.occupied_since = True, now
        if rs.empty_since is not None and rs.stored:
            # back during or after the fade: ramp up from where the lights are now
            rs.ramp_from = {e: (states[e].brightness or 0) if states[e].on else 0 for e in rs.stored}
        rs.empty_since = None
    elif not occupied and rs.occupied:
        rs.occupied, rs.empty_since, rs.ramp_from = False, now, {}
        rs.by_activity = False
    elif rs.empty_since is None and not occupied and rs.occupied_since is None:
        rs.empty_since = now  # first tick after start

    if ctx.mode in (Mode.AWAY, Mode.SLEEP):
        return {lc.entity_id: Target("off", None, ctx.mode.value) for lc in room.lights}

    if not _desk_day(s, inp) or ((s.desk_from is not None or s.desk_until is not None) and not _between(
            t, s.desk_from or time(0, 0), s.desk_until or time(23, 59, 59))):
        rs.stored, rs.ramp_from = {}, {}
        for lc in room.lights:
            e = lc.entity_id
            if lc.evening_light and ctx.mode is Mode.EVENING:
                out[e] = Target("on", Look(True), "evening light")
            elif lc.evening_light:
                out[e] = Target("adjust", None, "desk hours over")  # presence never switches it off; bedtime does
            elif lc.self_managed:
                # it has its own schedule: never switched on here, and only switched off behind an empty desk
                gone = (now - rs.empty_since).total_seconds() if rs.empty_since else 0
                out[e] = (Target("off", None, "desk empty") if not occupied and gone >= s.desk_empty_s + s.desk_fade_s
                          else Target("adjust", None, "desk hours over"))
            elif e in rs.auto_on:
                out[e] = Target("off", None, "desk hours over")
            else:
                out[e] = Target("adjust", None, "desk hours over")
        return out

    blocked = (_between(t, time(0, 0), s.night_end) or (inp.focus and t >= s.focus_block_after)
               or ctx.mode is Mode.BEAMER)
    if occupied:
        any_on = any(st.on for st in states.values())
        dark = lux is None or lux < s.desk_lux
        if not any_on and (blocked or not dark) and not rs.ramp_from:
            return {lc.entity_id: Target("adjust", None, "desk: bright enough" if not blocked else "desk: blocked")
                    for lc in room.lights}
        since = (now - rs.occupied_since).total_seconds() if rs.occupied_since else 1e9
        ramping = bool(rs.ramp_from)
        quick = s.desk_ramp_s <= FAST_TICK  # straight back to the level, with the ramp length as the transition
        p_ramp = 1.0 if quick else min(since / s.desk_ramp_s, 1.0)
        certain = active or rs.by_activity  # someone uses the computer: no on delay (the delay is against the cats)
        for lc in room.lights:
            e = lc.entity_id
            if states[e].dimmable:
                goal = rs.stored.get(e, 100) if rs.stored else 100
                if ramping:
                    b0 = rs.ramp_from.get(e, 0)
                    if blocked and b0 == 0:
                        out[e] = Target("adjust", None, "desk ramp: off light stays off at night")
                        continue
                    out[e] = Target("set", Look(True, max(1, round(b0 + (goal - b0) * p_ramp * p_ramp)), None,
                                              max(1, s.desk_ramp_s) if quick else FAST_TICK / 3), "desk ramp")
                    ctx.fast = ctx.fast or not quick
                else:
                    out[e] = Target("on", Look(True, goal, ctx.kelvin if lc.follow_curve else None), "at the desk")
            else:
                if ramping and p_ramp < 1:
                    out[e] = Target("adjust", None, "desk ramp")
                elif since >= lc.on_delay_s or certain:
                    out[e] = Target("on", Look(True), "at the desk")
                else:
                    out[e] = Target("adjust", None, f"on after {lc.on_delay_s}s")
                    ctx.fast = True
        if ramping and p_ramp >= 1:
            rs.ramp_from, rs.stored = {}, {}
        return out

    # empty
    gone = (now - rs.empty_since).total_seconds() if rs.empty_since else 0
    if gone < s.desk_empty_s:
        ctx.fast = ctx.fast or any(st.on for st in states.values())
        return {lc.entity_id: Target("adjust", None, "desk just left") for lc in room.lights}
    total = s.desk_empty_s + s.desk_fade_s
    if gone >= total:
        # the fade is over: forget it, so coming back later is an ordinary arrival (night/beamer blocks, lux check)
        rs.stored = {}
        return {lc.entity_id: Target("off", None, "desk empty") for lc in room.lights}
    if not rs.stored:
        rs.stored = {lc.entity_id: (states[lc.entity_id].brightness or 100) if (states[lc.entity_id].brightness or 0) >= 5 else 100
                     for lc in dimmables if states[lc.entity_id].on}
    for lc in room.lights:
        e = lc.entity_id
        if states[e].dimmable:
            if e in rs.stored:
                p = gone / (total + 30)
                out[e] = Target("set", Look(True, max(1, round(rs.stored[e] * (1 - p) ** 2)), None, FAST_TICK), "desk fade")
                ctx.fast = True
            else:
                out[e] = Target("adjust", None, "desk fade")
        else:
            out[e] = Target("off", None, "desk fade") if gone >= 90 else Target("adjust", None, "desk fade")
    return out


# --------------------------------------------------------------------------- sleep routine


def _morning_layer(ctx: Context, room: RoomConfig, rs: RoomState, tgs: dict[str, Target]) -> set[str]:
    """The morning: every light except the desk at morning_brightness until the coffee, then up to 100 %.

    When the day takes over, the lights the morning switched on that the day does not want go off."""
    if room.kind is RoomKind.DESK:
        return set()
    st, now = ctx.st, ctx.inp.now
    forced: set[str] = set()
    if ctx.mode is Mode.WAKE:
        b, sec, why = morning_level(ctx.s, ctx.inp, st)
        for lc in room.lights:
            e = lc.entity_id
            ls = ctx.inp.lights.get(e, LightState(available=False))
            if lc.self_managed or not ls.available or rs.scene_since is not None:
                continue
            if lc.off_at is not None and _between(_t(now), lc.off_at, time(12, 0)):
                continue
            tgs[e] = Target("set", Look(True, b, ctx.kelvin if lc.follow_curve else None, sec), why)
            st.morning_lit.add(e)
            forced.add(e)
        if st.coffee_at is not None and b < 100:
            ctx.fast = True
        return forced
    for lc in room.lights:
        e = lc.entity_id
        if e not in st.morning_lit:
            continue
        tg, ls = tgs.get(e), ctx.inp.lights.get(e, LightState(available=False))
        if not ls.on or rs.scene_since is not None or (tg is not None and tg.kind == "on"):
            st.morning_lit.discard(e)  # off already, a scene took it, or the day wants it on: it simply stays
            continue
        tgs[e] = Target("off", Look(False, transition=30), "morning over: the day takes over")
        forced.add(e)
    return forced


def _bedtime_layer(ctx: Context, room: RoomConfig, rs: RoomState, tgs: dict[str, Target]) -> set[str]:
    """From routine_bed_fade_from every light that is on fades out, off by routine_bedtime; then nothing comes on.

    A light that joins later (switched on by a scene, or its room rejoins after a hand-off) fades from where it is over
    at least routine_resume_fade_min. Motion lights in passage rooms keep working (nightlight)."""
    bt = _bed_times(ctx.inp, ctx.s, ctx.st)
    if bt is None or ctx.mode in (Mode.AWAY, Mode.SLEEP, Mode.WAKE):
        return set()
    _start, bed = bt
    s, st, now = ctx.s, ctx.st, ctx.inp.now
    forced: set[str] = set()
    for lc in room.lights:
        e = lc.entity_id
        tg, ls = tgs.get(e), ctx.inp.lights.get(e, LightState(available=False))
        if lc.self_managed or not ls.available:
            continue
        motion_light = room.kind is RoomKind.PASSAGE and (e in rs.auto_on or (tg is not None and tg.reason == "motion"))
        if motion_light:
            continue
        if not ls.on:
            st.bed_fade.pop(e, None)
            if now >= bed and tg is not None and tg.kind in ("on", "set"):
                tgs[e] = Target("adjust", None, "bedtime: stays off")
                forced.add(e)
            continue
        level = ls.brightness if ls.dimmable and ls.brightness is not None else 100
        f = st.bed_fade.get(e)
        if f is None or level > f[4] + 8:  # new, or someone made it brighter: fade from here
            k0 = ls.kelvin if lc.follow_curve and ls.color_temp else None
            f = (level, k0, now, max(bed, now + timedelta(minutes=s.routine_resume_fade_min)), level)
        b0, k0, t0, end, _last = f
        p, sec = _fade(now, t0, end)
        b = round(b0 * (1 - p) ** s.routine_bed_exponent)
        forced.add(e)
        if p >= 1 or (not ls.dimmable and now >= end):
            tgs[e] = Target("off", Look(False, transition=max(sec, 30)), "bedtime")
            st.bed_fade[e] = (b0, k0, t0, end, 0)
            continue
        if not ls.dimmable:
            tgs[e] = Target("adjust", None, f"bedtime: off at {end:%H:%M}")
            st.bed_fade[e] = f
            continue
        b = min(max(1, b), level)
        kv = round((k0 + (ctx.cs.night_kelvin - k0) * p) / 100) * 100 if k0 is not None else None
        tgs[e] = Target("set", Look(True, b, kv, sec), f"bedtime fade (off at {end:%H:%M})")
        st.bed_fade[e] = (b0, k0, t0, end, b)
    return forced


# --------------------------------------------------------------------------- planning


def _near(a: int | None, b: int | None, tol: int) -> bool:
    return a is None or b is None or abs(a - b) <= tol


def _floor(b: int | None, s: Settings) -> int | None:
    return max(b, s.min_brightness) if b is not None and b > 0 else b


def _plan_light(ctx: Context, room: RoomConfig, lc: LightConfig, tg: Target, soft: bool) -> Look | None:
    """Turn a target into the look to send, or None if nothing needs to change."""
    ls = ctx.inp.lights.get(lc.entity_id)
    if ls is None or not ls.available:
        return None
    s = ctx.s
    if tg.kind == "off":
        return Look(False, transition=tg.look.transition if tg.look is not None and tg.look.transition else 3) if ls.on else None
    if tg.kind == "on" and not ls.on:
        if soft:
            return None
        lk = tg.look or Look(True)
        b = _floor(lk.brightness, s) if ls.dimmable else None
        kv = _clamp_k(lk.kelvin, ls) if ls.color_temp else None
        return Look(True, b, kv, lk.transition if lk.transition is not None else 2)
    if tg.kind == "set":
        lk = tg.look
        assert lk is not None
        b = _floor(lk.brightness, s) if ls.dimmable else None
        if ls.on and _near(ls.brightness, b, 0) and (lk.kelvin is None or _near(ls.kelvin, lk.kelvin, 50)):
            return None
        return Look(True, b, _clamp_k(lk.kelvin, ls) if ls.color_temp else None, lk.transition)
    if tg.kind == "hold" or not ls.on:
        return None
    # adjust (also "on" for a light that is already on)
    desk = room.kind is RoomKind.DESK
    if desk and not lc.follow_curve:
        return None
    b, kv = ls.brightness, ls.kelvin
    if ls.dimmable and b is not None and not desk:  # desk brightness belongs to presence (ramp/fade), only its colour follows
        if ctx.mode is Mode.WIND_DOWN:
            b = min(b, ctx.cap)
        elif ctx.mode is Mode.BEAMER:
            b = min(b, beamer_cap(ctx.inp.now, ctx.cs))
    if lc.follow_curve and ls.color_temp and kv is not None:
        target_k = _clamp_k(ctx.kelvin, ls)
        on_curve = _near(kv, ctx.prev_kelvin, 160) or _near(kv, ctx.kelvin, 160)
        late = _between(_t(ctx.inp.now), time(21, 0), time(5, 0))
        rs = ctx.st.rooms.get(room.room_id)
        ours = rs is not None and lc.entity_id in rs.auto_on and rs.scene_since is None  # ours and no scene: always the curve
        if on_curve or ours or (late and kv > target_k):
            kv = target_k
    changed_b = b is not None and ls.brightness is not None and b < ls.brightness - s.brightness_tolerance
    changed_k = kv is not None and ls.kelvin is not None and abs(kv - ls.kelvin) > s.kelvin_tolerance
    if not (changed_b or changed_k):
        return None
    return Look(True, b if changed_b else None, kv if changed_k else None, 300 if changed_b else 60)


def _clamp_k(k: int | None, ls: LightState) -> int | None:
    if k is None:
        return None
    return max(ls.min_kelvin, min(ls.max_kelvin, k))


ADOPT_WAIT = timedelta(minutes=10)


def _adopt(ctx: Context) -> None:
    """After a start: a light that is on and that the mode wants on counts as switched on by us, so the settle fade and
    the passage hold can take it back (instead of only dimming it). Lights that come up a little after the start (still
    unavailable at the first tick) are adopted when they appear, for up to ADOPT_WAIT."""
    st, now = ctx.st, ctx.inp.now
    first = st.adopt
    if first:
        st.adopt, st.adopt_until = False, now + ADOPT_WAIT
        st.adopt_pending = set()
    elif not st.adopt_pending or st.adopt_until is None or now > st.adopt_until:
        st.adopt_pending = set()
        return
    active = _active_triggers(ctx)
    for r in ctx.rooms:
        rs = st.rooms[r.room_id]
        for lc in r.lights:
            e = lc.entity_id
            if not first and e not in st.adopt_pending:
                continue
            ls = ctx.inp.lights.get(e)
            if ls is None or not ls.available:
                if first:
                    st.adopt_pending.add(e)
                continue
            st.adopt_pending.discard(e)
            if lc.self_managed or not ls.on:
                continue
            wanted = bool(active & lc.on_in)
            if not st.adopt_hint.get(e, wanted):
                continue  # the journal says a person switched it on last
            if r.kind is RoomKind.AMBIENT:
                rs.auto_on.add(e)
            elif r.kind is RoomKind.PASSAGE and wanted:
                rs.held_on.add(e)
            elif r.kind is RoomKind.PASSAGE:
                rs.auto_on.add(e)  # a motion light again: it goes off after the usual time without motion
                rs.last_motion = rs.last_motion or now


def step(rooms: tuple[RoomConfig, ...], s: Settings, cs: CurveSettings, inp: Inputs, st: EngineState) -> Result:
    now = inp.now
    for r in rooms:
        st.rooms.setdefault(r.room_id, RoomState())

    # the tracked person is away, but someone switches lights, or the entrance sees motion while that
    # is going on: someone else is home (there is no presence input for them)
    by_light = {lc.entity_id: r for r in rooms for lc in r.lights}
    if not inp.home:
        hold = timedelta(hours=s.someone_home_h)
        if any(inp.lights.get(e, LightState()).on for e in inp.foreign_changes if e in by_light):
            st.someone_home_until = now + hold
        elif st.someone_home_until is not None and now < st.someone_home_until and any(
                inp.sensors.get(r.motion_sensor) for r in rooms if r.kind is RoomKind.PASSAGE and r.motion_sensor):
            st.someone_home_until = now + hold

    mode = flat_mode(rooms, s, inp, st)
    if st.mode_since is None:  # first tick after a start
        st.mode, st.mode_since = mode, now
    elif mode is not st.mode:
        st.mode, st.mode_since = mode, now
        for rs in st.rooms.values():
            rs.manual_since = rs.scene_since = rs.manual_hold_min = None
    if _bed_times(inp, s, st) is None:
        st.bed_fade.clear()
    if st.coffee_at == now:  # the coffee machine just woke up: everything comes up, also lights switched off by hand
        for rs in st.rooms.values():
            rs.manual_since = rs.manual_hold_min = None
    ask_window = bedtime_window(inp, s, mode, st)
    ask: set[str] = set()

    # foreign changes: scene -> stays automatic, anything else -> room hands off
    self_managed = {lc.entity_id for r in rooms for lc in r.lights if lc.self_managed}
    for e in inp.foreign_changes:
        r = by_light.get(e)
        if r is None or e in self_managed:
            continue
        rs = st.rooms[r.room_id]
        rs.auto_on.discard(e)
        st.morning_lit.discard(e)
        if e in inp.scene_changes:
            rs.scene_since = now
            if inp.lights.get(e, LightState()).on:
                rs.auto_on.add(e)  # a scene is the new automatic base: once it ends, the light is ours to switch off
        else:
            rs.manual_since, rs.manual_hold_min = now, None
            if ask_window and inp.lights.get(e, LightState()).on:
                ask.add(r.room_id)  # the bedtime routine: ask how long to leave it
    for r in rooms:
        rs = st.rooms[r.room_id]
        for lc in r.lights:
            ls = inp.lights.get(lc.entity_id)
            if ls is not None and ls.available and not ls.on:
                rs.auto_on.discard(lc.entity_id)
                rs.held_on.discard(lc.entity_id)

    kv = kelvin(now, inp.sun_elevation, cs)
    # the previous tick's curve value (in the afternoon the curve follows the sun, so recomputing it for a minute ago
    # with today's elevation gives the current value and a light that missed a small step would never catch up)
    prev = st.curve_kelvin if st.curve_kelvin is not None else kelvin(now - timedelta(minutes=1), inp.sun_elevation, cs)
    st.curve_kelvin = kv
    cap = brightness_cap(now, cs)
    ctx = Context(rooms, s, cs, inp, st, mode, kv, cap, prev, _desk_away(rooms, s, inp, st, mode))
    if st.adopt or st.adopt_pending:
        _adopt(ctx)
    ctx.settled = _desk_settled(rooms, s, inp, st, mode)
    for r in rooms:
        if r.kind is RoomKind.DESK:
            st.rooms[r.room_id].settled = ctx.settled

    commands: list[Command] = []
    targets: dict[str, tuple[Look | None, str]] = {}
    for r in rooms:
        rs = st.rooms[r.room_id]
        fn = {RoomKind.AMBIENT: _ambient, RoomKind.BEDROOM: _bedroom,
              RoomKind.PASSAGE: _passage, RoomKind.DESK: _desk}[r.kind]
        tgs = fn(ctx, r, rs)
        hard = soft = False
        if rs.manual_since is not None:
            hold = timedelta(minutes=rs.manual_hold_min) if rs.manual_hold_min else timedelta(hours=s.manual_max_h)
            if now - rs.manual_since < hold:
                hard = True
            elif rs.manual_hold_min:
                rs.manual_since = rs.manual_hold_min = None  # a short hand-off chosen on the phone: the room rejoins fully
            else:
                soft = True
        forced: set[str] = set()
        if not hard:
            forced = _morning_layer(ctx, r, rs, tgs) | _bedtime_layer(ctx, r, rs, tgs)
        scene = rs.scene_since is not None
        for lc in r.lights:
            tg = tgs.get(lc.entity_id)
            if tg is None or hard:
                targets[lc.entity_id] = (None, "manual" if hard else "-")
                continue
            if scene and tg.kind in ("on", "off") and lc.entity_id not in forced:
                tg = Target("adjust", None, f"scene ({tg.reason})")
            look = _plan_light(ctx, r, lc, tg, soft)
            targets[lc.entity_id] = (tg.look, f"{tg.kind}: {tg.reason}")
            if r.kind is RoomKind.DESK and tg.kind == "on" and inp.lights.get(lc.entity_id, LightState()).on \
                    and not lc.self_managed:
                rs.auto_on.add(lc.entity_id)  # a desk light that presence wants on is ours, whoever pressed the switch
            if look is None:
                continue
            commands.append(Command(lc.entity_id, look, f"{mode.value}/{r.room_id}: {tg.kind} ({tg.reason})",
                                    lc.companions if look.on else ()))
            if look.on and not inp.lights[lc.entity_id].on and tg.kind in ("on", "set"):
                rs.auto_on.add(lc.entity_id)

    return Result(mode, kv, cap, commands, targets, FAST_TICK if ctx.fast else SLOW_TICK,
                  {"settled": ctx.settled, "desk_away": ctx.desk_away, "routine": inp.routine}, sorted(ask))
