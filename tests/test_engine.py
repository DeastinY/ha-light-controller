"""Engine behaviour tests (no Home Assistant needed)."""

from __future__ import annotations

import sys
from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom_components" / "light_controller"))

from engine.config import rooms_from_list  # noqa: E402
from engine.curve import CurveSettings, beamer_cap, brightness_cap, kelvin  # noqa: E402
from engine.engine import step  # noqa: E402
from engine.model import EngineState, Inputs, LightState, Mode, Settings  # noqa: E402

TZ = ZoneInfo("Europe/Berlin")
ROOMS = rooms_from_list([
    {"room_id": "bedroom", "kind": "bedroom", "lights": [{"entity_id": "light.bed"}]},
    {"room_id": "entrance", "kind": "passage", "motion_sensor": "binary_sensor.motion", "lux_sensor": "sensor.lux",
     "lights": [{"entity_id": "light.hall"}]},
    {"room_id": "living", "kind": "ambient", "lights": [
        {"entity_id": "light.lamp", "on_in": ["wake", "dull", "evening", "desk_away", "beamer_bedtime"]},
        {"entity_id": "light.tree", "on_in": ["dull", "evening"], "beamer_off": True},
        {"entity_id": "light.twinkly", "on_in": ["evening"], "follow_curve": False, "off_at": "23:30"}]},
    {"room_id": "office", "kind": "desk", "presence_sensor": "binary_sensor.desk", "lux_sensor": "sensor.desk_lux",
     "lights": [{"entity_id": "light.bar", "follow_curve": False}, {"entity_id": "light.plug", "follow_curve": False, "on_delay_s": 120}]},
])
WHITE = LightState(on=False, brightness=None, kelvin=None, min_kelvin=1500, max_kelvin=6500)
PLUG = LightState(on=False, dimmable=False, color_temp=False)


def at(h: int, m: int = 0, day: int = 2) -> datetime:
    return datetime(2026, 12, day, h, m, tzinfo=TZ)


class Sim:
    """Closed loop: commands are applied to the lights."""

    def __init__(self, **lights: LightState):
        self.lights = {"light.bed": WHITE, "light.hall": WHITE, "light.lamp": WHITE, "light.tree": WHITE,
                       "light.twinkly": LightState(color_temp=False), "light.bar": LightState(color_temp=False), "light.plug": PLUG}
        self.lights.update({k.replace("_", "."): v for k, v in lights.items()})
        self.sensors = {"binary_sensor.motion": False, "sensor.lux": 5.0, "binary_sensor.desk": False, "sensor.desk_lux": 500.0}
        self.st = EngineState()
        self.s = Settings()
        self.daylight = 12.0  # hours of daylight today: bright season unless a test says otherwise

    def tick(self, now: datetime, *, home=True, focus=False, beamer=False, sun=-20.0, foreign=(), scenes=None, sunrise=time(8, 30),
             others=False, coffee=False, routine=False):
        self.rooms = ROOMS
        self.last_inputs = Inputs(
            now=now, sun_elevation=sun, sun_rising=now.hour < 12, home=home, focus=focus, beamer=beamer, sunrise_full=sunrise,
            lights=dict(self.lights), sensors=dict(self.sensors), foreign_changes=frozenset(foreign), scene_changes=scenes or {},
            others_home=others, daylight_h=self.daylight, coffee=coffee, routine=routine)
        res = self.res = step(ROOMS, self.s, CurveSettings(), self.last_inputs, self.st)
        for c in res.commands:
            old = self.lights[c.entity_id]
            self.lights[c.entity_id] = LightState(
                available=True, on=c.look.on, brightness=c.look.brightness if c.look.brightness is not None else old.brightness,
                kelvin=c.look.kelvin if c.look.kelvin is not None else old.kelvin, dimmable=old.dimmable, color_temp=old.color_temp,
                min_kelvin=old.min_kelvin, max_kelvin=old.max_kelvin)
        return res

    def human(self, now: datetime, entity: str, on: bool, scene: bool = False, **kw):
        self.lights[entity] = LightState(on=on, brightness=50 if on else None, kelvin=3000 if on else None,
                                         dimmable=self.lights[entity].dimmable, color_temp=self.lights[entity].color_temp)
        return self.tick(now, foreign=[entity], scenes={entity: "scene.x"} if scene else None, **kw)


# ----------------------------------------------------------------------------- curve

def test_curve_matches_the_old_template_sensors():
    assert kelvin(at(6, 30), -10) == 2000
    assert kelvin(at(7, 30), -5) == 3500
    assert kelvin(at(10), 10) == 5000
    assert kelvin(at(15), 9.6) == 4700  # sun pulls it down in the afternoon
    assert kelvin(at(17), -6) == 2700
    assert kelvin(at(22, 30), -40) == 2400
    assert kelvin(at(23, 45), -40) == 2000
    assert brightness_cap(at(21)) == 100
    assert brightness_cap(at(22, 45)) == 50
    assert brightness_cap(at(23, 40)) == 25
    assert beamer_cap(at(17)) == 40
    assert beamer_cap(at(23, 45)) == 1


# ----------------------------------------------------------------------------- modes

def test_mode_priorities():
    sim = Sim()
    assert sim.tick(at(16), sun=1).mode is Mode.EVENING
    assert sim.tick(at(16, 5), sun=1, beamer=True).mode is Mode.BEAMER
    assert sim.tick(at(22, 30)).mode is Mode.WIND_DOWN
    assert sim.tick(at(22, 40), focus=True).mode is Mode.SLEEP
    assert sim.tick(at(7, 45, day=3), focus=True).mode is Mode.WAKE  # ramp 07:30-08:30
    assert sim.tick(at(7, 0, day=3), focus=True).mode is Mode.WAKE  # 30 min lead
    assert sim.tick(at(6, 50, day=3), focus=True).mode is Mode.SLEEP


def test_away_after_15_minutes_switches_everything_off():
    sim = Sim(light_lamp=LightState(on=True, brightness=80, kelvin=2700))
    sim.tick(at(16), sun=1, home=False)
    assert sim.lights["light.lamp"].on
    res = sim.tick(at(16, 16), sun=1, home=False)
    assert res.mode is Mode.AWAY and not sim.lights["light.lamp"].on


def test_someone_home_while_the_person_is_away_keeps_the_lights():
    sim = Sim()
    sim.tick(at(16), sun=1, home=False)
    sim.tick(at(16, 20), sun=1, home=False)
    res = sim.human(at(16, 30), "light.lamp", True, scene=True, sun=1, home=False)
    assert res.mode is Mode.EVENING
    assert sim.lights["light.lamp"].on
    assert sim.tick(at(19, 31), sun=-30, home=False).mode is Mode.AWAY  # 3 h without a sign of life


# ----------------------------------------------------------------------------- ambient

def test_evening_switches_on_and_wind_down_only_dims():
    sim = Sim()
    sim.tick(at(15, 50), sun=4)
    assert sim.lights["light.lamp"].on and sim.lights["light.lamp"].brightness == 100
    assert sim.lights["light.twinkly"].on
    sim.tick(at(19, 30), sun=-30)
    assert sim.lights["light.lamp"].brightness == 100  # already on: not re-levelled
    sim.tick(at(22, 45), sun=-40)
    assert sim.lights["light.lamp"].brightness == 50
    assert sim.lights["light.lamp"].kelvin == 2300
    sim.tick(at(23, 31), sun=-40)
    assert not sim.lights["light.twinkly"].on  # off_at 23:30
    assert sim.lights["light.lamp"].on


def test_manual_off_is_respected_until_the_next_mode():
    sim = Sim()
    sim.tick(at(15, 50), sun=4)
    sim.human(at(16, 0), "light.lamp", False, sun=2)
    sim.tick(at(17, 0), sun=-6)
    assert not sim.lights["light.lamp"].on  # same mode: stays off
    sim.tick(at(18, 0), sun=-14, beamer=True)  # mode change resets the hand-off ...
    assert not sim.lights["light.lamp"].on  # ... but beamer never switches on


def test_scene_is_a_new_base_not_a_hand_off():
    sim = Sim()
    sim.tick(at(15, 50), sun=4)
    sim.human(at(16, 0), "light.tree", False, scene=True, sun=2)
    sim.tick(at(16, 10), sun=1)
    assert not sim.lights["light.tree"].on  # not fought
    sim.tick(at(22, 45), sun=-40)  # wind-down still dims the lamp (scene room stays automatic)
    assert sim.lights["light.lamp"].brightness == 50


def test_beamer_turns_tree_off_and_caps():
    sim = Sim()
    sim.tick(at(17), sun=-6)
    sim.tick(at(20), sun=-30, beamer=True)
    assert not sim.lights["light.tree"].on
    assert sim.lights["light.lamp"].brightness <= 31
    sim.tick(at(23, 31), sun=-40, beamer=True)
    assert sim.lights["light.lamp"].brightness == 1


# ----------------------------------------------------------------------------- bedroom / wake

def test_sunrise_ramp_and_first_motion():
    sim = Sim()
    sim.tick(at(7, 25, day=3), focus=True)
    assert not sim.lights["light.bed"].on
    sim.tick(at(7, 31, day=3), focus=True)
    assert sim.lights["light.bed"].on and sim.lights["light.bed"].brightness <= 5
    sim.tick(at(8, 0, day=3), focus=True)
    assert 45 <= sim.lights["light.bed"].brightness <= 55
    assert not sim.lights["light.lamp"].on
    sim.sensors["binary_sensor.motion"] = True
    sim.tick(at(8, 1, day=3), focus=True)
    assert sim.lights["light.lamp"].on and sim.lights["light.lamp"].brightness == 70


def test_switching_the_bedroom_off_ends_the_ramp():
    sim = Sim()
    sim.tick(at(7, 40, day=3), focus=True)
    sim.human(at(7, 45, day=3), "light.bed", False, focus=True)
    sim.tick(at(8, 0, day=3), focus=True)
    assert not sim.lights["light.bed"].on


def _early_sim() -> Sim:
    from dataclasses import replace

    sim = Sim()
    sim.s = replace(sim.s, early_full=time(6, 20))
    return sim


def _run(sim: Sim, start: datetime, end: datetime, **kw) -> None:
    now = start
    while now < end:
        sim.tick(now, **kw)
        now += timedelta(seconds=15)


def test_early_morning_sunrise_ends_when_the_early_riser_gets_up_then_all_fades_out():
    sim = _early_sim()  # 2026-12-03 is a Thursday; sunrise 05:20-06:20
    assert sim.tick(at(5, 19, day=3), focus=True).mode is Mode.SLEEP
    _run(sim, at(5, 20, day=3), at(5, 50, day=3), focus=True)
    assert sim.res.mode is Mode.WAKE
    assert 45 <= sim.lights["light.bed"].brightness <= 55 and not sim.lights["light.lamp"].on
    _run(sim, at(5, 50, day=3), at(6, 15, day=3), focus=True)
    assert 30 <= sim.lights["light.lamp"].brightness <= 40  # wake lights join for the last 10 minutes
    _run(sim, at(6, 15, day=3), at(6, 21, day=3), focus=True)
    assert sim.lights["light.bed"].brightness >= 97 and sim.lights["light.bed"].kelvin >= 4900
    assert sim.lights["light.lamp"].brightness == 70
    _run(sim, at(6, 21, day=3), at(6, 30, day=3), focus=True)
    assert sim.lights["light.bed"].brightness >= 97  # held while the early riser gets up
    _run(sim, at(6, 30, day=3), at(6, 36, day=3), focus=True)
    assert not sim.lights["light.bed"].on  # dark again
    assert sim.lights["light.lamp"].brightness == 70 and not sim.lights["light.tree"].on  # tree is not a wake light
    _run(sim, at(6, 36, day=3), at(6, 55, day=3), focus=True)
    assert sim.lights["light.lamp"].on and 30 <= sim.lights["light.lamp"].brightness <= 40
    _run(sim, at(6, 55, day=3), at(7, 1, day=3), focus=True)
    assert not sim.lights["light.lamp"].on
    # nothing comes back while the sleeper is still in bed, also not with motion in the hall
    sim.sensors["binary_sensor.motion"] = True
    _run(sim, at(7, 1, day=3), at(7, 5, day=3), focus=True)
    sim.sensors["binary_sensor.motion"] = False
    _run(sim, at(7, 5, day=3), at(8, 40, day=3), focus=True)
    assert sim.res.mode is Mode.WAKE
    assert not sim.lights["light.bed"].on and not sim.lights["light.lamp"].on and not sim.lights["light.tree"].on


def test_early_morning_lights_return_when_the_focus_ends():
    sim = _early_sim()
    sim.daylight = 8.2  # December
    _run(sim, at(5, 0, day=3), at(7, 40, day=3), focus=True)
    assert not sim.lights["light.lamp"].on and not sim.lights["light.tree"].on
    sim.tick(at(7, 40, day=3), focus=False)  # up before dull_start: the day starts now, not at 08:00
    assert sim.res.mode is Mode.DULL
    assert sim.lights["light.lamp"].on and sim.lights["light.tree"].on


def test_early_morning_manual_off_is_respected_until_the_sleeper_gets_up():
    sim = _early_sim()
    sim.daylight = 8.2
    _run(sim, at(5, 20, day=3), at(6, 14, day=3), focus=True)
    sim.human(at(6, 14, day=3), "light.bed", False, focus=True)
    sim.human(at(6, 14, day=3) + timedelta(seconds=30), "light.lamp", False, focus=True)
    _run(sim, at(6, 15, day=3), at(7, 30, day=3), focus=True)
    assert not sim.lights["light.bed"].on and not sim.lights["light.lamp"].on
    sim.tick(at(7, 30, day=3), focus=False)
    assert sim.lights["light.lamp"].on  # a new mode: automatic again


def test_early_morning_only_on_its_days_and_leaves_a_light_that_was_on_alone():
    sim = _early_sim()
    assert sim.tick(at(6, 30, day=5), focus=True).mode is Mode.SLEEP  # Saturday: the sunrise ramp as before
    assert sim.tick(at(8, 0, day=5), focus=True).mode is Mode.WAKE and sim.lights["light.bed"].on
    sim = _early_sim()
    sim.lights["light.lamp"] = LightState(on=True, brightness=40, kelvin=2700)
    _run(sim, at(5, 20, day=3), at(7, 2, day=3), focus=True)
    assert sim.lights["light.lamp"].on and sim.lights["light.lamp"].brightness == 40


def test_early_morning_hall_motion_works_before_the_cat_block_ends():
    sim = _early_sim()
    sim.sensors["binary_sensor.motion"] = True
    _run(sim, at(5, 20, day=3), at(6, 9, day=3), focus=True)
    assert not sim.lights["light.hall"].on  # the ramp runs, but for the hall it is still the small hours
    _run(sim, at(6, 10, day=3), at(6, 12, day=3), focus=True)
    assert sim.lights["light.hall"].on


# ----------------------------------------------------------------------------- passage

def test_entrance_motion_light():
    sim = Sim(light_lamp=LightState(on=True, brightness=60, kelvin=2700))
    sim.sensors["binary_sensor.motion"] = True
    sim.tick(at(19), sun=-30)
    assert sim.lights["light.hall"].on and sim.lights["light.hall"].brightness == 60
    sim.sensors["binary_sensor.motion"] = False
    sim.tick(at(19, 1), sun=-30)
    assert sim.lights["light.hall"].on
    sim.tick(at(19, 3), sun=-30)
    assert not sim.lights["light.hall"].on


def test_entrance_nightlight_and_cat_block():
    sim = Sim()
    sim.sensors["binary_sensor.motion"] = True
    sim.tick(at(23, 10), sun=-40)
    assert sim.lights["light.hall"].brightness == 5 and sim.lights["light.hall"].kelvin == 1800
    sim.lights["light.hall"] = WHITE
    sim.st.rooms["entrance"].auto_on.clear()
    sim.tick(at(2, 0, day=3), sun=-50)
    assert not sim.lights["light.hall"].on


# ----------------------------------------------------------------------------- desk

def test_desk_on_fade_and_ramp():
    sim = Sim()
    sim.sensors["sensor.desk_lux"] = 100.0
    sim.sensors["binary_sensor.desk"] = True
    t = at(16)
    sim.tick(t, sun=1)
    assert sim.lights["light.bar"].on and not sim.lights["light.plug"].on
    sim.tick(t + timedelta(seconds=121), sun=1)
    assert sim.lights["light.plug"].on
    sim.sensors["binary_sensor.desk"] = False
    t2 = t + timedelta(minutes=10)
    sim.tick(t2, sun=1)
    sim.tick(t2 + timedelta(seconds=90), sun=1)
    b = sim.lights["light.bar"].brightness
    assert sim.lights["light.bar"].on and 40 <= b <= 65
    sim.tick(t2 + timedelta(seconds=95), sun=1)
    assert not sim.lights["light.plug"].on
    sim.sensors["binary_sensor.desk"] = True
    t3 = t2 + timedelta(seconds=120)
    sim.tick(t3, sun=1)
    sim.tick(t3 + timedelta(seconds=61), sun=1)
    assert sim.lights["light.bar"].brightness == 100 and not sim.lights["light.plug"].on
    sim.tick(t3 + timedelta(seconds=121), sun=1)
    assert sim.lights["light.plug"].on  # Donut-style delay after sitting down


def test_desk_off_after_five_minutes():
    sim = Sim()
    sim.sensors["sensor.desk_lux"] = 100.0
    sim.sensors["binary_sensor.desk"] = True
    sim.tick(at(16), sun=1)
    sim.sensors["binary_sensor.desk"] = False
    sim.tick(at(16, 10), sun=1)
    sim.tick(at(16, 15, ), sun=1)
    sim.tick(at(16, 15) + timedelta(seconds=30), sun=1)
    assert not sim.lights["light.bar"].on


# ----------------------------------------------------------------------------- learning

def test_desk_hours_then_only_the_evening_light():
    from dataclasses import replace

    rooms = rooms_from_list([{"room_id": "office", "kind": "desk", "presence_sensor": "binary_sensor.desk", "lux_sensor": "sensor.desk_lux",
                              "lights": [{"entity_id": "light.bar", "follow_curve": False},
                                         {"entity_id": "light.plug", "follow_curve": False, "evening_light": True}]}])
    s = replace(Settings(), desk_until=time(17, 0))
    st = EngineState()
    lights = {"light.bar": LightState(color_temp=False), "light.plug": PLUG}

    def tick(now, occupied, sun):
        inp = Inputs(now=now, sun_elevation=sun, sun_rising=False, home=True, focus=False, beamer=False, sunrise_full=None,
                     lights=dict(lights), sensors={"binary_sensor.desk": occupied, "sensor.desk_lux": 10.0})
        res = step(rooms, s, CurveSettings(), inp, st)
        for c in res.commands:
            old = lights[c.entity_id]
            lights[c.entity_id] = LightState(on=c.look.on, brightness=c.look.brightness, dimmable=old.dimmable, color_temp=False)
        return res

    tick(at(16, 50), True, -3.0)
    tick(at(16, 53), True, -3.0)
    assert lights["light.bar"].on and lights["light.plug"].on  # desk hours: presence as before
    tick(at(17, 0), True, -3.0)
    assert not lights["light.bar"].on and lights["light.plug"].on  # 17:00: only the evening light stays
    tick(at(17, 30), False, -8.0)
    tick(at(18, 30), False, -8.0)
    assert lights["light.plug"].on  # not tied to presence any more
    tick(at(19, 0), True, -8.0)
    tick(at(19, 5), True, -8.0)
    assert not lights["light.bar"].on  # sitting down in the evening switches nothing on
    tick(at(23, 0), True, -30.0, )
    assert lights["light.plug"].on  # wind-down leaves it as it is
    lights["light.plug"] = PLUG
    tick(at(16, 0, day=3), True, 8.0)
    tick(at(17, 5, day=3), True, 8.0)
    assert lights["light.plug"].on  # came on with presence, kept while still at the desk
    tick(at(17, 10, day=3), False, 8.0)
    assert lights["light.plug"].on  # leaving the room never switches it off after desk hours
    tick(at(17, 40, day=3), False, 3.0)
    assert lights["light.plug"].on


def test_after_desk_hours_a_self_managed_light_stays_on_while_someone_sits_there():
    from dataclasses import replace

    rooms = rooms_from_list([{"room_id": "office", "kind": "desk", "presence_sensor": "binary_sensor.desk", "lux_sensor": "sensor.desk_lux",
                              "lights": [{"entity_id": "light.bar", "follow_curve": False},
                                         {"entity_id": "light.panel", "follow_curve": False, "self_managed": True}]}])
    s = replace(Settings(), desk_until=time(17, 0))
    st = EngineState()
    lights = {"light.bar": LightState(color_temp=False), "light.panel": LightState(color_temp=False)}

    def tick(now, occupied):
        inp = Inputs(now=now, sun_elevation=-8.0, sun_rising=False, home=True, focus=False, beamer=False, sunrise_full=None,
                     lights=dict(lights), sensors={"binary_sensor.desk": occupied, "sensor.desk_lux": 10.0})
        for c in step(rooms, s, CurveSettings(), inp, st).commands:
            lights[c.entity_id] = LightState(on=c.look.on, brightness=c.look.brightness, color_temp=False)

    tick(at(16, 50), True)
    assert lights["light.bar"].on and lights["light.panel"].on
    tick(at(17, 1), True)
    assert not lights["light.bar"].on and lights["light.panel"].on  # its own schedule dims it; we leave it on
    tick(at(18, 0), False)
    tick(at(18, 6), False)
    assert not lights["light.panel"].on  # desk empty for five minutes
    tick(at(18, 30), True)
    tick(at(18, 40), True)
    assert not lights["light.panel"].on and not lights["light.bar"].on  # and nothing switches it on again


def test_settled_at_the_desk_fades_out_the_rest_of_the_flat():
    from dataclasses import replace

    sim = Sim()
    sim.daylight = 8.2  # dark season: the daytime lights are on
    sim.s = replace(sim.s, desk_settled_min=10)
    sim.tick(at(11), sun=5)
    assert sim.lights["light.lamp"].on and sim.lights["light.tree"].on
    sim.sensors["binary_sensor.desk"] = True
    sim.tick(at(11, 5), sun=5)
    sim.tick(at(11, 14), sun=5)
    assert sim.lights["light.lamp"].on  # not long enough yet
    res = sim.tick(at(11, 16), sun=5)
    assert not sim.lights["light.lamp"].on and not sim.lights["light.tree"].on
    assert all(c.look.transition == 120 for c in res.commands if c.entity_id in ("light.lamp", "light.tree"))
    sim.sensors["binary_sensor.motion"] = True  # someone else walks through the hall: the motion light still works
    sim.tick(at(11, 20), sun=5)
    assert sim.lights["light.hall"].on and not sim.lights["light.lamp"].on
    sim.sensors["binary_sensor.motion"] = False
    sim.sensors["binary_sensor.desk"] = False
    sim.tick(at(11, 30), sun=5)
    sim.tick(at(11, 30) + timedelta(seconds=15), sun=5)
    assert not sim.lights["light.lamp"].on  # a few seconds away do not bring it back
    sim.tick(at(11, 31), sun=5)
    assert sim.lights["light.lamp"].on and sim.lights["light.tree"].on  # up from the desk: the evening lights return


def test_an_unavailable_desk_sensor_during_a_restart_does_not_restart_the_time_at_the_desk():
    from dataclasses import replace

    sim = Sim()
    sim.daylight = 8.2
    sim.s = replace(sim.s, desk_settled_min=10)
    sim.sensors["binary_sensor.desk"] = True
    sim.tick(at(11), sun=5)
    sat = sim.st.rooms["office"].occupied_since
    sim.sensors["binary_sensor.desk"] = None  # Home Assistant starting: the sensor is not there yet
    sim.tick(at(11, 3), sun=5)
    sim.sensors["binary_sensor.desk"] = True
    sim.tick(at(11, 4), sun=5)
    assert sim.st.rooms["office"].occupied_since == sat
    sim.tick(at(11, 11), sun=5)
    assert not sim.lights["light.lamp"].on  # settled on time
    sim.sensors["binary_sensor.desk"] = None  # gone for good: after a while it counts as empty
    sim.tick(at(11, 12), sun=5)
    sim.tick(at(11, 23), sun=5)
    assert not sim.st.rooms["office"].occupied


def test_settled_at_the_desk_leaves_lights_alone_that_someone_else_set():
    from dataclasses import replace

    sim = Sim(light_lamp=LightState(on=True, brightness=40, kelvin=2700))  # on before the controller did anything
    sim.s = replace(sim.s, desk_settled_min=10)
    sim.sensors["binary_sensor.desk"] = True
    sim.tick(at(11), sun=5)
    sim.tick(at(11, 20), sun=5)
    assert sim.lights["light.lamp"].on and not sim.lights["light.tree"].on


def test_restart_without_saved_ownership_adopts_the_lights_the_mode_wants_on():
    from dataclasses import replace

    sim = Sim()
    sim.daylight = 8.2
    sim.s = replace(sim.s, desk_settled_min=10)
    sim.tick(at(9), sun=5)
    assert sim.lights["light.lamp"].on and sim.lights["light.tree"].on
    sim.st = EngineState(adopt=True)  # HA restart, nothing saved: the controller forgot it switched them on
    sim.sensors["binary_sensor.desk"] = True
    sim.tick(at(10, 23), sun=5)
    assert sim.st.rooms["living"].auto_on == {"light.lamp", "light.tree"}
    sim.tick(at(10, 34), sun=5)
    assert not sim.lights["light.lamp"].on and not sim.lights["light.tree"].on


def test_restart_adoption_skips_lights_the_mode_does_not_want():
    sim = Sim(light_twinkly=LightState(on=True, color_temp=False))  # evening-only light, on at 10:00: someone's choice
    sim.daylight = 8.2
    sim.st = EngineState(adopt=True)
    sim.tick(at(10), sun=5)
    assert "light.twinkly" not in sim.st.rooms["living"].auto_on and not sim.st.adopt


def test_settled_at_the_desk_only_inside_its_window():
    from dataclasses import replace

    sim = Sim()
    sim.s = replace(sim.s, desk_settled_min=10, desk_settled_from=time(9, 0), desk_settled_until=time(17, 0))
    sim.tick(at(18), sun=-10)
    sim.sensors["binary_sensor.desk"] = True
    sim.tick(at(18, 5), sun=-10)
    sim.tick(at(18, 30), sun=-10)
    assert sim.lights["light.lamp"].on and sim.lights["light.tree"].on  # evening: the flat stays lit



def test_settled_at_the_desk_only_when_nobody_else_is_home():
    from dataclasses import replace

    sim = Sim()
    sim.daylight = 8.2  # dark season: the daytime lights are on
    sim.s = replace(sim.s, desk_settled_min=10)
    sim.tick(at(11), sun=5, others=True)
    sim.sensors["binary_sensor.desk"] = True
    sim.tick(at(11, 5), sun=5, others=True)
    sim.tick(at(11, 30), sun=5, others=True)
    assert sim.lights["light.lamp"].on and sim.lights["light.tree"].on  # someone else is home: the flat stays lit
    sim.tick(at(11, 31), sun=5)
    assert not sim.lights["light.lamp"].on  # they left: settled after all
    sim.tick(at(11, 40), sun=5, others=True)
    assert sim.lights["light.lamp"].on and sim.lights["light.tree"].on  # they came back: the lights return


def test_learning_suggests_dropping_a_trigger_people_keep_undoing():
    from engine.learn import suggest

    recs = [{"time": at(8, 10, day=d), "light": "light.lamp", "kind": "human", "to": "off", "sim_on": True,
             "mode": "dull", "target": "on"} for d in (1, 2, 3, 4)]
    recs.append({"time": at(8, 10, day=5), "light": "light.lamp", "kind": "human", "to": "on", "sim_on": False,
                 "mode": "dull", "target": "on"})
    out = suggest(recs)
    assert [s.key for s in out] == ["drop:light.lamp:dull"]
    assert out[0].votes == 4 and out[0].against == 1


def test_learning_needs_several_days():
    from engine.learn import suggest

    recs = [{"time": at(20, m), "light": "light.lamp", "kind": "human", "to": "on", "sim_on": False,
             "mode": "evening", "target": "adjust"} for m in (1, 2, 3, 4)]
    assert suggest(recs) == []


def test_passage_held_on_in_the_evening_when_configured():
    from engine.config import rooms_from_list as rfl

    rooms = rfl([{"room_id": "entrance", "kind": "passage", "motion_sensor": "binary_sensor.motion", "lux_sensor": "sensor.lux",
                  "lights": [{"entity_id": "light.hall", "on_in": ["evening"]}]}])
    st = EngineState()
    lights = {"light.hall": WHITE}
    res = step(rooms, Settings(), CurveSettings(), Inputs(now=at(17), sun_elevation=-6, sun_rising=False, home=True, focus=False,
               beamer=False, sunrise_full=None, lights=lights, sensors={"binary_sensor.motion": False, "sensor.lux": 3.0}), st)
    assert res.commands and res.commands[0].look.on  # evening: on without motion, no timeout


def test_desk_never_switches_on_during_the_beamer():
    sim = Sim()
    sim.sensors["sensor.desk_lux"] = 10.0
    sim.sensors["binary_sensor.desk"] = True  # e.g. the cat
    sim.tick(at(20), sun=-30, beamer=True)
    assert not sim.lights["light.bar"].on


def test_mode_ladder_explains_the_winner_and_skips_the_rest():
    from engine.explain import mode_ladder, target_text

    sim = Sim()
    sim.tick(at(20), sun=-20)
    rows = mode_ladder(sim.rooms, sim.s, sim.last_inputs, sim.st, sim.res.mode, "Alex")
    assert [r["mode"] for r in rows][:2] == ["away", "wake"]
    hit = [r for r in rows if r["hit"]]
    assert len(hit) == 1 and hit[0]["mode"] == sim.res.mode.value
    after = rows[[r["hit"] for r in rows].index(True) + 1:]
    assert all(not r["checked"] for r in after)
    assert rows[0]["text"] == "Alex is home."
    assert "evening" in target_text("on: evening")
    assert target_text("manual").startswith("Hands off")


def test_accepting_a_suggestion_edits_on_in():
    from engine.learn import Suggestion, apply

    cfg = {"rooms": [{"room_id": "k", "kind": "ambient", "lights": [{"entity_id": "light.k", "on_in": ["wake", "dull"]}]}]}
    assert apply(cfg, Suggestion("drop:light.k:dull", "drop_trigger", "light.k", "dull", "", 4, 0, trigger="dull"))
    assert cfg["rooms"][0]["lights"][0]["on_in"] == ["wake"]
    assert apply(cfg, Suggestion("add:light.k:evening", "add_trigger", "light.k", "evening", "", 4, 0, trigger="evening"))
    assert cfg["rooms"][0]["lights"][0]["on_in"] == ["wake", "evening"]
    assert not apply(cfg, Suggestion("x", "add_trigger", "light.k", "beamer", "", 4, 0, trigger=None))


def test_desk_days_weekends_switch_nothing_on_but_the_evening_light():
    from dataclasses import replace

    rooms = rooms_from_list([{"room_id": "office", "kind": "desk", "presence_sensor": "binary_sensor.desk", "lux_sensor": "sensor.desk_lux",
                              "lights": [{"entity_id": "light.bar", "follow_curve": False},
                                         {"entity_id": "light.plug", "follow_curve": False, "evening_light": True}]}])
    s = replace(Settings(), desk_until=time(17, 0), desk_days=frozenset({"mon", "tue", "wed", "thu", "fri"}))
    st = EngineState()
    lights = {"light.bar": LightState(color_temp=False), "light.plug": PLUG}

    def tick(now, occupied, sun):
        inp = Inputs(now=now, sun_elevation=sun, sun_rising=False, home=True, focus=False, beamer=False, sunrise_full=None,
                     lights=dict(lights), sensors={"binary_sensor.desk": occupied, "sensor.desk_lux": 10.0})
        for c in step(rooms, s, CurveSettings(), inp, st).commands:
            old = lights[c.entity_id]
            lights[c.entity_id] = LightState(on=c.look.on, brightness=c.look.brightness, dimmable=old.dimmable, color_temp=False)

    tick(at(11, 0, day=5), True, 10.0)  # Saturday
    tick(at(11, 5, day=5), True, 10.0)
    assert not lights["light.bar"].on and not lights["light.plug"].on
    tick(at(17, 0, day=5), False, -3.0)
    assert lights["light.plug"].on  # evening light as usual
    tick(at(11, 0, day=4), True, 10.0)  # Friday: desk hours
    tick(at(11, 5, day=4), True, 10.0)
    assert lights["light.bar"].on


def test_focus_counts_as_sleep_only_once_the_flat_is_quiet():
    from dataclasses import replace

    sim = Sim()
    sim.s = replace(Settings(), sleep_quiet_min=10)
    sim.tick(at(23, 50), sun=-40)
    sim.human(at(23, 51), "light.lamp", True, scene=True, sun=-40)
    assert sim.tick(at(0, 0, day=3), focus=True, sun=-40).mode is Mode.WIND_DOWN  # a blip: not asleep
    assert sim.tick(at(0, 0, day=3) + timedelta(seconds=20), sun=-40).mode is Mode.WIND_DOWN
    assert sim.lights["light.lamp"].on and sim.st.rooms["living"].scene_since is not None  # the scene survives
    sim.sensors["binary_sensor.desk"] = True  # Focus on, but still up and about
    for m in range(1, 30, 2):
        assert sim.tick(at(0, m, day=3), focus=True, sun=-40).mode is Mode.WIND_DOWN
    sim.sensors["binary_sensor.desk"] = False
    assert sim.tick(at(0, 32, day=3), focus=True, sun=-40).mode is Mode.WIND_DOWN
    assert sim.tick(at(0, 41, day=3), focus=True, sun=-40).mode is Mode.WIND_DOWN
    assert sim.tick(at(0, 42, day=3), focus=True, sun=-40).mode is Mode.SLEEP  # 10 quiet minutes
    assert not sim.lights["light.lamp"].on
    sim.sensors["binary_sensor.motion"] = True  # a trip to the loo does not wake the flat up
    assert sim.tick(at(2, 0, day=3), focus=True, sun=-40).mode is Mode.SLEEP


def test_projector_keeps_the_flat_awake_while_the_focus_is_on():
    from dataclasses import replace

    sim = Sim()
    sim.s = replace(Settings(), sleep_quiet_min=10)
    for m in range(0, 40, 5):
        assert sim.tick(at(21, m), focus=True, beamer=True, sun=-30).mode is Mode.BEAMER
    sim.tick(at(21, 40), focus=True, sun=-30)
    assert sim.tick(at(21, 51), focus=True, sun=-30).mode is Mode.SLEEP


def test_lights_follow_the_curve_down_in_the_afternoon():
    sim = Sim()
    sim.daylight = 8.2  # dark season
    t, el = at(13, 0), 14.0
    while t < at(17, 30):
        sim.tick(t, sun=el)
        t += timedelta(minutes=1)
        el -= 0.08  # the setting sun, in 100 K curve steps
    assert sim.lights["light.lamp"].on
    assert sim.lights["light.lamp"].kelvin <= kelvin(at(17, 30), el) + 150


def test_coming_back_to_the_desk_hours_after_the_fade_respects_the_night_block():
    sim = Sim()
    sim.sensors["sensor.desk_lux"] = 10.0
    sim.sensors["binary_sensor.desk"] = True
    for m in range(0, 5):
        sim.tick(at(22, m), sun=-50)
    assert sim.lights["light.bar"].on
    sim.sensors["binary_sensor.desk"] = False
    t = at(22, 5)
    while t < at(22, 20):
        sim.tick(t, sun=-50)
        t += timedelta(seconds=15)
    assert not sim.lights["light.bar"].on and not sim.st.rooms["office"].stored  # faded out and forgotten
    sim.sensors["binary_sensor.desk"] = True
    for s_ in range(0, 120, 15):
        sim.tick(at(1, 10, day=3) + timedelta(seconds=s_), sun=-50)
    assert not sim.lights["light.bar"].on and not sim.lights["light.plug"].on  # 01:10: blocked


def test_dark_season_comes_from_the_day_length_not_a_lux_sensor():
    sim = Sim()
    sim.sensors["sensor.desk_lux"] = 2.0  # a dark office does not matter any more
    sim.daylight = 12.5
    assert sim.tick(at(11, 0), sun=15).mode is Mode.DAY
    assert not sim.lights["light.tree"].on
    sim.daylight = 9.4
    assert sim.tick(at(11, 1), sun=15).mode is Mode.DULL
    assert sim.lights["light.tree"].on  # dark-season lights on through the day
    sim.daylight = None  # unknown location: never dark season
    assert sim.tick(at(11, 2), sun=15).mode is Mode.DAY


def test_no_brightness_below_the_floor():
    from dataclasses import replace
    sim = Sim()
    sim.s = replace(Settings(), min_brightness=3)
    sim.tick(at(7, 29), focus=True, sun=-15)
    res = sim.tick(at(7, 30) + timedelta(seconds=20), focus=True, sun=-15)  # ramp starts at 1 %
    looks = [c.look for c in res.commands if c.entity_id == "light.bed" and c.look.on]
    assert looks and all(lk.brightness >= 3 for lk in looks)
    sim2 = Sim()
    sim2.s = replace(Settings(), min_brightness=1)
    sim2.tick(at(7, 29), focus=True, sun=-15)
    res2 = sim2.tick(at(7, 30) + timedelta(seconds=20), focus=True, sun=-15)
    assert any(c.look.brightness == 1 for c in res2.commands if c.entity_id == "light.bed")  # the floor is what lifts it


def _night(sim, fall_h, fall_m, until: datetime, step=5):
    """Focus from 30 min before falling asleep, hall motion until fall_h:fall_m, then a quiet flat until `until`."""
    quiet_from = at(fall_h, fall_m) if fall_h >= 12 else at(fall_h, fall_m, day=3)
    t = quiet_from - timedelta(minutes=30)
    res = None
    while t < until:
        sim.sensors["binary_sensor.motion"] = t < quiet_from
        res = sim.tick(t, focus=True, sun=-20)
        t += timedelta(minutes=step)
    return res


def _wake_settings(**kw):
    from dataclasses import replace
    return replace(Settings(), wake_after_sleep_h=8.0, sleep_quiet_min=10, wake_lead_min=0, **kw)


def test_wake_up_8_hours_after_falling_asleep():
    from engine.engine import predicted_wake
    sim = Sim()
    sim.s = _wake_settings()
    _night(sim, 23, 10, at(6, 10, day=3))
    assert sim.st.sleep_start == at(23, 10)
    assert predicted_wake(sim.last_inputs, sim.s, sim.st) == at(7, 10, day=3)
    assert sim.res.mode is Mode.SLEEP and not sim.lights["light.bed"].on  # the helper would start at 07:30
    res = sim.tick(at(6, 20, day=3), focus=True, sun=-12)
    assert res.mode is Mode.WAKE and sim.lights["light.bed"].on  # ramp 06:10–07:10


def test_short_focus_in_the_evening_does_not_set_the_wake_up():
    from engine.engine import predicted_wake
    sim = Sim()
    sim.s = _wake_settings()
    t = at(20, 0)
    while t < at(20, 40):  # a quiet 40-min Focus (counts as asleep) that then ends
        sim.tick(t, focus=True)
        t += timedelta(minutes=5)
    assert sim.st.asleep
    sim.tick(at(20, 45), focus=False)
    assert sim.st.sleep_start is None
    _night(sim, 0, 30, at(4, 0, day=3))
    assert predicted_wake(sim.last_inputs, sim.s, sim.st) == at(8, 30, day=3)


def test_getting_up_in_the_night_keeps_the_onset_and_no_onset_uses_the_helper():
    from engine.engine import _wake_times, predicted_wake
    sim = Sim()
    sim.s = _wake_settings()
    _night(sim, 22, 30, at(3, 0, day=3))
    sim.tick(at(3, 5, day=3), focus=False)  # bathroom
    _night(sim, 3, 40, at(4, 30, day=3))
    assert sim.st.sleep_start == at(22, 30)
    plain = Sim()
    plain.s = sim.s
    plain.tick(at(6, 0, day=3), focus=True)
    assert predicted_wake(plain.last_inputs, plain.s, plain.st) is None
    assert _wake_times(plain.last_inputs, plain.s, plain.st)[2] == at(8, 30, day=3)  # the sunrise helper
    late = Sim()
    late.s = _wake_settings(wake_latest=time(10, 0))
    _night(late, 3, 0, at(4, 0, day=3))  # 03:00 + 8 h = 11:00, clamped
    assert predicted_wake(late.last_inputs, late.s, late.st) == at(10, 0, day=3)


def test_morning_coffee_switches_the_bedroom_off():
    sim = Sim()
    t = at(7, 0, day=5)  # Saturday
    while t <= at(8, 40, day=5):
        sim.tick(t, focus=t < at(8, 35, day=5), sun=-5)
        t += timedelta(minutes=5)
    assert sim.lights["light.bed"].on  # the ramp ran and the bedroom stays on
    res = sim.tick(at(8, 50, day=5), sun=-3, coffee=True)
    assert not sim.lights["light.bed"].on and "coffee" in res.targets["light.bed"][1]
    sim.tick(at(8, 51, day=5), sun=-3)
    sim.human(at(9, 0, day=5), "light.bed", True, sun=-2)  # switched on again by hand: stays on
    sim.tick(at(9, 5, day=5), sun=-2)
    assert sim.lights["light.bed"].on


def test_settled_at_the_desk_does_not_apply_in_the_evening():
    from dataclasses import replace
    sim = Sim()
    sim.s = replace(sim.s, desk_settled_min=10, desk_settled_until=None)
    sim.tick(at(18), sun=-10)
    sim.sensors["binary_sensor.desk"] = True
    for m in (5, 20, 40):
        sim.tick(at(18, m), sun=-10)
    assert sim.lights["light.lamp"].on and sim.lights["light.tree"].on


def test_desk_light_follows_the_curve_colour_but_not_its_brightness():
    from engine.config import rooms_from_list as rfl

    rooms = rfl([{"room_id": "office", "kind": "desk", "presence_sensor": "binary_sensor.desk", "lux_sensor": "sensor.desk_lux",
                  "lights": [{"entity_id": "light.wled", "colour_companions": True, "companions": ["light.wled_seg"]}]}])
    st = EngineState()
    sensors = {"binary_sensor.desk": True, "sensor.desk_lux": 10.0}

    def run(now, light, sun):
        return step(rooms, Settings(), CurveSettings(), Inputs(now=now, sun_elevation=sun, sun_rising=now.hour < 12, home=True,
                    focus=False, beamer=False, sunrise_full=None, lights={"light.wled": light}, sensors=sensors), st)

    res = run(at(10), LightState(on=False, kelvin=None), 10)
    cmd = res.commands[0]
    assert cmd.look.on and cmd.look.brightness == 100 and cmd.look.kelvin == kelvin(at(10), 10, CurveSettings())
    # later, warmer curve: only the colour changes, the brightness (presence's) stays
    res = run(at(16, 30), LightState(on=True, brightness=40, kelvin=cmd.look.kelvin), -3)
    assert res.commands and res.commands[0].look.brightness is None and res.commands[0].look.kelvin < cmd.look.kelvin


def test_projection_finds_the_next_change_without_touching_the_live_state():
    from dataclasses import replace

    from engine.project import project

    sim = Sim()
    sim.daylight = 8.2
    sim.s = replace(sim.s, desk_settled_min=10)
    sim.sensors["binary_sensor.desk"] = True
    sim.tick(at(11), sun=5)
    assert sim.lights["light.lamp"].on
    before = repr(sim.st)
    out = project(ROOMS, sim.s, CurveSettings(), replace(sim.last_inputs, lights=dict(sim.lights)), sim.st, 50.78, 6.08,
                  hours=8)
    assert repr(sim.st) == before  # a copy was used
    first = out["events"][0]
    assert first["time"].startswith("2026-12-02T11:10") and set(first["off"]) >= {"light.lamp", "light.tree"}
    assert any(m == "evening" for _, m in out["modes"])  # the sun sets within 8 h
    lamp = out["levels"]["light.lamp"]
    assert lamp[0][1] > 0 and lamp[-1][1] > 0  # on now, back on in the evening
    assert any(lv == 0 for _, lv in lamp)       # off in between: the settled fade, planned
    assert all(a < b for (a, _), (b, _) in zip(lamp, lamp[1:], strict=False))


def test_adoption_waits_for_lights_that_come_up_late():
    sim = Sim(light_lamp=LightState(available=False))
    sim.daylight = 8.2
    sim.st = EngineState(adopt=True)
    sim.tick(at(10), sun=5)
    assert "light.lamp" in sim.st.adopt_pending
    sim.lights["light.lamp"] = LightState(on=True, brightness=100, kelvin=4000)
    sim.tick(at(10, 1), sun=5)
    assert "light.lamp" in sim.st.rooms["living"].auto_on and not sim.st.adopt_pending


def test_desk_lights_that_presence_wants_on_are_ours_and_go_off_after_desk_hours():
    from dataclasses import replace

    sim = Sim(light_bar=LightState(on=True, brightness=100, color_temp=False))  # on before the controller (e.g. a restart)
    sim.s = replace(sim.s, desk_until=time(17, 0))
    sim.sensors["binary_sensor.desk"] = True
    sim.sensors["sensor.desk_lux"] = 10.0
    sim.tick(at(16, 50), sun=-2)
    assert "light.bar" in sim.st.rooms["office"].auto_on
    sim.tick(at(17, 1), sun=-4)
    assert not sim.lights["light.bar"].on


def test_adoption_follows_the_journal():
    sim = Sim(light_hall=LightState(on=True, brightness=100, kelvin=4000), light_lamp=LightState(on=True, brightness=40, kelvin=4000))
    sim.daylight = 8.2
    # the lamp is wanted in dark season, but a person switched it on last; the hall light was set by a scene
    sim.st = EngineState(adopt=True, adopt_hint={"light.lamp": False, "light.hall": True})
    sim.tick(at(11), sun=5)
    assert "light.lamp" not in sim.st.rooms["living"].auto_on
    assert "light.hall" in sim.st.rooms["entrance"].auto_on  # a motion light again
    sim.tick(at(11, 30), sun=5)
    assert not sim.lights["light.hall"].on  # no motion since the start: off after the usual delay


def test_a_light_a_scene_switched_on_becomes_ours():
    sim = Sim()
    sim.human(at(11), "light.twinkly", True, scene=True, sun=5)
    assert "light.twinkly" in sim.st.rooms["living"].auto_on


def test_our_light_follows_the_curve_even_when_far_off_it():
    sim = Sim()
    sim.daylight = 8.2
    sim.tick(at(11), sun=5)
    k = sim.lights["light.lamp"].kelvin
    sim.lights["light.lamp"] = LightState(on=True, brightness=100, kelvin=k + 1200)  # e.g. a WLED segment left cold
    res = sim.tick(at(11, 5), sun=5)
    assert any(c.entity_id == "light.lamp" and c.look.kelvin is not None and abs(c.look.kelvin - k) < 200 for c in res.commands)


def _desk_sim(**kw):
    from dataclasses import replace

    from engine.config import rooms_from_list as rfl

    sim = Sim()
    sim.daylight = 12.0
    rooms = rfl([{"room_id": "office", "kind": "desk", "presence_sensor": "binary_sensor.desk", "lux_sensor": "sensor.desk_lux",
                  "activity_sensor": "sensor.pc", "lights": [{"entity_id": "light.bar", "follow_curve": False},
                                                             {"entity_id": "light.plug", "follow_curve": False, "on_delay_s": 120}]}])
    global ROOMS
    old, ROOMS = ROOMS, rooms
    sim.s = replace(sim.s, **kw)
    sim.sensors.update({"binary_sensor.desk": False, "sensor.desk_lux": 10.0, "sensor.pc": False})
    return sim, old


def test_input_on_the_computer_switches_the_desk_on_at_once_and_skips_the_delay():
    global ROOMS
    sim, old = _desk_sim()
    try:
        sim.tick(at(10), sun=5)
        assert not sim.lights["light.bar"].on
        sim.sensors["sensor.pc"] = True  # a key press; the presence sensor has not noticed yet
        sim.tick(at(10, 0) + timedelta(seconds=5), sun=5)
        assert sim.lights["light.bar"].on and sim.lights["light.plug"].on  # the plug skips its 120 s delay
        sim.tick(at(10, 3), sun=5)  # the hold ran out and the presence sensor never saw anyone
        sim.tick(at(10, 10), sun=5)
        assert not sim.lights["light.bar"].on  # leaving is still the presence sensor's call
    finally:
        ROOMS = old


def test_quick_return_goes_straight_back_to_the_level():
    global ROOMS
    sim, old = _desk_sim(desk_ramp_s=3)
    try:
        sim.sensors["binary_sensor.desk"] = True
        sim.tick(at(10), sun=5)
        sim.sensors["binary_sensor.desk"] = False
        sim.tick(at(10, 1), sun=5)
        sim.tick(at(10, 3), sun=5)  # fading
        assert sim.lights["light.bar"].brightness < 100
        sim.sensors["binary_sensor.desk"] = True
        res = sim.tick(at(10, 3) + timedelta(seconds=20), sun=5)
        assert sim.lights["light.bar"].brightness == 100
        assert any(c.entity_id == "light.bar" and c.look.transition == 3 for c in res.commands)
    finally:
        ROOMS = old


# ----------------------------------------------------------------------------- sleep routine

def _rrun(sim, start, end, step_s=60, watch="light.lamp", **kw):
    """Tick every step_s; returns (time, brightness of `watch` after that tick, 0 = off)."""
    t, out = start, []
    while t < end:
        sim.tick(t, **kw)
        ls = sim.lights[watch]
        out.append((t, (ls.brightness or 0) if ls.on else 0))
        t += timedelta(seconds=step_s)
    return out


def test_routine_morning_fades_in_non_linearly_then_all_on_then_hands_over():
    sim = Sim()
    assert sim.tick(at(6, 50, day=3), focus=True, routine=True).mode is Mode.SLEEP
    assert sim.tick(at(7, 0, day=3), focus=True, routine=True).mode is Mode.WAKE  # whatever the Focus says
    _rrun(sim, at(7, 0, day=3), at(7, 15, day=3), focus=True, routine=True)
    b = sim.lights["light.bed"].brightness
    assert sim.lights["light.bed"].on and b < 20  # halfway through the fade, only ~13 %: a slow start
    _rrun(sim, at(7, 15, day=3), at(7, 31, day=3), focus=True, routine=True)
    for e in ("light.bed", "light.lamp", "light.tree", "light.hall"):
        assert sim.lights[e].on and sim.lights[e].brightness == 100, e
    assert not sim.lights["light.twinkly"].on  # off_at window: it stays out
    assert not sim.lights["light.bar"].on  # desk lights follow presence
    assert sim.tick(at(7, 59, day=3), focus=False, routine=True).mode is Mode.WAKE
    # bright season: the day wants none of them (someone sits at the desk, so no desk_away), so they fade out over 15 min
    sim.sensors["binary_sensor.desk"] = True
    _rrun(sim, at(8, 0, day=3), at(8, 8, day=3), routine=True, sun=5)
    assert 20 < sim.lights["light.lamp"].brightness < 80
    _rrun(sim, at(8, 8, day=3), at(8, 17, day=3), routine=True, sun=5)
    assert not any(sim.lights[e].on for e in ("light.bed", "light.lamp", "light.tree", "light.hall"))


def test_routine_handover_keeps_what_the_dark_season_wants():
    sim = Sim()
    sim.daylight = 8.0
    _rrun(sim, at(7, 0, day=3), at(7, 40, day=3), focus=True, routine=True)
    _rrun(sim, at(8, 0, day=3), at(8, 20, day=3), routine=True, sun=2)
    assert sim.lights["light.lamp"].on and sim.lights["light.tree"].on  # dull lights
    assert not sim.lights["light.bed"].on


def test_routine_off_keeps_the_old_morning():
    sim = Sim()
    assert sim.tick(at(7, 0, day=3), focus=True).mode is Mode.WAKE  # 30 min lead before the 07:30 - 08:30 ramp
    sim.tick(at(7, 45, day=3), focus=True)
    assert sim.lights["light.bed"].brightness < 30 and not sim.lights["light.lamp"].on


def test_routine_bedtime_fades_everything_out_by_23():
    sim = Sim(light_lamp=LightState(on=True, brightness=80, kelvin=2700, min_kelvin=1500),
              light_bar=LightState(on=True, brightness=100, color_temp=False))
    levels = _rrun(sim, at(22, 0), at(23, 1), routine=True)
    bs = [b for _, b in levels]
    assert bs == sorted(bs, reverse=True)  # only ever down
    half = dict(levels)[at(22, 30)]
    assert 10 < half < 35  # non-linear: below half of 80 at half time
    assert not sim.lights["light.lamp"].on and not sim.lights["light.bar"].on
    assert sim.lights["light.lamp"].kelvin <= 2100 or not sim.lights["light.lamp"].on
    # the hall still works as a nightlight
    sim.sensors["binary_sensor.motion"] = True
    sim.tick(at(23, 30), routine=True)
    assert sim.lights["light.hall"].on and sim.lights["light.hall"].brightness == 5


def test_routine_sleep_focus_at_wind_down_lets_the_fade_run():
    # the iPhone's Sleep Focus starts with Wind Down (here 22:00); with the routine on it must not switch all off
    sim = Sim(light_lamp=LightState(on=True, brightness=80, kelvin=2700, min_kelvin=1500))
    levels = _rrun(sim, at(22, 0), at(22, 31), routine=True, focus=True)
    assert sim.tick(at(22, 31), routine=True, focus=True).mode is not Mode.SLEEP
    assert sim.lights["light.lamp"].on and 10 < dict(levels)[at(22, 30)] < 35
    assert sim.tick(at(23, 1), routine=True, focus=True).mode is Mode.SLEEP


def test_routine_bedtime_asks_and_a_short_hand_off_resumes_the_fade():
    sim = Sim()
    _rrun(sim, at(22, 0), at(23, 5), routine=True)
    res = sim.human(at(23, 10), "light.lamp", True, routine=True)
    assert res.ask == ["living"]
    rs = sim.st.rooms["living"]
    rs.manual_since, rs.manual_hold_min = at(23, 11), 10  # the answer "10 min" from the phone
    _rrun(sim, at(23, 11), at(23, 21), routine=True)
    assert sim.lights["light.lamp"].on and sim.lights["light.lamp"].brightness == 50  # left alone
    _rrun(sim, at(23, 21), at(23, 30), routine=True)
    assert 0 < sim.lights["light.lamp"].brightness < 50  # slowly dimming again
    _rrun(sim, at(23, 30), at(23, 38), routine=True)
    assert not sim.lights["light.lamp"].on


def test_routine_bedtime_without_an_answer_is_the_usual_hand_off():
    sim = Sim()
    _rrun(sim, at(22, 0), at(23, 5), routine=True)
    sim.human(at(23, 10), "light.lamp", True, routine=True)
    _rrun(sim, at(23, 11), at(23, 50), step_s=300, routine=True)
    assert sim.lights["light.lamp"].on and sim.lights["light.lamp"].brightness == 50
    assert sim.human(at(23, 55), "light.lamp", False, routine=True).ask == []  # switching off: nothing to ask


def test_routine_scene_during_the_fade_restarts_it_from_the_scene():
    sim = Sim(light_lamp=LightState(on=True, brightness=80, kelvin=2700))
    _rrun(sim, at(22, 0), at(22, 50), routine=True)
    sim.lights["light.lamp"] = LightState(on=True, brightness=90, kelvin=4000)
    res = sim.tick(at(22, 50), foreign=["light.lamp"], scenes={"light.lamp": "scene.bright"}, routine=True)
    assert res.ask == []
    _rrun(sim, at(22, 51), at(23, 1), routine=True)
    assert sim.lights["light.lamp"].on  # fades over at least 15 min from the scene
    _rrun(sim, at(23, 1), at(23, 7), routine=True)
    assert not sim.lights["light.lamp"].on
