"""Journal: every override (a person, a scene or another automation changed a light) and every decision is
written to <config>/light_controller/*.jsonl and fired as an event, so behaviour can be reviewed and learned from.
Suggestions are recomputed nightly from the last 30 days of overrides."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_change
from homeassistant.util import dt as dt_util

from .const import DOMAIN, SIGNAL_UPDATE
from .engine.learn import Suggestion, parse_time, suggest

_LOGGER = logging.getLogger(__name__)
KEEP_DAYS = 60
LEARN_DAYS = 30


class Journal:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.dir = Path(hass.config.path(DOMAIN))
        self._buf: dict[str, list[str]] = {"overrides": [], "decisions": [], "modes": []}
        self._unsubs: list[CALLBACK_TYPE] = []
        self.suggestions: list[Suggestion] = []
        self.override_count = 0

    def path(self, name: str) -> Path:
        return self.dir / f"{name}.jsonl"

    async def async_start(self) -> None:
        await self.hass.async_add_executor_job(self._prune)
        self._unsubs.append(async_track_time_change(self.hass, self._flush_cb, second=0))  # every minute
        self._unsubs.append(async_track_time_change(self.hass, self._learn_cb, hour=3, minute=15, second=30))
        await self.async_learn()

    async def async_stop(self) -> None:
        for u in self._unsubs:
            u()
        await self.hass.async_add_executor_job(self._flush)

    # ------------------------------------------------------------------ writing

    @callback
    def override(self, rec: dict[str, Any]) -> None:
        self._buf["overrides"].append(json.dumps(rec, default=str))
        self.override_count += 1
        self.hass.bus.async_fire(f"{DOMAIN}_override", {k: v for k, v in rec.items() if k != "inputs"})

    @callback
    def mode(self, rec: dict[str, Any]) -> None:
        self._buf["modes"].append(json.dumps(rec, default=str))

    @callback
    def decision(self, rec: dict[str, Any]) -> None:
        self._buf["decisions"].append(json.dumps(rec, default=str))

    @callback
    def _flush_cb(self, _now: datetime) -> None:
        if any(self._buf.values()):
            self.hass.async_add_executor_job(self._flush)

    def _flush(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        for name, lines in self._buf.items():
            if lines:
                batch, self._buf[name] = lines, []
                with self.path(name).open("a") as f:
                    f.write("\n".join(batch) + "\n")

    def _prune(self) -> None:
        cutoff = dt_util.now() - timedelta(days=KEEP_DAYS)
        for name in self._buf:
            p = self.path(name)
            if not p.exists():
                continue
            keep = [line for line in p.read_text().splitlines() if line and parse_time(json.loads(line)["time"]) >= cutoff]
            p.write_text("\n".join(keep) + ("\n" if keep else ""))

    # ------------------------------------------------------------------ learning

    def read(self, name: str, days: int) -> list[dict[str, Any]]:
        p = self.path(name)
        if not p.exists():
            return []
        cutoff = dt_util.now() - timedelta(days=days)
        out = []
        for line in p.read_text().splitlines():
            try:
                r = json.loads(line)
                r["time"] = parse_time(r["time"])
            except (ValueError, KeyError):
                continue
            if r["time"] >= cutoff:
                out.append(r)
        return out

    @callback
    def _learn_cb(self, _now: datetime) -> None:
        self.hass.async_create_task(self.async_learn())

    async def async_learn(self) -> None:
        def work() -> list[Suggestion]:
            self._flush()
            return suggest(self.read("overrides", LEARN_DAYS))
        try:
            self.suggestions = await self.hass.async_add_executor_job(work)
        except Exception:  # learning must never break the controller
            _LOGGER.exception("light controller learning failed")
            return
        async_dispatcher_send(self.hass, SIGNAL_UPDATE)
