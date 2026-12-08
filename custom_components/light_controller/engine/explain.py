"""Plain-language explanations of what the engine decided and why. Pure functions, no Home Assistant imports.

mode_ladder() walks the same checks as flat_mode() in priority order and says for each one why it did or did not
apply; target_text() turns a light's target ("kind: reason") into a sentence; override_text() describes a change
a person or a scene made, and what the controller does about it.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from .engine import _at, _early, _t, _wake_times, predicted_wake, routine_morning
from .model import EngineState, Inputs, Look, Mode, RoomConfig, Settings

MODE_INFO: dict[str, tuple[str, str]] = {
    # mode: (title, what it does)
    "away": ("Away", "Nobody is home: every light is off."),
    "wake": ("Wake-up", "The bedroom light rises like a sunrise; the first motion in the hall switches on the morning lights."),
    "sleep": ("Sleep", "Asleep (Focus on and the flat quiet): everything is off, and motion or the desk switch nothing on."),
    "beamer": ("Projector", "The projector runs: some lights go off, the rest are only dimmed and never switched on."),
    "wind_down": ("Wind-down", "Late evening: lights get dimmer and warmer for bed. Nothing new is switched on."),
    "evening": ("Evening", "The sun is down: the evening lights come on, warm and dimmer as it gets later."),
    "dull": ("Dark season", "Daytime in the darker part of the year: the dark-season lights stay on through the day."),
    "day": ("Day", "Daytime in the brighter part of the year: lights the controller switched on go off; colours follow the curve."),
}
TRIGGER_TEXT = {
    "wake": "it's the morning and someone walked through the hall",
    "dull": "it's daytime in the dark season",
    "evening": "it's evening",
    "desk_away": "you left the desk, so the rest of the flat gets bright",
    "beamer_bedtime": "it's past bedtime while the projector runs (a gentle cue)",
}


def _hm(d: datetime | None) -> str:
    return d.strftime("%H:%M") if d else "?"


def _mins(td: timedelta) -> str:
    m = int(td.total_seconds() // 60)
    return f"{m} min" if m < 90 else f"{m // 60} h {m % 60:02d} min"


def mode_ladder(rooms: tuple[RoomConfig, ...], s: Settings, inp: Inputs, st: EngineState, mode: Mode,
                person: str = "You") -> list[dict]:
    """One row per mode in priority order: {mode, title, hit, text}. The first hit is the current mode."""
    now, t = inp.now, _t(inp.now)
    rows: list[dict] = []

    def row(m: Mode, hit: bool, text: str) -> None:
        rows.append({"mode": m.value, "title": MODE_INFO[m.value][0], "hit": hit, "text": text})

    # away
    if inp.home:
        row(Mode.AWAY, False, f"{person} is home.")
    else:
        since = st.away_since or now
        gone = now - since
        if st.someone_home_until and now < st.someone_home_until:
            row(Mode.AWAY, False, f"{person} is out, but someone used a light, so the flat counts as occupied "
                                  f"until {_hm(st.someone_home_until)}.")
        elif gone < timedelta(minutes=s.away_delay_min):
            row(Mode.AWAY, False, f"{person} left {_mins(gone)} ago. Away starts after {s.away_delay_min} min "
                                  f"(at {_hm(since + timedelta(minutes=s.away_delay_min))}).")
        else:
            row(Mode.AWAY, mode is Mode.AWAY, f"{person} has been out for {_mins(gone)}.")
    # wake
    wt, early = _wake_times(inp, s, st), _early(inp, s)
    pw = predicted_wake(inp, s, st)
    src = (f" (fell asleep {_hm(st.sleep_start)} + {s.wake_after_sleep_h:g} h)" if pw is not None and wt is not None and wt[2] == pw
           else " (from the sunrise helper: no sleep onset last night)" if s.wake_after_sleep_h is not None else "")
    rm = routine_morning(inp, s)
    if rm is not None:
        plan = (f"sleep routine: the bedroom fades in from {_hm(rm.start)}, every light is on at {_hm(rm.full)}, "
                f"the day takes over at {_hm(rm.day)}")
        if rm.start <= now < rm.day:
            row(Mode.WAKE, mode is Mode.WAKE, f"Wake-up runs ({plan}).")
        elif now < rm.start:
            row(Mode.WAKE, False, f"Wake-up starts at {_hm(rm.start)} ({plan}).")
        else:
            row(Mode.WAKE, False, f"Wake-up is over for today ({plan}).")
    elif early is not None:
        plan = (f"the sunrise is full at {_hm(early.full)}, the bedroom is dark again by {_hm(early.bed_off)}, and everything "
                f"fades out by {_hm(early.leave)}")
        if early.start <= now < _at(now, s.wake_end) and (now < early.leave or inp.focus):
            tail = " Since then the lights wait for Sleep Focus to end." if now >= early.leave else ""
            row(Mode.WAKE, mode is Mode.WAKE, f"Early morning: {plan}.{tail}")
        elif now < early.start:
            row(Mode.WAKE, False, f"The early morning starts at {_hm(early.start)} ({plan}).")
        else:
            row(Mode.WAKE, False, "The early morning is over: Sleep Focus is off.")
    elif wt is None:
        row(Mode.WAKE, False, "No wake-up time is set for today.")
    else:
        win, start, full = wt
        end = _at(now, s.wake_end)
        if win <= now < end and (now < full or inp.focus):
            row(Mode.WAKE, mode is Mode.WAKE, f"Wake-up runs: the sunrise starts {_hm(start)} and is full at {_hm(full)}{src}.")
        elif now < win:
            row(Mode.WAKE, False, f"Wake-up starts at {_hm(win)} (sunrise full at {_hm(full)}{src}).")
        else:
            row(Mode.WAKE, False, f"Wake-up is over for today (sunrise was full at {_hm(full)}).")
    # sleep
    wake_from = early.start if early is not None else wt[0] if wt is not None else None
    in_window = t >= s.sleep_from or (wake_from is not None and now < wake_from)
    if inp.focus and in_window and st.asleep:
        row(Mode.SLEEP, mode is Mode.SLEEP, "Focus is on and the flat is quiet: asleep.")
    elif inp.focus and in_window:
        q = f"quiet since {_hm(st.quiet_since)}" if st.quiet_since else "not quiet (motion, desk or projector)"
        row(Mode.SLEEP, False, f"Focus is on, but it only counts as sleep after {s.sleep_quiet_min:g} quiet minutes ({q}).")
    elif inp.focus:
        row(Mode.SLEEP, False, f"Sleep Focus is on, but before {s.sleep_from:%H:%M} it does not count as sleep.")
    else:
        row(Mode.SLEEP, False, "Sleep Focus is off.")
    # beamer
    row(Mode.BEAMER, inp.beamer and mode is Mode.BEAMER, "The projector is on." if inp.beamer else "The projector is off.")
    # wind-down
    late = t >= s.wind_down_start or (t < s.dull_start and not (early is not None and now >= early.start))
    row(Mode.WIND_DOWN, late and mode is Mode.WIND_DOWN,
        f"It's between {s.wind_down_start:%H:%M} and {s.dull_start:%H:%M}." if late
        else f"Wind-down starts at {s.wind_down_start:%H:%M}.")
    # evening
    sun = inp.sun_elevation
    sun_txt = f"{sun:.0f}°" if sun is not None else "unknown"
    if t.hour < 12:
        row(Mode.EVENING, False, f"Evening only starts after noon (the sun is at {sun_txt}).")
    elif sun is not None and sun < s.evening_sun:
        row(Mode.EVENING, mode is Mode.EVENING, f"The sun is at {sun_txt}, below {s.evening_sun:.0f}°.")
    else:
        row(Mode.EVENING, False, f"The sun is at {sun_txt}; evening starts when it drops below {s.evening_sun:.0f}°.")
    # dark season
    dl = inp.daylight_h
    dl_txt = f"{int(dl)} h {round(dl % 1 * 60):02d} min" if dl is not None else None
    if dl is None:
        row(Mode.DULL, False, "The home's location is unknown, so there is no dark season.")
    elif dl < s.dark_season_daylight_h:
        row(Mode.DULL, mode is Mode.DULL, f"Dark season: today has {dl_txt} of daylight, less than {s.dark_season_daylight_h:g} h.")
    else:
        row(Mode.DULL, False, f"Bright season: today has {dl_txt} of daylight (dark season below {s.dark_season_daylight_h:g} h).")
    row(Mode.DAY, mode is Mode.DAY, "None of the above applies.")
    # rows below the winner were never looked at
    seen = False
    for r in rows:
        r["checked"] = not seen
        seen = seen or r["hit"]
    return rows


def _look(look: Look | None) -> str:
    if look is None or not look.on:
        return ""
    bits = []
    if look.brightness is not None:
        bits.append(f"{look.brightness} %")
    if look.kelvin is not None:
        bits.append(f"{look.kelvin} K")
    return f" ({', '.join(bits)})" if bits else ""


def target_text(why: str, look: Look | None = None, on: bool | None = None) -> str:
    """'kind: reason' from Result.targets -> a sentence. `on` = the light's current state, when known."""
    if why in ("-", ""):
        return "Not managed right now."
    if why == "manual":
        return "Hands off: someone changed this room by hand."
    kind, _, reason = why.partition(": ")
    scene = reason.startswith("scene (")
    if scene:
        reason = reason[7:-1]
        return f"A scene set this room, so it is not switched on or off; it is only dimmed and warmed (it would be: {reason})."
    if kind == "adjust" and on is False:
        if reason == "desk hours over":
            return "Off: outside the desk hours, sitting down switches nothing on."
        if reason.startswith("desk"):
            return "Off: the desk is empty or bright enough." if reason != "desk: blocked" else \
                "Off: at night or in Sleep Focus the desk light is not switched on."
        if reason.startswith("on after"):
            return f"Off; switched on {reason[9:]} after you sit down."
        return "Off, and nothing in this mode switches it on."
    if kind == "adjust":
        base = {
            "desk: bright enough": "The desk is bright enough; nothing to switch.",
            "desk hours over": "Outside the desk hours: sitting down switches nothing on.",
            "settled at the desk": "You are settled at the desk: nothing is switched on here until you get up.",
            "desk: blocked": "At night or in Sleep Focus the desk light is not switched on.",
            "desk just left": "You just left the desk; it waits 30 s before fading.",
            "desk fade": "Fading out while the desk is empty.",
            "desk ramp": "Coming back up now that you're at the desk.",
        }.get(reason)
        if base:
            return base
        if reason.startswith("on after"):
            return f"Switched on {reason[9:]} after you sit down."
        return "Left on or off as it is; if it's on, colour and brightness follow the curve."
    if kind == "hold":
        return "Sunrise done: left as it is for a moment." if reason == "sunrise done" else "Kept on: the motion light is still running."
    if kind == "set":
        return {"sunrise ramp": "Sunrise: rising slowly to wake you.", "morning fade in": "Early morning: fading in.",
                "morning fade out": "Early morning: fading out again.", "desk fade": "Fading out while the desk is empty.",
                "desk ramp": "Coming back up now that you're at the desk."}.get(reason, f"Set to{_look(look)}: {reason}.")
    if kind == "off":
        return {
            "morning over": "Off again after the early morning, until Sleep Focus ends.",
            "desk hours over": "Off: the desk hours are over.",
            "settled at the desk": "Off: you have been at the desk for a while, so the rest of the flat fades out.",
            "away": "Off: nobody is home.", "sleep": "Off: Sleep Focus is on.", "beamer": "Off while the projector runs.",
            "no motion": "Off: no motion in the hall for a while.", "desk empty": "Off: the desk has been empty for 5 min.",
            "desk fade": "Off: the desk has been empty for a while.",
            "back at the desk / bright again": "Off again: you're back at the desk or it's bright again.",
        }.get(reason) or (f"Off for the night: it switches off at {reason[10:]} and stays off until noon."
                          if reason.startswith("off after") else f"Off ({reason}).")
    if kind == "on":
        if reason == "evening light":
            return "On as an evening light: the desk hours are over and it's evening."
        if reason == "morning":
            return f"On{_look(look)}: someone is up early."
        if reason in TRIGGER_TEXT:
            return f"On{_look(look)} because {TRIGGER_TEXT[reason]}."
        return {"motion": f"On{_look(look)}: motion in the hall and it's dark.",
                "at the desk": f"On{_look(look)}: you're at the desk and it's dark there."}.get(reason, f"On{_look(look)} ({reason}).")
    return why


def override_text(rec: dict, name: str, who: str | None = None) -> str:
    """A journal override record -> 'A scene switched off Kitchen. The controller wanted ...'."""
    actor = {"scene": f"The scene {rec['scene']}" if rec.get("scene") else "A scene",
             "automation": "Another automation"}.get(rec.get("kind"), who or "Someone")
    if rec.get("to") == "on":
        b = rec.get("brightness_to")
        what = f"switched on {name}" + (f" at {b} %" if b is not None and rec.get("brightness_from") is None else "")
        if rec.get("sim_on"):
            what = f"changed {name}"
    else:
        what = f"switched off {name}"
    wanted = rec.get("target") or "-"
    plan = {
        "on": "the controller wanted it on", "set": "the controller wanted it on",
        "off": "the controller wanted it off", "adjust": "the controller had no plan to switch it",
        "hold": "the motion light was running", "manual": "the room was already hands off",
    }.get(wanted, "the controller had no plan for it")
    then = ("The room now follows only dimming and warming until the mode changes." if rec.get("kind") == "scene"
            else "The room is hands off until the mode changes (at most 3 h).")
    return f"{actor} {what} ({plan}). {then}"
