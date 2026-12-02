"""GET /api/light_controller/journal/<overrides|decisions|modes>?days=N  (needs a HA token): the journal as JSON lines."""

from __future__ import annotations

from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant

from .const import DOMAIN


class JournalView(HomeAssistantView):
    url = f"/api/{DOMAIN}/journal/{{name}}"
    name = f"api:{DOMAIN}:journal"
    requires_auth = True

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass

    async def get(self, request: web.Request, name: str) -> web.Response:
        if name not in ("overrides", "decisions", "modes"):
            return web.Response(status=404)
        entries = self.hass.config_entries.async_entries(DOMAIN)
        if not entries or not hasattr(entries[0], "runtime_data"):
            return web.Response(status=503)
        journal = entries[0].runtime_data.journal
        days = int(request.query.get("days", "30"))

        def read() -> str:
            journal._flush()
            p = journal.path(name)
            if not p.exists():
                return ""
            lines = p.read_text().splitlines()
            return "\n".join(lines[-200000:])

        text = await self.hass.async_add_executor_job(read)
        if days:
            import json
            from datetime import timedelta

            from homeassistant.util import dt as dt_util

            from .engine.learn import parse_time
            cutoff = dt_util.now() - timedelta(days=days)
            text = "\n".join(line for line in text.splitlines() if line and parse_time(json.loads(line)["time"]) >= cutoff)
        return web.Response(text=text + ("\n" if text else ""), content_type="application/x-ndjson")
