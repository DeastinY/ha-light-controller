"""Light history: one compact record per day, independent of the recorder.

The recorder keeps about ten days and, for many lights, only on/off. The controller samples every managed light once a
minute (on/off, brightness, colour temperature), together with the mode, the inputs and every override, and keeps one
gzip'd JSON file per day in <config>/light_controller/history/ (default: 400 days).

Day record:
  {"date": "2026-12-07", "v": 1,
   "names":  {entity: friendly name},
   "lights": {entity: [per minute: null = no data | -1 = unavailable | 0 = off | [brightness %, kelvin|null]]},
   "modes":  [per minute: mode or null],
   "ctx":    {input name: [per minute: true | false | null]},
   "ov":     [[minute, entity, kind, who, "on"|"off", scene or "", mode, why], ...]}
"""

from __future__ import annotations

import gzip
import json
import logging
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_change
from homeassistant.util import dt as dt_util

from .const import DOMAIN

if TYPE_CHECKING:
    from .controller import Controller

_LOGGER = logging.getLogger(__name__)
MINUTES = 1440
FLUSH_EVERY_MIN = 10


def empty_day(d: date) -> dict[str, Any]:
    return {"date": d.isoformat(), "v": 1, "names": {}, "lights": {}, "modes": [None] * MINUTES, "ctx": {}, "ov": []}


class History:
    def __init__(self, hass: HomeAssistant, controller: Controller, keep_days: int = 400) -> None:
        self.hass = hass
        self.c = controller
        self.keep_days = keep_days
        self.dir = Path(hass.config.path(DOMAIN, "history"))
        self.today: dict[str, Any] | None = None
        self._unsubs: list[CALLBACK_TYPE] = []
        self._dirty = 0

    def path(self, d: date | str) -> Path:
        return self.dir / f"{d if isinstance(d, str) else d.isoformat()}.json.gz"

    # ------------------------------------------------------------------ lifecycle

    async def async_start(self) -> None:
        today = dt_util.now().date()
        self.today = await self.hass.async_add_executor_job(self._read, today) or empty_day(today)
        await self.hass.async_add_executor_job(self._prune)
        self._unsubs.append(async_track_time_change(self.hass, self._sample_cb, second=5))  # every minute
        self.sample(dt_util.now())

    async def async_stop(self) -> None:
        for u in self._unsubs:
            u()
        self._unsubs.clear()
        if self.today is not None:
            day = self.today
            await self.hass.async_add_executor_job(self._write, day)

    # ------------------------------------------------------------------ recording

    def _day(self, now: datetime) -> dict[str, Any]:
        d = now.date()
        if self.today is None or self.today["date"] != d.isoformat():
            if self.today is not None:
                old = self.today
                self.hass.async_add_executor_job(self._write, old)
                self.hass.async_add_executor_job(self._prune)
            self.today = empty_day(d)
        return self.today

    @callback
    def _sample_cb(self, now: datetime) -> None:
        try:
            self.sample(dt_util.as_local(now))
        except Exception:  # history must never break the controller
            _LOGGER.exception("light controller history sample failed")

    @callback
    def sample(self, now: datetime) -> None:
        day = self._day(now)
        m = now.hour * 60 + now.minute
        for eid in self.c.room_of:
            st = self.hass.states.get(eid)
            arr = day["lights"].setdefault(eid, [None] * MINUTES)
            if st is None or st.state in ("unavailable", "unknown"):
                arr[m] = -1
            elif st.state != "on":
                arr[m] = 0
            else:
                b = st.attributes.get("brightness")
                arr[m] = [max(1, round(b / 2.55)) if b is not None else 100, st.attributes.get("color_temp_kelvin")]
            if st is not None:
                day["names"][eid] = st.name
        if self.c.last is not None:
            day["modes"][m] = self.c.last.mode.value
        for name, value in self.c.history_inputs().items():
            day["ctx"].setdefault(name, [None] * MINUTES)[m] = value
        self._dirty += 1
        if self._dirty >= FLUSH_EVERY_MIN:
            self._dirty = 0
            snapshot = json.loads(json.dumps(day))
            self.hass.async_add_executor_job(self._write, snapshot)

    @callback
    def override(self, rec: dict[str, Any], who: str) -> None:
        now = dt_util.now()
        day = self._day(now)
        day["ov"].append([now.hour * 60 + now.minute, rec["light"], rec["kind"], who, rec["to"], rec.get("scene") or "",
                          rec.get("mode") or "", rec.get("why") or ""])

    # ------------------------------------------------------------------ files

    def _write(self, day: dict[str, Any]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.path(day["date"]).with_suffix(".tmp")
        with gzip.open(tmp, "wt") as f:
            json.dump(day, f, separators=(",", ":"))
        tmp.replace(self.path(day["date"]))

    def _read(self, d: date | str) -> dict[str, Any] | None:
        p = self.path(d)
        if not p.exists():
            return None
        try:
            with gzip.open(p, "rt") as f:
                return json.load(f)
        except (OSError, ValueError):
            _LOGGER.warning("unreadable light history file %s", p)
            return None

    def _prune(self) -> None:
        if not self.dir.exists():
            return
        cutoff = (dt_util.now() - timedelta(days=self.keep_days)).date().isoformat()
        for p in self.dir.glob("*.json.gz"):
            if p.name[:10] < cutoff:
                p.unlink(missing_ok=True)

    # ------------------------------------------------------------------ reading (panel)

    def days(self) -> list[str]:
        out = sorted(p.name[:10] for p in self.dir.glob("*.json.gz")) if self.dir.exists() else []
        if self.today is not None and self.today["date"] not in out:
            out.append(self.today["date"])
        return out

    async def async_day(self, d: str) -> dict[str, Any] | None:
        if self.today is not None and self.today["date"] == d:
            return self.today
        return await self.hass.async_add_executor_job(self._read, d)

    async def async_import(self, day: dict[str, Any], overwrite: bool = False) -> bool:
        """Store a day built elsewhere (e.g. from the recorder and the journals). Never replaces today."""
        d = day.get("date")
        if not isinstance(d, str) or len(d) != 10 or (self.today is not None and d == self.today["date"]):
            return False
        if not overwrite and await self.hass.async_add_executor_job(lambda: self.path(d).exists()):
            return False
        day.setdefault("v", 1)
        await self.hass.async_add_executor_job(self._write, day)
        return True
