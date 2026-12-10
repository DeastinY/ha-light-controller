"""Download the history and logbook the replay needs into local/ (never committed).

usage: python tools/fetch_history.py local/rooms.json DAYS
needs HA_URL and a token in ~/.config/hass_token (or HA_TOKEN).
"""

from __future__ import annotations

import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom_components" / "light_controller"))
from engine.config import rooms_from_list, sensor_entities  # noqa: E402

URL = os.environ["HA_URL"]  # e.g. https://homeassistant.local:8123
TOKEN = os.environ.get("HA_TOKEN") or Path("~/.config/hass_token").expanduser().read_text().strip()


def get(path: str):
    req = urllib.request.Request(URL + path, headers={"Authorization": "Bearer " + TOKEN})
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.load(r)


def main() -> None:
    cfg = json.loads(Path(sys.argv[1]).read_text())
    days = int(sys.argv[2]) if len(sys.argv) > 2 else 14
    rooms = rooms_from_list(cfg["rooms"])
    inp = cfg["inputs"]
    lights = [lc.entity_id for r in rooms for lc in r.lights]
    coffee = inp.get("coffee") or []
    others = sorted(sensor_entities(rooms) | {inp["person"], inp["focus"], inp["beamer"], inp["sun"]}
                    | set([coffee] if isinstance(coffee, str) else coffee))
    end = datetime.now(UTC)
    start = end - timedelta(days=days)
    q = lambda ents: urllib.parse.urlencode({  # noqa: E731
        "filter_entity_id": ",".join(ents), "end_time": end.isoformat(), "significant_changes_only": "0"})
    hist = get(f"/api/history/period/{start.isoformat()}?{q(lights + others)}")
    out_states: dict[str, list] = {}
    for series in hist:
        if not series:
            continue
        eid = series[0]["entity_id"]
        keep = ("brightness", "color_temp_kelvin", "supported_color_modes", "min_color_temp_kelvin",
                "max_color_temp_kelvin", "elevation", "rising", "entity_id")
        out_states[eid] = [{"t": x["last_updated"], "s": x["state"],
                            "a": {k: v for k, v in x.get("attributes", {}).items() if k in keep}} for x in series]
    book = []
    want = set(lights) | {c for r in rooms for lt in r.lights for c in lt.companions}
    # group members (light.bedroom_light -> bulbs) show up in the logbook under their own ids
    for r in rooms:
        for lc in r.lights:
            for x in out_states.get(lc.entity_id, [])[:1]:
                want |= set(x["a"].get("entity_id") or [])
    day = start
    while day < end:
        nxt = min(day + timedelta(days=1), end)
        for e in get(f"/api/logbook/{day.isoformat()}?" + urllib.parse.urlencode({"end_time": nxt.isoformat()})):
            if e.get("entity_id") in want:
                book.append({k: e.get(k) for k in ("when", "entity_id", "state", "context_user_id", "context_event_type",
                                                    "context_domain", "context_service", "context_entity_id", "context_name")})
        day = nxt
    # the recorder keeps no brightness/colour attributes: take the capabilities from the live states
    caps = {}
    for x in get("/api/states"):
        if x["entity_id"] in lights:
            a = x["attributes"]
            caps[x["entity_id"]] = {k: a.get(k) for k in ("supported_color_modes", "min_color_temp_kelvin", "max_color_temp_kelvin")}
    out = Path("local") / f"history-{end:%Y%m%d}-{days}d.json"
    out.write_text(json.dumps({"start": start.isoformat(), "end": end.isoformat(), "states": out_states, "logbook": book,
                               "caps": caps}))
    print(out, {k: len(v) for k, v in out_states.items()}, "logbook", len(book))


if __name__ == "__main__":
    main()
