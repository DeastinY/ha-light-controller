"""Load the integration into a test Home Assistant: shadow mode switches nothing, live mode does."""

import json

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed, async_mock_service

DOMAIN = "light_controller"
CONFIG = {
    "rooms": [
        {"room_id": "hall", "name": "Hall", "kind": "passage", "motion_sensor": "binary_sensor.hall_motion",
         "lux_sensor": "sensor.hall_lux", "lights": [{"entity_id": "light.hall"}]},
        {"room_id": "living", "name": "Living room", "kind": "ambient",
         "lights": [{"entity_id": "light.lamp", "on_in": ["evening"]}]},
    ],
    "inputs": {"person": "person.me", "focus": "binary_sensor.focus", "beamer": "media_player.beamer", "sun": "sun.sun",
               "sunrise_helpers": {}},
}
LIGHT = {"supported_color_modes": ["color_temp"], "min_color_temp_kelvin": 2000, "max_color_temp_kelvin": 6500}


async def _setup(hass: HomeAssistant, entry: MockConfigEntry | None = None) -> MockConfigEntry:
    hass.states.async_set("light.hall", "off", LIGHT)
    hass.states.async_set("light.lamp", "off", LIGHT)
    hass.states.async_set("binary_sensor.hall_motion", "off")
    hass.states.async_set("sensor.hall_lux", "3")
    hass.states.async_set("person.me", "home")
    hass.states.async_set("binary_sensor.focus", "off")
    hass.states.async_set("media_player.beamer", "off")
    hass.states.async_set("sun.sun", "below_horizon", {"elevation": -20, "rising": False})
    entry = entry or MockConfigEntry(domain=DOMAIN, data={"config": json.dumps(CONFIG)}, unique_id=DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_shadow_then_live(hass: HomeAssistant, freezer) -> None:
    freezer.move_to("2026-12-02 19:00:00+01:00")
    await hass.config.async_set_time_zone("Europe/Berlin")
    on = async_mock_service(hass, "light", "turn_on")
    await _setup(hass)

    mode = hass.states.get("sensor.light_controller_mode")
    assert mode is not None and mode.state == "evening"
    status = hass.states.get("sensor.light_controller_living_room_status")
    assert status.attributes["live"] is False
    assert any("(shadow)" in d and "light.lamp on" in d for d in status.attributes["decisions"])
    assert on == []  # shadow: nothing switched

    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.light_controller_living_room_live"}, blocking=True)
    hass.states.async_set("sensor.hall_lux", "4")  # any watched change triggers a tick
    await hass.async_block_till_done()
    freezer.tick(2)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert any(c.data["entity_id"] == "light.lamp" for c in on)
    assert not any(c.data["entity_id"] == "light.hall" for c in on)  # hall is still in shadow mode


async def test_unload(hass: HomeAssistant) -> None:
    entry = await _setup(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_manual_change_is_journaled(hass: HomeAssistant, freezer) -> None:
    from homeassistant.core import Context

    freezer.move_to("2026-12-02 19:00:00+01:00")
    await hass.config.async_set_time_zone("Europe/Berlin")
    events = []
    hass.bus.async_listen("light_controller_override", lambda e: events.append(e.data))
    entry = await _setup(hass)
    hass.states.async_set("light.lamp", "on", {**LIGHT, "brightness": 128, "color_temp_kelvin": 2700},
                          context=Context(user_id="someone"))
    await hass.async_block_till_done()
    freezer.tick(2)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert events and events[0]["light"] == "light.lamp" and events[0]["kind"] == "human"
    assert events[0]["mode"] == "evening" and events[0]["target"] == "on"
    status = hass.states.get("sensor.light_controller_living_room_status")
    assert status.state == "manual"
    assert hass.states.get("sensor.light_controller_suggestions") is not None
    await hass.config_entries.async_unload(entry.entry_id)


async def test_journal_endpoint(hass: HomeAssistant, hass_client) -> None:
    from homeassistant.core import Context

    entry = await _setup(hass)
    hass.states.async_set("light.lamp", "on", {**LIGHT, "brightness": 128}, context=Context(user_id="someone"))
    await hass.async_block_till_done()
    await hass.async_add_executor_job(entry.runtime_data.journal._flush)
    entry.runtime_data._tick()
    client = await hass_client()
    resp = await client.get("/api/light_controller/journal/overrides?days=0")
    assert resp.status == 200
    assert "light.lamp" in await resp.text()
    assert (await client.get("/api/light_controller/journal/secrets")).status == 404
    await hass.config_entries.async_unload(entry.entry_id)


async def test_panel_websocket_overview_journal_and_learning(hass, hass_ws_client):
    entry = await _setup(hass)
    client = await hass_ws_client(hass)
    await client.send_json({"id": 1, "type": "light_controller/overview"})
    ov = (await client.receive_json())["result"]
    assert ov["mode"] and ov["ladder"] and sum(r["hit"] for r in ov["ladder"]) == 1
    assert {r["room_id"] for r in ov["rooms"]} and all(lt["text"] for r in ov["rooms"] for lt in r["lights"])
    assert all(r["live_entity"].startswith("switch.light_controller_") for r in ov["rooms"])
    assert all(lt["control"] == "shadow" and lt["can"] for r in ov["rooms"] for lt in r["lights"])  # rooms start in shadow
    assert ov["modifiers"] and any(k == "Sun" for k, _ in ov["context"]) and "flags" in ov and "today" in ov
    await hass.async_block_till_done()  # the look-ahead runs in the executor after the first tick
    await client.send_json({"id": 2, "type": "light_controller/overview"})
    r9 = await client.receive_json()
    assert "result" in r9, r9
    nx = r9["result"]["next"]
    assert nx is not None and "events" in nx and nx["assumes"]
    await client.send_json({"id": 3, "type": "light_controller/journal", "hours": 24})
    jr = (await client.receive_json())["result"]
    assert jr["modes"] and jr["modes"][0]["why"]
    await client.send_json({"id": 4, "type": "light_controller/learning"})
    ln = (await client.receive_json())["result"]
    assert isinstance(ln["total"], int) and isinstance(ln["suggestions"], list)
    assert "light-controller" in hass.data["frontend_panels"]
    await hass.config_entries.async_unload(entry.entry_id)
    assert "light-controller" not in hass.data["frontend_panels"]


async def test_switching_off_during_a_fade_is_a_person_not_an_echo(hass: HomeAssistant, freezer) -> None:
    from datetime import time

    freezer.move_to("2026-12-02 19:00:00+01:00")
    await hass.config.async_set_time_zone("Europe/Berlin")
    async_mock_service(hass, "light", "turn_on")
    cfg = {**CONFIG, "settings": {"early_full": "06:20", "early_days": ["mon"], "early_fade_in_min": 8}}
    entry = MockConfigEntry(domain=DOMAIN, data={"config": json.dumps(cfg)}, unique_id=DOMAIN)
    await _setup(hass, entry)
    s = entry.runtime_data.settings
    assert s.early_full == time(6, 20) and s.early_days == frozenset({"mon"}) and s.early_fade_in_min == 8

    async def settle() -> None:
        await hass.async_block_till_done()
        freezer.tick(2)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.light_controller_living_room_live"}, blocking=True)
    await settle()  # the controller has now asked for the lamp to be on
    status = "sensor.light_controller_living_room_status"
    hass.states.async_set("light.lamp", "on", {**LIGHT, "brightness": 128, "color_temp_kelvin": 2700})  # the light reports in
    await settle()
    assert hass.states.get(status).state == "auto"
    hass.states.async_set("light.lamp", "off", LIGHT)  # wall switch, seconds after our command
    await settle()
    assert hass.states.get(status).state == "manual"
    await hass.config_entries.async_unload(entry.entry_id)


async def test_history_and_plan(hass: HomeAssistant, hass_ws_client, freezer) -> None:
    from homeassistant.util import dt as dt_util
    real = dt_util.utcnow()
    freezer.move_to("2030-12-09 10:00:00+01:00")
    await hass.config.async_set_time_zone("Europe/Berlin")
    hass.config.latitude, hass.config.longitude = 50.8, 6.1
    async_mock_service(hass, "light", "turn_on")
    await _setup(hass)
    hass.states.async_set("light.lamp", "on", {**LIGHT, "brightness": 128, "color_temp_kelvin": 2700})
    await hass.async_block_till_done()
    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    freezer.move_to(real)  # the test login token was made at the real time and must not look expired
    ws = await hass_ws_client(hass)
    await ws.send_json({"id": 1, "type": "light_controller/history_days"})
    days = (await ws.receive_json())["result"]
    assert "2030-12-09" in days["days"]
    await ws.send_json({"id": 2, "type": "light_controller/history", "date": "2030-12-09"})
    day = (await ws.receive_json())["result"]
    assert day["lights"]["light.lamp"][10 * 60 + 1] == [50, 2700]
    assert day["ctx"]["You home"][10 * 60 + 1] is True

    await ws.send_json({"id": 3, "type": "light_controller/simulate", "date": "2026-12-08"})
    plan = (await ws.receive_json())["result"]
    assert len(plan["modes"]) == 1440 and plan["modes"][12 * 60] == "dull"  # December: dark season
    assert plan["daylight_h"] < 10
    await ws.send_json({"id": 4, "type": "light_controller/simulate", "date": "2027-06-15"})
    assert (await ws.receive_json())["result"]["modes"][12 * 60] == "day"

    old = {"date": "2026-12-01", "lights": {"light.lamp": [0] * 1440}, "modes": [None] * 1440, "ctx": {}, "ov": []}
    await ws.send_json({"id": 5, "type": "light_controller/import_history", "days": [old, {**old, "date": "2030-12-09"}],
                         "overwrite": True})
    assert (await ws.receive_json())["result"]["stored"] == ["2026-12-01"]  # never today
    await ws.send_json({"id": 6, "type": "light_controller/history", "date": "2026-12-01"})
    assert (await ws.receive_json())["result"]["lights"]["light.lamp"][0] == 0


async def test_same_command_is_not_hammered(hass: HomeAssistant, freezer) -> None:
    freezer.move_to("2026-12-02 19:00:00+01:00")
    await hass.config.async_set_time_zone("Europe/Berlin")
    on = async_mock_service(hass, "light", "turn_on")  # the lamp never reports back on
    await _setup(hass)
    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.light_controller_living_room_live"}, blocking=True)
    for _ in range(6):  # six ticks within 30 s
        hass.states.async_set("sensor.hall_lux", str(_ + 5))
        await hass.async_block_till_done()
        freezer.tick(5)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert sum(c.data["entity_id"] == "light.lamp" for c in on) == 1
    freezer.tick(61)
    hass.states.async_set("sensor.hall_lux", "20")
    await hass.async_block_till_done()
    freezer.tick(1)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert sum(c.data["entity_id"] == "light.lamp" for c in on) == 2  # after a minute it tries again


async def test_ownership_survives_a_reload(hass: HomeAssistant, freezer, hass_storage) -> None:
    freezer.move_to("2026-12-02 19:00:00+01:00")
    await hass.config.async_set_time_zone("Europe/Berlin")
    async_mock_service(hass, "light", "turn_on")
    entry = await _setup(hass)
    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.light_controller_living_room_live"}, blocking=True)
    await hass.async_block_till_done()
    freezer.tick(2)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert "light.lamp" in entry.runtime_data.state.rooms["living"].auto_on
    hass.states.async_set("light.lamp", "on", {**LIGHT, "brightness": 255, "color_temp_kelvin": 2700})
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert hass_storage["light_controller.rooms"]["data"]["rooms"]["living"]["auto_on"] == ["light.lamp"]
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    st = entry.runtime_data.state
    assert "light.lamp" in st.rooms["living"].auto_on  # restored from the store
    await hass.config_entries.async_unload(entry.entry_id)


async def test_first_start_without_a_store_adopts(hass: HomeAssistant, freezer) -> None:
    import pathlib

    for name in ("decisions", "overrides"):  # the test config dir is shared: no journal hints from other tests
        pathlib.Path(hass.config.path("light_controller", f"{name}.jsonl")).unlink(missing_ok=True)
    freezer.move_to("2026-12-02 19:00:00+01:00")
    await hass.config.async_set_time_zone("Europe/Berlin")
    hass.states.async_set("light.lamp", "on", {**LIGHT, "brightness": 255, "color_temp_kelvin": 2700})
    entry = MockConfigEntry(domain=DOMAIN, data={"config": json.dumps(CONFIG)}, unique_id=DOMAIN)
    entry.add_to_hass(hass)
    hass.states.async_set("light.hall", "off", LIGHT)
    hass.states.async_set("binary_sensor.hall_motion", "off")
    hass.states.async_set("sensor.hall_lux", "3")
    hass.states.async_set("person.me", "home")
    hass.states.async_set("binary_sensor.focus", "off")
    hass.states.async_set("media_player.beamer", "off")
    hass.states.async_set("sun.sun", "below_horizon", {"elevation": -20, "rising": False})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    st = entry.runtime_data.state
    assert "light.lamp" in st.rooms["living"].auto_on and not st.adopt
    await hass.config_entries.async_unload(entry.entry_id)


async def test_wled_colour_goes_to_the_segments(hass: HomeAssistant, freezer) -> None:
    from custom_components.light_controller.controller import kelvin_of_rgb

    assert kelvin_of_rgb([255, 206, 166]) == 4000 and kelvin_of_rgb([255, 0, 0]) is None
    freezer.move_to("2026-12-02 19:00:00+01:00")
    await hass.config.async_set_time_zone("Europe/Berlin")
    on = async_mock_service(hass, "light", "turn_on")
    cfg = {**CONFIG, "rooms": [{"room_id": "living", "name": "Living room", "kind": "ambient", "lights": [
        {"entity_id": "light.lamp", "on_in": ["evening"], "companions": ["light.seg"], "colour_companions": True}]}]}
    hass.states.async_set("light.seg", "off", {"supported_color_modes": ["rgb"]})
    entry = MockConfigEntry(domain=DOMAIN, data={"config": json.dumps(cfg)}, unique_id=DOMAIN)
    hass.states.async_set("light.lamp", "off", {"supported_color_modes": ["brightness"]})
    await _setup(hass, entry)
    hass.states.async_set("light.lamp", "off", {"supported_color_modes": ["brightness"]})
    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.light_controller_living_room_live"}, blocking=True)
    hass.states.async_set("sensor.hall_lux", "4")
    await hass.async_block_till_done()
    freezer.tick(2)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    main = [c.data for c in on if c.data["entity_id"] == "light.lamp"]
    seg = [c.data for c in on if c.data["entity_id"] == ["light.seg"]]
    assert main and "color_temp_kelvin" not in main[-1]
    assert seg and "color_temp_kelvin" in seg[-1]
    await hass.config_entries.async_unload(entry.entry_id)


async def test_desk_sitting_since_survives_a_restart(hass: HomeAssistant, freezer, hass_storage) -> None:
    from datetime import datetime

    freezer.move_to("2026-12-02 11:00:00+01:00")
    await hass.config.async_set_time_zone("Europe/Berlin")
    cfg = {**CONFIG, "rooms": [*CONFIG["rooms"], {"room_id": "office", "name": "Office", "kind": "desk",
                                                    "presence_sensor": "binary_sensor.desk", "lights": [{"entity_id": "light.bar"}]}]}
    hass.states.async_set("binary_sensor.desk", "on")
    hass.states.async_set("light.bar", "off", {"supported_color_modes": ["brightness"]})
    entry = MockConfigEntry(domain=DOMAIN, data={"config": json.dumps(cfg)}, unique_id=DOMAIN)
    await _setup(hass, entry)
    since = entry.runtime_data.state.rooms["office"].occupied_since
    assert since is not None
    assert await hass.config_entries.async_unload(entry.entry_id)
    freezer.move_to("2026-12-02 11:20:00+01:00")
    hass.states.async_remove("binary_sensor.desk")  # a restart: the state comes back with a new last_changed
    hass.states.async_set("binary_sensor.desk", "on")
    assert hass.states.get("binary_sensor.desk").last_changed > since
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.state.rooms["office"].occupied_since == since
    assert isinstance(since, datetime)
    await hass.config_entries.async_unload(entry.entry_id)


async def test_sleep_routine_asks_on_the_phone_and_the_answer_sets_the_hand_off(hass: HomeAssistant, freezer) -> None:
    from homeassistant.core import Context

    freezer.move_to("2026-12-02 23:10:00+01:00")
    await hass.config.async_set_time_zone("Europe/Berlin")
    sent = async_mock_service(hass, "notify", "mobile_app_me")
    cfg = {**CONFIG, "inputs": {**CONFIG["inputs"], "notify": "notify.mobile_app_me"}}
    entry = MockConfigEntry(domain=DOMAIN, data={"config": json.dumps(cfg)}, unique_id=DOMAIN)
    await _setup(hass, entry)
    for sw in ("switch.light_controller_sleep_routine", "switch.light_controller_living_room_live"):
        await hass.services.async_call("switch", "turn_on", {"entity_id": sw}, blocking=True)
    await hass.async_block_till_done()
    hass.states.async_set("light.lamp", "on", {**LIGHT, "brightness": 128, "color_temp_kelvin": 2700},
                          context=Context(user_id="someone"))
    await hass.async_block_till_done()
    freezer.tick(2)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(sent) == 1
    actions = [a["action"] for a in sent[0].data["data"]["actions"]]
    assert actions == ["LC_HOLD|10|living", "LC_HOLD|60|living", "LC_HOLD|0|living"]

    c = entry.runtime_data
    hass.bus.async_fire("mobile_app_notification_action", {"action": "LC_HOLD|10|living"})
    await hass.async_block_till_done()
    assert c.state.rooms["living"].manual_hold_min == 10
