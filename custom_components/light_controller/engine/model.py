"""Data model shared by the engine, the HA glue and the replay tool. No Home Assistant imports."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time
from enum import StrEnum


class Mode(StrEnum):
    AWAY = "away"
    WAKE = "wake"
    SLEEP = "sleep"
    BEAMER = "beamer"
    WIND_DOWN = "wind_down"
    EVENING = "evening"
    DULL = "dull"
    DAY = "day"


class RoomKind(StrEnum):
    AMBIENT = "ambient"  # living room, kitchen, attic: on with dull/evening/desk-away/wake
    BEDROOM = "bedroom"  # sunrise ramp
    PASSAGE = "passage"  # motion light (entrance)
    DESK = "desk"  # desk presence with fade out / ramp up


class Trigger(StrEnum):
    """Situations in which an ambient light is switched on (per light, configurable)."""

    WAKE = "wake"  # first motion of the morning
    DULL = "dull"
    EVENING = "evening"
    DESK_AWAY = "desk_away"
    BEAMER_BEDTIME = "beamer_bedtime"  # 23:30 cue while the beamer runs


@dataclass(frozen=True)
class LightConfig:
    entity_id: str
    on_in: frozenset[Trigger] = frozenset()  # ambient rooms only
    follow_curve: bool = True  # colour temperature follows the day curve
    beamer_off: bool = False  # switched off when the beamer starts
    off_at: time | None = None  # switched off at this time every night (Twinkly)
    on_delay_s: int = 0  # desk: switched on this long after sitting down (Donut)
    evening_light: bool = False  # desk: outside the desk hours it is an evening light instead of following presence
    companions: tuple[str, ...] = ()  # entities switched on together with it (WLED segments)
    colour_companions: bool = False  # its colour lives on the companions (WLED main = brightness, segments = RGB)
    self_managed: bool = False  # something else also drives it (own timer, app): its changes are not overrides


@dataclass(frozen=True)
class RoomConfig:
    room_id: str
    name: str
    kind: RoomKind
    lights: tuple[LightConfig, ...]
    motion_sensor: str | None = None  # passage
    lux_sensor: str | None = None  # passage / desk
    presence_sensor: str | None = None  # desk
    activity_sensor: str | None = None  # desk: the computer's input activity ("active" = someone is typing / moving the mouse)


@dataclass(frozen=True)
class Settings:
    """Options of the integration (live-editable)."""

    away_delay_min: int = 15
    # dark season: on days with less daylight than this, the daytime mode is `dull` (its lights stay on all day)
    # instead of `day`. The day length comes from the home's latitude/longitude (Inputs.daylight_h).
    dark_season_daylight_h: float = 10.0
    dull_start: time = time(8, 0)  # the daytime modes (dull/day) start here
    evening_sun: float = 5.0  # evening starts when the setting sun is below this
    evening_dim_after: time = time(19, 0)
    evening_late_brightness: int = 60
    wind_down_start: time = time(22, 0)
    wind_down_end: time = time(2, 0)
    sleep_from: time = time(18, 0)  # Focus counts as sleep only from here (mornings are wake)
    # optional: the Focus only counts as sleep once the flat has been quiet this long (no passage motion, nobody at
    # the desk, projector off). The phone only says "a Focus is on", so this tells sleep from other Focus modes.
    sleep_quiet_min: float | None = None
    wake_lead_min: int = 30  # wake mode starts this long before the ramp
    wake_end: time = time(12, 0)
    # predicted wake-up (optional): the sunrise is full this many hours after falling asleep (the start of the quiet
    # Focus, see sleep_quiet_min), not at the sunrise helper's time. Without a sleep onset last night: the helper.
    wake_after_sleep_h: float | None = None
    wake_earliest: time = time(5, 0)  # a predicted wake-up is never earlier than this ...
    wake_latest: time = time(11, 0)  # ... nor later than this
    sunrise_duration_min: int = 60
    sunrise_start_kelvin: int = 2000
    sunrise_end_kelvin: int = 5000
    wake_flat_brightness: int = 70
    wake_flat_fade_s: int = 180
    # early morning (optional): someone gets up before the main sleeper. On these days the sunrise ramp ends at
    # early_full instead of the sunrise helper's time; then the bedroom fades out again, the wake lights fade out
    # before early_leave, and everything stays off until the Focus ends.
    early_full: time | None = None  # the sunrise ramp is at full brightness (it starts sunrise_duration_min earlier)
    early_days: frozenset[str] = frozenset({"mon", "tue", "wed", "thu", "fri"})
    early_fade_in_min: float = 10.0  # the wake lights fade in over the last minutes of the ramp
    early_bedroom_hold_min: float = 10.0  # the bedroom stays at full brightness this long ...
    early_bedroom_off_min: float = 5.0  # ... and then fades out over this long
    early_leave: time = time(7, 0)  # the early riser is gone: wake lights are off by then
    early_fade_out_min: float = 10.0
    desk_away_from: time = time(8, 0)
    desk_away_until: time = time(18, 0)
    desk_away_delay_min: float = 5.0  # desk empty this long before the flat goes bright
    # settled at the desk (optional): after this many minutes at the desk, the lights the controller switched on in
    # the other rooms fade out. They come back once the desk has been empty for desk_empty_s.
    desk_settled_min: float | None = None
    desk_settled_fade_s: int = 120
    desk_settled_from: time | None = None  # optional window, e.g. 09:00 - 17:00: outside it the rule does nothing
    desk_settled_until: time | None = None
    passage_lux: float = 30.0
    passage_off_delay_min: float = 2.0
    passage_dim_level: int = 5
    night_start: time = time(23, 0)  # passage nightlight
    night_end: time = time(6, 30)  # also: nothing is switched on 00:00 - night_end (cats)
    nightlight_brightness: int = 5
    nightlight_kelvin: int = 1800
    focus_block_after: time = time(21, 0)  # Focus on after this: motion/desk never switch on
    desk_lux: float = 300.0
    desk_empty_s: int = 30
    desk_fade_s: int = 270  # fade length after desk_empty_s
    desk_ramp_s: int = 60  # back at the desk: ramp length; at most one fast tick = straight to the level with this transition
    desk_activity_hold_s: int = 120  # input on the computer counts as being at the desk this long (then the presence sensor rules)
    # desk hours (optional): only between these times do the desk lights follow presence. Outside them the lights the
    # controller switched on go off and nothing comes on, except `evening_light` lights, which are on in the evening.
    desk_from: time | None = None
    desk_until: time | None = None
    desk_days: frozenset[str] = frozenset({"mon", "tue", "wed", "thu", "fri", "sat", "sun"})  # other days: all day off
    beamer_bedtime: time = time(23, 30)
    beamer_bedtime_brightness: int = 1
    manual_max_h: float = 3.0
    someone_home_h: float = 3.0  # away, but a person used a light: treat the flat as occupied this long
    curve_scenes: frozenset[str] = frozenset()  # scenes whose lights follow the curve exactly
    brightness_tolerance: int = 3
    min_brightness: int = 3  # never send a brightness below this (some bulbs switch themselves off at 1 %)
    kelvin_tolerance: int = 150
    # sleep routine (switched on and off by the "Sleep routine" switch, Inputs.routine). Morning: the bedroom fades in
    # (non-linear) over routine_wake_fade_min up to routine_wake, then every light is on until routine_day_from, then
    # the lights the normal day does not want fade out over routine_handover_min. Evening: from routine_bed_fade_from
    # every light fades out (non-linear), off by routine_bedtime; nothing is switched on until the morning.
    routine_wake: time = time(7, 30)
    routine_wake_fade_min: float = 30.0
    routine_wake_exponent: float = 3.0  # brightness = progress ** this: a slow, dark start, like a sunrise
    routine_day_from: time = time(8, 0)
    routine_handover_min: float = 15.0
    routine_bed_fade_from: time = time(22, 0)
    routine_bedtime: time = time(23, 0)
    routine_bed_exponent: float = 2.0  # brightness = start * (1 - progress) ** this: drops faster at first
    routine_resume_fade_min: float = 15.0  # a light that joins the fade late (after a hand-off) fades over at least this
    routine_ask_holds_min: tuple[int, ...] = (10, 60)  # answers offered on the phone, next to "as usual" (manual_max_h)


@dataclass(frozen=True)
class LightState:
    available: bool = True
    on: bool = False
    brightness: int | None = None  # percent 0-100
    kelvin: int | None = None
    dimmable: bool = True
    color_temp: bool = True
    min_kelvin: int = 2000
    max_kelvin: int = 6500


@dataclass(frozen=True)
class Inputs:
    """One snapshot of everything the engine reads."""

    now: datetime  # timezone-aware, local
    sun_elevation: float | None
    sun_rising: bool
    home: bool
    focus: bool
    beamer: bool
    sunrise_full: time | None  # today's time of full bedroom brightness
    lights: dict[str, LightState]
    sensors: dict[str, float | bool | None] = field(default_factory=dict)  # motion/lux/presence by entity
    foreign_changes: frozenset[str] = frozenset()  # lights changed by someone else since last tick
    scene_changes: dict[str, str] = field(default_factory=dict)  # light -> scene that changed it
    others_home: bool = False  # one of the other people (inputs.others) is home
    coffee: bool = False  # a coffee is being made (inputs.coffee, e.g. the espresso machine's "shot running")
    daylight_h: float | None = None  # today's day length at the home's location (None: unknown, never dark season)
    routine: bool = False  # the sleep routine is switched on


@dataclass(frozen=True)
class Look:
    on: bool
    brightness: int | None = None
    kelvin: int | None = None
    transition: float | None = None


@dataclass(frozen=True)
class Command:
    entity_id: str
    look: Look
    reason: str
    companions: tuple[str, ...] = ()


@dataclass
class RoomState:
    manual_since: datetime | None = None
    manual_hold_min: float | None = None  # a shorter hand-off chosen on the phone (None: manual_max_h); then the room rejoins
    scene_since: datetime | None = None  # a scene set the look: dim/warm only until the next mode change
    scene_base: dict[str, Look] = field(default_factory=dict)
    auto_on: set[str] = field(default_factory=set)  # lights the controller switched on
    held_on: set[str] = field(default_factory=set)  # passage lights a mode holds on (no motion timeout)
    settled: bool = False  # desk: at the desk long enough that the rest of the flat fades out
    # passage
    last_motion: datetime | None = None
    # desk
    occupied: bool = False
    occupied_since: datetime | None = None
    presence_unknown_since: datetime | None = None  # the presence sensor reads unavailable/unknown since (e.g. while HA starts)
    empty_since: datetime | None = None
    stored: dict[str, int] = field(default_factory=dict)  # brightness before the fade
    activity_prev: bool = False  # the activity sensor was active at the previous tick
    activity_until: datetime | None = None  # input on the computer: at the desk until then, whatever the presence sensor says
    by_activity: bool = False  # this arrival came from the computer (certainly a person: no on delay)
    ramp_from: dict[str, int] = field(default_factory=dict)


@dataclass
class EngineState:
    """Memory carried from tick to tick (and stored across restarts)."""

    mode: Mode = Mode.DAY
    mode_since: datetime | None = None
    away_since: datetime | None = None
    someone_home_until: datetime | None = None  # the person is away, but someone else is clearly home
    quiet_since: datetime | None = None  # Focus on and the flat quiet since (sleep_quiet_min)
    asleep: bool = False  # the Focus counts as sleep (until it ends)
    sleep_start: datetime | None = None  # fell asleep tonight (start of the quiet Focus)
    sleep_kept: bool = False  # sleep_start belongs to a real night (asleep for 2 h or more), a short wake does not reset it
    curve_kelvin: int | None = None  # the curve's colour temperature at the previous tick
    wake_date: str | None = None  # date the wake ramp ran (once per day)
    wake_motion_date: str | None = None  # date the first-motion flat lights came on
    adopt: bool = False  # first tick after a start: take lights that are on as the mode wants as ours
    adopt_pending: set[str] = field(default_factory=set)  # lights still unavailable at that tick (adopted when they appear)
    adopt_until: datetime | None = None
    adopt_hint: dict[str, bool] = field(default_factory=dict)  # from the journal: did we (or a scene) switch it on last?
    rooms: dict[str, RoomState] = field(default_factory=dict)
    routine_lit: set[str] = field(default_factory=set)  # lights the morning routine switched on (faded out at the handover)
    routine_skip: dict[str, str] = field(default_factory=dict)  # light -> date: out of today's morning routine (coffee)
    bed_fade: dict[str, tuple] = field(default_factory=dict)  # light -> (b0, k0, t0, end, last_b) of the bedtime fade


@dataclass
class Result:
    mode: Mode
    kelvin: int
    brightness_cap: int
    commands: list[Command]
    targets: dict[str, tuple[Look | None, str]]  # light -> (wanted look or None = not managed now, why)
    next_tick_s: float
    flags: dict[str, bool] = field(default_factory=dict)  # modifiers in force this tick (settled, desk_away)
    ask: list[str] = field(default_factory=list)  # rooms a person took over during the bedtime routine: ask on the phone
