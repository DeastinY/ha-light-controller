> **Disclaimer:** this project is largely AI-generated with Claude Code, under human direction and tested against a real home.

# Light Controller

A Home Assistant integration that replaces a pile of light automations with one engine.

The flat is always in exactly one **mode**: `away`, `wake`, `sleep`, `beamer`, `wind_down`, `evening`, `dull`
or `day`. Each **room** turns the mode, a **day curve** (colour temperature and a brightness cap over the
day) and its own presence input into a target per light. Only lights whose target differs from their
current state get a command.

- **Day curve:** warm at night, cool white by day, follows the sun down in the afternoon, and winds down
  to 2000 K and 25 % by bedtime.
- **Room kinds:**
  - `ambient` lights come on during the day in the dark season, at dusk, or when you leave your desk.
  - `bedroom` lights come on only in the morning (see below).
  - `passage` is a motion light that matches the brightness of the rest of the flat, with a nightlight
    and a block in the small hours.
  - `desk` follows desk presence, with a slow fade out and a ramp back up.
- **People win.** When someone changes a light by hand, that room is left alone until the next mode
  change. A scene is treated as a new starting look instead: the room stays automatic, but the controller
  only dims and warms it.
- **Shadow mode.** Every room has a *live* switch, off by default. While it is off, the controller shows
  what it would do (room status sensor, `decisions` attribute) and switches nothing. Run it next to your
  existing automations, compare, then switch rooms over one at a time.

## The Lights panel

The integration adds a **Lights** entry to the sidebar with four tabs:

- **Right now**: condensed. A header with the mode, the day curve and, when you sit at the desk, for how long and what that does (when the settled fade will turn the other rooms off, or that it has). The lights in three groups: **under control**, **manual override** (by hand, a scene, switched on by someone else) and **unreachable**; tap one for its decision trace. A chart of the last 6 hours as recorded and the next 6 as planned (the look-ahead in `engine/project.py`, assuming nothing else changes), one lane per light that is on at some point, so planned fades show before they happen. How it decides (the mode ladder, modifiers, rooms with their live/shadow switch, all modes) is folded away below.
- **What happened**: a timeline of the modes, with the controller's changes and the changes people and scenes made per room (hover for the reason), plus an activity feed.
- **Day by day**: one day per screen, every light as a lane over 24 hours (bar height = brightness, colour = colour
  temperature), the mode on top and the inputs (Focus, presence, projector, desk, motion) below, with markers for each
  change a person or a scene made. *Plan* runs a typical day through the engine with the live configuration (pick any
  date to see another season or weekday); the other buttons show the recorded days.
- **What it learned**: how learning works, statistics of the changes people made, and each suggestion with its evidence (which days, which time of day, every change it is based on). Accepting a suggestion edits the room configuration; dismissing hides it.

The panel uses the websocket commands `light_controller/overview`, `light_controller/journal`, `light_controller/learning`,
`light_controller/suggestion`, `light_controller/history_days`, `light_controller/history` and `light_controller/simulate`
(admin only).

## The morning

When the Sleep Focus (`inputs.focus`) ends after a night's sleep, from `morning_from` (`"04:00"`) on, every light
except the `desk` rooms comes on at `morning_brightness` (1 %, lifted to `min_brightness`), and stays there. When the
coffee machine wakes up (`inputs.coffee`, see below) they fade up to 100 % over `morning_fade_min` (5) minutes, stay
like that for `morning_hold_min` (30) minutes, and then the day takes over (`dull` or `day`, also before
`dull_start`): lights it wants on stay on, the others the morning switched on go off. Without a coffee the morning
ends at `wake_end` (`"12:00"`). There is one morning a day, and none without a night's sleep (an onset between 18:00
and 06:00 and a Focus of two hours or more). `off_at` and `self_managed` lights are left out, and a scene pressed
during the morning is kept.

A light someone switches off during the morning stays off until the coffee; the coffee brings every light up. The
mode sensor shows `fell_asleep`, `morning_start` and `coffee_at`; all three survive a restart.

**`inputs.coffee`**: one entity or a list. It counts as on in any state except `off`, `sleep`, `standby`, `unavailable`
and `unknown`, so a machine-state sensor works (for a Decent DE1: `..._machine_state`, `Sleep` → `Idle`). What
counts is the moment it switches on during the morning, or up to 15 minutes before the Focus ended; a machine that
has been awake for longer (someone else made coffee) waits until it is switched on again.

A dedicated sleep signal works best as `inputs.focus`: an `input_boolean` that an iOS Shortcuts automation switches on
and off with the Sleep Focus (the Companion app's Focus sensor is on for every Focus).

## Sleep routine

A fixed bedtime, switched on and off with **Sleep routine** (`switch.light_controller_sleep_routine`). While it is
on, every evening:

**Bedtime:** from `routine_bed_fade_from` (`"22:00"`) every light that is on fades out (brightness = start ×
   (1 − progress) ^ `routine_bed_exponent`, 2, and warmer to the night colour), off by `routine_bedtime` (`"23:00"`).
   After that nothing is switched on until the morning, except the motion light (nightlight) in `passage` rooms. A
   light that joins late (a scene, a room handed back) fades from where it is over at least `routine_resume_fade_min`
   (15) minutes.

**Changing a light by hand during bedtime** hands the room off as usual, and, with `inputs.notify` set (for example
`"notify.mobile_app_my_phone"`), the phone asks how long to leave it: *Keep 10 min*, *Keep 1 h*
(`routine_ask_holds_min`) or *As usual* (`manual_max_h`, 3 h). After 10 min or 1 h the room rejoins and fades out
slowly again; unanswered means *as usual*. Switching a light off asks nothing.

## Light history

The recorder keeps about ten days and, for many lights, only on/off. The controller keeps its own history: once a
minute it samples every managed light (on/off, brightness, colour temperature), the mode and the inputs, and it adds
every override. One gzip'd JSON file per day goes to `<config>/light_controller/history/` and is kept for
`history_days` (in `settings`, default 400). Days built elsewhere (for example from the recorder before the
integration was installed) can be added with `light_controller/import_history` (`{"days": [...], "overwrite": false}`;
never today). The format is described in [`history.py`](custom_components/light_controller/history.py).

## Journal and learning

Every change someone makes to a managed light (by hand, through a scene, or by another automation in a live
room) is an *override*. Each override is written to `<config>/light_controller/overrides.jsonl` together
with the mode, what the engine wanted for that light at that moment, the curve values and the inputs. It
is also fired as a `light_controller_override` event. Every decision goes to `decisions.jsonl`, marked
live or shadow. Files are kept for 60 days. Download them with a token from
`GET /api/light_controller/journal/<overrides|decisions>?days=30`.

Every night at 03:15 the last 30 days of overrides are scored, and the results appear on
`sensor.light_controller_suggestions`:

- *drop a trigger:* a light the engine keeps switching on in a mode is switched off again by hand on
  several days;
- *add a trigger:* a light people keep switching on themselves in a mode where the engine leaves it off.

Suggestions need at least 3 votes on 2 different days and 60 % agreement. Nothing is changed
automatically. Lights that something else also drives (a device timer, a companion app) can be marked
`"self_managed": true`, so their changes are not counted as votes.

## Install

HACS → three dots → *Custom repositories* → add this repository as an *Integration*, install, restart
Home Assistant, then *Settings → Devices & services → Add integration → Light Controller*.

## Configuration (v0.1: JSON)

Paste one JSON document. Entities are examples.

```json
{
  "rooms": [
    {"room_id": "bedroom", "name": "Bedroom", "kind": "bedroom", "lights": [{"entity_id": "light.bedroom"}]},
    {"room_id": "hall", "name": "Hall", "kind": "passage",
     "motion_sensor": "binary_sensor.hall_motion", "lux_sensor": "sensor.hall_illuminance",
     "lights": [{"entity_id": "light.hall"}]},
    {"room_id": "living", "name": "Living room", "kind": "ambient", "lights": [
      {"entity_id": "light.floor_lamp", "on_in": ["dull", "evening", "desk_away", "beamer_bedtime"]},
      {"entity_id": "light.tree", "on_in": ["dull", "evening"], "beamer_off": true},
      {"entity_id": "light.string_lights", "on_in": ["evening"], "follow_curve": false, "off_at": "23:30"}]},
    {"room_id": "office", "name": "Desk", "kind": "desk",
     "presence_sensor": "binary_sensor.desk_presence", "lux_sensor": "sensor.desk_illuminance", "activity_sensor": "sensor.pc_presence",
     "lights": [{"entity_id": "light.desk_bar", "follow_curve": false},
                {"entity_id": "light.desk_plug", "follow_curve": false, "on_delay_s": 120}]}
  ],
  "inputs": {
    "person": "person.me",
    "others": ["person.partner"],
    "coffee": "sensor.espresso_machine_state",
    "focus": "binary_sensor.phone_focus",
    "notify": "notify.mobile_app_my_phone",
    "beamer": "media_player.projector",
    "sun": "sun.sun"
  },
  "settings": {"away_delay_min": 15, "dark_season_daylight_h": 10},
  "curve": {"day_kelvin": 5000, "night_kelvin": 2000}
}
```

### Per-light options

| key | meaning |
|---|---|
| `on_in` | situations in which the light is switched on (`dull`, `evening`, `desk_away`, `beamer_bedtime`). In `passage` rooms it holds the light on without a motion timeout (e.g. the hall in the evening) |
| `follow_curve` | colour temperature follows the day curve (default `true`) |
| `beamer_off` | switched off when the beamer starts |
| `off_at` | switched off at this time every night |
| `on_delay_s` | `desk` rooms: switched on this many seconds after sitting down |
| `evening_light` | `desk` rooms: outside the desk hours the light is on in `evening` mode instead of following presence |
| `companions` | entities switched on together with the light (e.g. WLED segments) |
| `colour_companions` | the light's colour lives on its companions (WLED: `_main` has brightness only, the segments RGB): the curve's colour temperature is sent to the companions (Home Assistant converts it to RGB) and read back from the first lit one; a segment set to a real colour is left alone |
| `self_managed` | something else also drives this light; its changes are not overrides |

`settings` and `curve` override any field of `Settings` and `CurveSettings` in
[`engine/model.py`](custom_components/light_controller/engine/model.py) and
[`engine/curve.py`](custom_components/light_controller/engine/curve.py).

### Modes

| mode | when | what happens |
|---|---|---|
| `away` | the person has been away for `away_delay_min` (unless someone else used a light) | everything off |
| `wake` | the morning: from the end of the Sleep Focus until the coffee fade and its hold are over (at the latest `wake_end`) | every light but the desk at 1 %, after the coffee up to 100 % (see *The morning*) |
| `sleep` | Focus on (with `sleep_quiet_min`: and the flat quiet that long) | everything off; no motion or desk light after 21:00 |
| `beamer` | the projector is `on` | `beamer_off` lights off, the rest only dimmed; never switches on (except `beamer_bedtime`), desk lights included |
| `wind_down` | 22:00 until the next morning | only dims to the curve's cap and warms |
| `evening` | afternoon sun below 5° | `evening` lights on |
| `dull` | daytime (from `dull_start`) in the **dark season**: today has less than `dark_season_daylight_h` (10) hours of daylight at the home's location | `dull` lights on, all day (shown as *Dark season*) |
| `day` | daytime in the bright season | lights the controller switched on go off again |

### Telling sleep from other Focus modes

The phone only reports that *a* Focus is on. With `"sleep_quiet_min": 10` the Focus counts as sleep only once the
flat has been quiet for 10 minutes: no motion in a `passage` room, nobody in a `desk` room, projector off. Short
Focus blips and a Focus while you are still up change nothing (and keep scenes and hand-offs). Once asleep, the
flat stays in `sleep` until the Focus ends, even if someone walks past the motion sensor.

### Desk hours and settling in

- `activity_sensor` (desk room, e.g. a sensor that is `active` while the computer gets keyboard/mouse input): input
  after a pause counts as sitting down at once, before the presence sensor notices, for `desk_activity_hold_s` (120 s);
  after that the presence sensor decides again, so leaving is detected as fast as before. Such an arrival skips the
  `on_delay_s` of a light (the delay is there against pets, and typing is a person).
- `desk_ramp_s` (60): coming back during or after the fade, the lights ramp up over this time. At most 15 s (one fast
  tick) means straight back to the level, with this many seconds of transition.
- `desk_from` / `desk_until` (for example `"desk_until": "17:00"`): only between these times do the desk lights follow
  presence. Outside them the lights the controller switched on go off and sitting down switches nothing on. A light
  marked `evening_light` is the exception: it is on while the mode is `evening`, presence never switches it off,
  and only sleep or away do.
- `desk_days` (default every day, for example `["mon", "tue", "wed", "thu", "fri"]`): on other days it is outside
  the desk hours all day, and settling at the desk does nothing. Useful when the presence sensor covers the whole room.
  A `self_managed` light is not switched on either, but it stays on while someone sits there and goes off behind
  an empty desk.
- `desk_settled_min` (for example `10`): after this many minutes at the desk, the lights the controller switched on
  in the other rooms fade out over `desk_settled_fade_s` (120 s). They return once the desk has been empty for
  `desk_empty_s`. Lights someone else switched on, and rooms set by a scene, are left alone; the motion light in a
  `passage` room keeps working. Which lights the controller switched on (and which rooms a person or a scene took
  over) is kept across restarts; on the very first start without that record, a light that is on while the mode wants
  it on counts as switched on by the controller.
- `desk_settled_from` / `desk_settled_until` (for example `"09:00"` / `"17:00"`): the settling rule only works between
  these times. When the window ends while you sit at the desk, the faded lights come back as the mode wants them.
  The rule only works in daytime (`day`/dark season, not in the evening) and while none of the people in `inputs.others` is home; when one comes home, the lights return.

## Development

The engine (`custom_components/light_controller/engine/`) is pure Python without Home Assistant imports.

```sh
uvx pytest tests                      # engine tests
HA_URL=https://ha.example python tools/fetch_history.py local/rooms.json 14   # history into local/ (git-ignored)
python tools/replay.py local/rooms.json local/history-*.json --events --day 2026-11-30
python tools/replay.py local/rooms.json local/history-*.json --overrides local/overrides.csv && python tools/learn.py local/overrides.csv
```

`local/site.json` holds `latitude`, `longitude` and `time_zone` (the recorder does not keep the sun elevation). `replay.py` runs recorded days through the engine as if it had replaced your automations. Changes people
made come from the logbook. Changes made by automations are ignored.

## License

MIT
