"""Learn from what people do: every manual or scene change is a vote about the engine's targets.

Input: override records, one per change a person made, carrying what the engine wanted at that moment:
  time (aware datetime), light, kind ('human' | 'scene'), to ('on' | 'off'), sim_on (light was on before),
  mode, target ('on' | 'off' | 'adjust' | 'set' | 'hold' | 'manual' | '-'), and optional lux, brightness.

Output: suggestions with evidence. Nothing here changes settings by itself: the controller shows the
suggestions, and a person accepts them (or, later, they are applied once confidence is high enough).
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class Suggestion:
    key: str  # stable id, e.g. "drop:light.kitchen:dull"
    kind: str  # drop_trigger | add_trigger | earlier_off | brighter | dimmer
    light: str
    mode: str
    text: str
    votes: int
    against: int
    hours: list[int] = field(default_factory=list)
    days: int = 0
    trigger: str | None = None  # the on_in trigger accepting it would add/remove; None = only an observation
    evidence: list[dict] = field(default_factory=list)  # the changes it is based on: time, to, kind, user

    @property
    def confidence(self) -> float:
        return self.votes / max(1, self.votes + self.against)


def _hour_band(hours: list[int]) -> str:
    if not hours:
        return ""
    lo, hi = min(hours), max(hours)
    return f"{lo:02d}:00" if lo == hi else f"{lo:02d}–{hi + 1:02d}:00"


TRIGGERS = ("wake", "dull", "evening", "desk_away", "beamer_bedtime")
MODE_TRIGGER = {"wake": "wake", "dull": "dull", "evening": "evening"}  # modes a light can be switched on in


def _evidence(rs: list[dict]) -> list[dict]:
    return [{"time": r["time"].isoformat(timespec="minutes"), "to": r["to"], "kind": r["kind"], "user": r.get("user")}
            for r in sorted(rs, key=lambda r: r["time"])]


def _trigger_of(rs: list[dict], mode: str) -> str | None:
    """The trigger that made the engine switch the light on: from the target's reason ('on: dull'), else the mode."""
    for r in rs:
        reason = str(r.get("why") or "").partition(": ")[2]
        if reason in TRIGGERS:
            return reason
    return MODE_TRIGGER.get(mode)


def suggest(records: list[dict], *, min_votes: int = 3, min_days: int = 2, min_confidence: float = 0.6) -> list[Suggestion]:
    """Find targets people keep undoing (switched on by the engine, then off by a person) and lights people keep
    switching on themselves in a mode where the engine leaves them off."""
    rejected: dict[tuple[str, str], list[dict]] = defaultdict(list)
    accepted: dict[tuple[str, str], int] = defaultdict(int)
    missing: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in records:
        if r["kind"] not in ("human", "scene"):
            continue
        key = (r["light"], r["mode"])
        engine_wanted_on = r["target"] in ("on", "set")
        if r["to"] == "off" and r["sim_on"] and engine_wanted_on:
            rejected[key].append(r)
        elif r["to"] == "on" and not r["sim_on"] and r["target"] in ("adjust", "off", "-"):
            missing[key].append(r)
        elif r["to"] == "on" and engine_wanted_on:
            accepted[key] += 1
    out: list[Suggestion] = []
    for (light, mode), rs in rejected.items():
        days = len({r["time"].date() for r in rs})
        s = Suggestion(f"drop:{light}:{mode}", "drop_trigger", light, mode, "", len(rs), accepted[(light, mode)],
                       sorted({r["time"].hour for r in rs}), days, _trigger_of(rs, mode), _evidence(rs))
        if s.votes >= min_votes and days >= min_days and s.confidence >= min_confidence:
            s.text = (f"{light} is switched off by hand in '{mode}' ({s.votes}× on {days} days, {_hour_band(s.hours)}): "
                      f"stop switching it on in '{mode}'?")
            out.append(s)
    for (light, mode), rs in missing.items():
        days = len({r["time"].date() for r in rs})
        s = Suggestion(f"add:{light}:{mode}", "add_trigger", light, mode, "", len(rs), len(rejected.get((light, mode), [])),
                       sorted({r["time"].hour for r in rs}), days, MODE_TRIGGER.get(mode), _evidence(rs))
        if s.votes >= min_votes and days >= min_days and s.confidence >= min_confidence:
            s.text = (f"{light} is switched on by hand in '{mode}' ({s.votes}× on {days} days, {_hour_band(s.hours)}): "
                      f"switch it on automatically in '{mode}'?")
            out.append(s)
    out.sort(key=lambda s: (-s.votes, s.key))
    return out


def apply(config: dict, s: Suggestion) -> bool:
    """Accept a suggestion: add or remove its trigger in the light's on_in (config = the integration's config dict).
    Returns False when there is nothing to change."""
    if not s.trigger:
        return False
    for room in config.get("rooms", []):
        for light in room.get("lights", []):
            if light.get("entity_id") != s.light:
                continue
            on_in = list(light.get("on_in", []))
            if s.kind == "drop_trigger" and s.trigger in on_in:
                on_in.remove(s.trigger)
            elif s.kind == "add_trigger" and s.trigger not in on_in:
                on_in.append(s.trigger)
            else:
                return False
            light["on_in"] = on_in
            return True
    return False


def parse_time(v: str | datetime) -> datetime:
    return v if isinstance(v, datetime) else datetime.fromisoformat(v)
