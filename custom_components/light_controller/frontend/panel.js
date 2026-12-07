// Light Controller panel: what the controller does, why, and what it learned. No build step, no dependencies.

const MODE_ORDER = ["day", "dull", "evening", "wind_down", "beamer", "sleep", "wake", "away"]; // colour slots, fixed
const PAL_LIGHT = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"];
const PAL_DARK = ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263"];
const MODE_ICON = {
  away: "mdi:home-export-outline", wake: "mdi:weather-sunset-up", sleep: "mdi:sleep", beamer: "mdi:projector",
  wind_down: "mdi:weather-night", evening: "mdi:weather-sunset-down", dull: "mdi:snowflake", day: "mdi:white-balance-sunny",
};
const STATUS = {
  auto: ["Automatic", "The controller looks after this room."],
  manual: ["Hands off", "Someone changed a light by hand. The controller leaves the room alone until the mode changes (at most 3 h)."],
  scene: ["Scene", "A scene set the look. The controller keeps it, and only dims and warms it as the day goes on, until the mode changes."],
};
const RANGES = [["24 h", 24], ["3 days", 72], ["7 days", 168]];
const CONTROL = {
  own: ["Full control", "#2ea86b", "The controller switched it on: it sets it and switches it off when the mode no longer wants it."],
  dim: ["Dim only", "#e3a21a", "Someone else switched it on: the controller leaves it on and only dims and warms it."],
  idle: ["In control, idle", "#4a8fd6", "As the mode wants it; nothing to do."],
  hands: ["Hands off", "#b06ad6", "Changed by hand: the controller leaves this room alone for now."],
  scene: ["Scene", "#3fb5c9", "A scene set the look: kept, only dimmed and warmed until the mode changes."],
  self: ["Own timer", "#8a96a5", "Has its own timer or app: not driven here."],
  na: ["Unreachable", "#d9534f", "Unavailable in Home Assistant."],
  shadow: ["Shadow", "#6b7480", "The room is in shadow mode: the controller only shows what it would do."],
};
const CONTROL_ORDER = ["own", "idle", "dim", "hands", "scene", "self", "shadow", "na"];
const GROUPS = { control: ["own", "idle"], override: ["hands", "scene", "dim", "self", "shadow"], na: ["na"] };
const TRIGGER_LABEL = { wake: "wake-up", dull: "dark season", evening: "evening", desk_away: "desk away", beamer_bedtime: "projector bedtime" };

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const hm = (d) => (d ? new Date(d).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "");
const day = (d) => new Date(d).toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" });
const ago = (d) => {
  const m = Math.round((Date.now() - new Date(d)) / 60000);
  return m < 1 ? "just now" : m < 60 ? `${m} min ago` : m < 1440 ? `${Math.floor(m / 60)} h ${m % 60} min ago` : day(d);
};

function kelvinColor(k) {
  const stops = [[1800, [255, 147, 41]], [2700, [255, 190, 120]], [3500, [255, 219, 172]], [4500, [255, 239, 220]], [5500, [255, 250, 244]], [6500, [232, 240, 255]]];
  if (!k) return "rgb(255,214,160)";
  if (k <= stops[0][0]) return `rgb(${stops[0][1]})`;
  for (let i = 1; i < stops.length; i++) {
    if (k <= stops[i][0]) {
      const [k0, a] = stops[i - 1], [k1, b] = stops[i], t = (k - k0) / (k1 - k0);
      return `rgb(${a.map((v, j) => Math.round(v + (b[j] - v) * t))})`;
    }
  }
  return `rgb(${stops.at(-1)[1]})`;
}

class LightControllerPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._range = 24;
    this._feed = "all";
    this._tab = "now";
    this._ov = null;
    this._jr = null;
    this._ln = null;
    this._err = null;
    this._open = new Set();
    this._dsel = "plan";
    this._planDate = null;
    this._dayList = null;
    this._dayCache = {};
  }

  set hass(h) {
    const first = !this._hass;
    this._hass = h;
    if (first) this._load(true);
  }
  set narrow(v) { this._narrow = v; }
  set panel(p) { this._panel = p; }

  connectedCallback() {
    this._timer = setInterval(() => this._load(false), 15000);
    if (!this._wired) { this.shadowRoot.addEventListener("click", (e) => this._click(e)); this._wired = true; }
    this._resize = () => this._render();
    window.addEventListener("resize", this._resize);
  }
  disconnectedCallback() {
    clearInterval(this._timer);
    window.removeEventListener("resize", this._resize);
  }

  get _dark() { return !!this._hass?.themes?.darkMode; }
  _color(mode) {
    const i = MODE_ORDER.indexOf(mode);
    return (this._dark ? PAL_DARK : PAL_LIGHT)[i < 0 ? 0 : i];
  }

  async _load(all) {
    if (!this._hass) return;
    try {
      this._ov = await this._hass.callWS({ type: "light_controller/overview" });
      if (all || !this._jr || Date.now() - (this._jrAt || 0) > 60000) {
        this._jr = await this._hass.callWS({ type: "light_controller/journal", hours: this._range });
        this._jrAt = Date.now();
      }
      if (all || !this._ln || Date.now() - (this._lnAt || 0) > 300000) {
        this._ln = await this._hass.callWS({ type: "light_controller/learning", days: 30 });
        this._lnAt = Date.now();
      }
      this._err = null;
    } catch (e) {
      this._err = e.message || String(e);
    }
    this._render();
  }

  async _click(e) {
    const t = e.target.closest("[data-act]");
    if (!t) return;
    const act = t.dataset.act;
    if (act === "tab") { this._tab = t.dataset.v; this._render(); if (this._tab === "days") this._loadDays(); }
    else if (act === "dsel") { this._dsel = t.dataset.v; this._render(); this._loadDays(); }
    else if (act === "dstep") { this._stepDay(+t.dataset.v); }
    else if (act === "range") { this._range = +t.dataset.v; this._jr = null; this._load(false); }
    else if (act === "feed") { this._feed = t.dataset.v; this._render(); }
    else if (act === "hl") { this._hl = this._hl === t.dataset.v ? null : t.dataset.v; this._render(); }
    else if (act === "toggle") { this._open.has(t.dataset.v) ? this._open.delete(t.dataset.v) : this._open.add(t.dataset.v); this._render(); }
    else if (act === "live") {
      await this._hass.callService("switch", t.dataset.on === "1" ? "turn_off" : "turn_on", { entity_id: t.dataset.v });
      setTimeout(() => this._load(false), 600);
    } else if (act === "sugg") {
      t.disabled = true;
      try {
        await this._hass.callWS({ type: "light_controller/suggestion", key: t.dataset.v, action: t.dataset.a });
      } catch (err) { this._err = err.message || String(err); }
      this._ln = null;
      this._load(true);
    }
  }

  // ------------------------------------------------------------------ rendering

  _render() {
    const ov = this._ov;
    const body = !ov
      ? `<div class="card pad">${this._err ? `Could not reach the Light Controller: ${esc(this._err)}` : "Loading…"}</div>`
      : this._tab === "now" ? this._now(ov) : this._tab === "history" ? this._history(ov)
      : this._tab === "days" ? this._daysTab(ov) : this._learning();
    const tabs = [["now", "Right now"], ["history", "What happened"], ["days", "Day by day"], ["learning", "What it learned"]]
      .map(([k, l]) => `<button class="tab ${this._tab === k ? "on" : ""}" data-act="tab" data-v="${k}">${l}</button>`).join("");
    this.shadowRoot.innerHTML = `<style>${CSS}</style>
      <div class="top"><ha-menu-button></ha-menu-button><h1>Lights</h1><nav>${tabs}</nav></div>
      ${this._err && ov ? `<div class="err">${esc(this._err)}</div>` : ""}
      <main>${body}</main>`;
    const pd = this.shadowRoot.querySelector("input.plandate");
    if (pd) pd.addEventListener("change", () => { this._planDate = pd.value || null; this._dsel = "plan"; this._render(); this._loadDays(); });
    const mb = this.shadowRoot.querySelector("ha-menu-button");
    if (mb) { mb.hass = this._hass; mb.narrow = this._narrow; }
    this._wireTips();
  }

  // Right now, condensed: the mode and the desk in one header, the lights in three groups (under control, overridden,
  // unreachable), a chart of the last hours as recorded and the next hours as planned; how it decides is folded away.
  _now(ov) {
    const col = this._color(ov.mode);
    const all = ov.rooms.flatMap((r) => r.lights.map((l) => ({ ...l, room: r })));
    const group = (keys) => all.filter((l) => keys.includes(l.control)).sort((a, b) => (b.state === "on") - (a.state === "on"));
    const ctl = group(GROUPS.control), over = group(GROUPS.override), na = group(GROUPS.na);
    const pills = (ls, note) => ls.map((l) => this._pill(l, note)).join("");
    const desk = this._deskLine(ov);
    const header = `<section class="card pad c-head" style="--mode:${col}">
      <div class="badge sm"><ha-icon icon="${MODE_ICON[ov.mode] || "mdi:lightbulb"}"></ha-icon></div>
      <div class="grow">
        <div class="c-mode">${esc(ov.mode_title)} <span class="muted">since ${hm(ov.mode_since)}</span>
          <span class="curve sm" title="Lights that follow the day use this colour and stay below this brightness"><span class="swatch" style="background:${kelvinColor(ov.curve.kelvin)}"></span>${ov.curve.kelvin ?? "–"} K · ≤ ${ov.curve.cap ?? "–"} %</span></div>
        ${desk ? `<div class="c-desk">${desk}</div>` : ""}
      </div>
    </section>`;
    const lights = `<section class="card pad c-lights">
      <div class="c-grp"><div class="c-h"><i style="background:${CONTROL.own[1]}"></i>Under control <span class="c">${ctl.length}</span></div><div class="c-pills">${pills(ctl)}</div></div>
      ${over.length ? `<div class="c-grp"><div class="c-h"><i style="background:${CONTROL.hands[1]}"></i>Manual override <span class="c">${over.length}</span></div><div class="c-pills">${pills(over, true)}</div></div>` : ""}
      ${na.length ? `<div class="c-grp"><div class="c-h"><i style="background:${CONTROL.na[1]}"></i>Unreachable <span class="c">${na.length}</span></div><div class="c-pills">${pills(na)}</div></div>` : ""}
      ${all.filter((l) => this._open.has("l:" + l.entity_id)).map((l) => `<div class="c-trace">${this._trace(l, ov)}</div>`).join("")}
    </section>`;
    return `${header}${lights}${this._chart(ov, all)}
      <details class="card pad c-more"><summary>How it decides</summary>
        <div class="n-h" style="margin-top:12px">Which mode? <span class="muted" style="text-transform:none;letter-spacing:0">first “yes” wins</span></div>
        <ol class="n-ladder">${ov.ladder.map((r) => `
          <li class="${r.hit ? "hit" : r.checked ? "no" : "skip"}" style="--mode:${this._color(r.mode)}">
            <span class="dot"></span><div><div class="t">${esc(r.title)}${r.hit ? ` <span class="n-win">ACTIVE</span>` : ""}</div>
            <div class="x">${esc(r.checked ? r.text : "Not checked: a mode above already applies.")}</div></div></li>`).join("")}</ol>
        <div class="n-h" style="margin-top:14px">Modifiers</div>
        ${(ov.modifiers || []).map((m) => `<div class="n-mod ${m.active ? "on" : ""}"><span class="sw"></span><div>${esc(m.title)}<div class="small">${esc(m.text)}</div></div></div>`).join("")}
        <div class="n-h" style="margin-top:14px">Rooms</div>
        <div class="c-rooms">${ov.rooms.map((r) => `<span class="c-room">${esc(r.name)} <span class="status s-${r.status}" title="${esc(STATUS[r.status][1])}">${STATUS[r.status][0]}</span>
          ${r.live_entity ? `<button class="live ${r.live ? "on" : ""}" data-act="live" data-v="${r.live_entity}" data-on="${r.live ? 1 : 0}">${r.live ? "Live" : "Shadow"}</button>` : ""}</span>`).join("")}</div>
        <div class="n-h" style="margin-top:14px">All modes</div>${this._legendModes(ov)}
      </details>`;
  }

  // At the desk: for how long, and what that does or will do (settling fades the other rooms out).
  _deskLine(ov) {
    const at = (ov.context || []).find(([k]) => k === "At the desk");
    if (!at || at[1] === "no") return (ov.modifiers || []).find((m) => m.key === "desk_away" && m.active) ? "Away from the desk: the rest of the flat is bright" : "";
    const settled = (ov.modifiers || []).find((m) => m.key === "settled");
    let what = "";
    if (settled?.active) what = " · settled: the other rooms are faded out";
    else if (settled) {
      const ev = (ov.next?.events || []).find((e) => !e.mode && e.off.length >= 2);
      if (ev && new Date(ev.time) - Date.now() < 30 * 60000) what = ` · settles at ${hm(ev.time)}: ${ev.off.length} lights in the other rooms fade out`;
    }
    return `<ha-icon icon="mdi:desk"></ha-icon> At the desk <b>${esc(at[1])}</b>${esc(what)}`;
  }

  _pill(l, note) {
    const on = l.state === "on";
    const glow = on ? (l.rgb ? `rgb(${l.rgb.join(",")})` : l.kelvin ? kelvinColor(l.kelvin) : "#f5c46b") : "transparent";
    const c = CONTROL[l.control] || CONTROL.idle;
    const why = note ? (l.control === "hands" && l.room.manual_until ? `by hand · back at ${hm(l.room.manual_until)}` : l.control === "dim" ? "switched on by someone else" : c[0].toLowerCase()) : "";
    const open = this._open.has("l:" + l.entity_id);
    return `<button class="c-pill ${on ? "on" : ""} ${open ? "open" : ""}" data-act="toggle" data-v="l:${esc(l.entity_id)}" title="${esc(`${l.room.name} · ${c[2]}\n${l.text}`)}">
      <span class="dot" style="--glow:${glow}"></span>${esc(l.name.replace(/\s+main$/i, ""))}${on && l.brightness != null ? `<span class="v">${l.brightness}%</span>` : ""}${why ? `<span class="w">${esc(why)}</span>` : ""}</button>`;
  }

  _trace(l, ov) {
    const c = CONTROL[l.control] || CONTROL.idle, reason = l.why.split(": ").slice(1).join(": ");
    return `<b>${esc(l.name)}</b> <span class="muted">${esc(l.room.name)}</span>
      <div class="n-trace">
      <div><span class="k">wants</span>${esc(l.why === "-" ? "not managed" : `${l.kind}: ${reason}`)}</div>
      <div><span class="k">who has it</span>${esc(c[2])}</div>
      <div><span class="k">can set</span>${esc(l.can)}${l.follow_curve ? ", follows the day curve" : ""}</div>
      <div class="fin"><span class="k">result</span>${esc(l.text)}</div>
      ${l.on_in.length ? `<div><span class="k">on in</span>${l.on_in.map((x) => esc(TRIGGER_LABEL[x] || x)).join(", ")}${l.beamer_off ? " · off for the projector" : ""}</div>` : ""}</div>`;
  }

  // The last hours as recorded (filled) and the next hours as the look-ahead plans them (outlined), one lane per light
  // that is on at some point in the window, the modes as a band on top and a line at now.
  _chart(ov, all) {
    const rec = ov.recent, nx = ov.next;
    if (!rec && !nx?.levels) return "";
    const now = new Date(ov.now), W = 12 * 60, t0 = new Date(now - 6 * 3600e3), X = (d) => (new Date(d) - t0) / 60000;
    const level = (v) => (v == null || v === -1 ? null : Array.isArray(v) ? v : v === 0 ? 0 : [v, null]);
    const lanes = [];
    for (const l of all) {
      const past = [], plan = [];
      const r = rec?.lights?.[l.entity_id] || [];
      const rs = rec ? X(rec.start) : 0;
      r.forEach((v, i) => { const lv = level(v); if (lv) past.push([rs + i * rec.step, rs + (i + 1) * rec.step, lv]); });
      const p = nx?.levels?.[l.entity_id];
      if (p) {
        const ps = X(nx.start);
        p.forEach(([m, v], i) => { const z = i + 1 < p.length ? p[i + 1][0] : W; if (v > 0) plan.push([ps + m, ps + z, [v, null]]); });
      }
      const seen = past.some(([, , lv]) => lv !== 0) || plan.length;
      if (seen) lanes.push({ l, past: past.filter(([, , lv]) => lv !== 0), plan });
    }
    if (!lanes.length) return "";
    const clip = (a, b) => [Math.max(0, a), Math.min(W, b)];
    const rects = (segs, cls, k) => segs.map(([a, b, lv]) => { const [x, z] = clip(a, b); if (z <= x) return "";
      const h = Math.max(1.5, (lv[0] / 100) * 12); const fill = lv[1] ? kelvinColor(lv[1]) : k;
      return `<rect class="${cls}" x="${x}" y="${14 - h}" width="${z - x}" height="${h}" style="--f:${fill}"/>`; }).join("");
    const nowX = X(now);
    // modes: recorded, then planned
    const modes = [];
    (rec?.modes || []).forEach((m, i) => { if (m) modes.push([X(rec.start) + i * rec.step, X(rec.start) + (i + 1) * rec.step, m]); });
    let cur = ov.mode, from = nowX;
    for (const [tm, m] of nx?.modes || []) { modes.push([from, X(tm), cur, 1]); cur = m; from = X(tm); }
    modes.push([from, W, cur, 1]);
    const band = modes.map(([a, b, m, f]) => { const [x, z] = clip(a, b); return z > x ? `<rect x="${x}" y="0" width="${z - x}" height="5" fill="${this._color(m)}" opacity="${f ? 0.45 : 0.9}"><title>${esc(ov.modes.find((q) => q.mode === m)?.title || m)}</title></rect>` : ""; }).join("");
    // whole hours, every three, short: "15" or "3 PM" as the locale has it
    const hours = [], first = new Date(t0); first.setMinutes(60, 0, 0);
    for (let d = first; d - t0 < W * 60000; d = new Date(d.getTime() + 3 * 3600e3))
      hours.push(`<span style="left:${(X(d) / W) * 100}%">${d.toLocaleTimeString([], { hour: "numeric" })}</span>`);
    const row = (lab, svg, cls = "") => `<div class="c-lab ${cls}">${lab}</div><svg class="c-lane ${cls}" viewBox="0 0 ${W} 14" preserveAspectRatio="none">${svg}<line class="now" x1="${nowX}" x2="${nowX}" y1="0" y2="14"/></svg>`;
    return `<section class="card pad c-chart">
      <div class="c-h">Last 6 h · next 6 h <span class="c-key"><i class="rec"></i>recorded <i class="plan"></i>planned</span></div>
      <div class="c-grid">
        ${row("Mode", band, "mode")}
        ${lanes.map(({ l, past, plan }) => row(esc(l.name.replace(/\s+main$/i, "")), rects(past, "rec", "#f5c46b") + rects(plan, "plan", "#f5c46b"))).join("")}
        <div class="c-hours">${hours.join("")}</div>
      </div>
    </section>`;
  }

  _activeTriggers(ov) {
    const t = new Set();
    if (ov.mode === "dull") t.add("dull");
    if (ov.mode === "evening") t.add("evening");
    if (ov.flags?.desk_away) t.add("desk_away");
    return t;
  }

  _next(ov) {
    const nx = ov.next;
    if (!nx) return `<section class="card pad"><div class="n-h">Next change</div><p class="muted">Working it out…</p></section>`;
    const ev = nx.events[0];
    if (!ev) return `<section class="card pad"><div class="n-h">Next change</div><p>Nothing in the next 12 hours, ${esc(nx.assumes)}.</p></section>`;
    const mins = Math.max(0, Math.round((new Date(ev.time) - Date.now()) / 60000));
    const inn = mins < 60 ? `in ${mins} min` : `in ${Math.floor(mins / 60)} h ${mins % 60} min`;
    const title = ov.modes.find((m) => m.mode === ev.mode)?.title;
    const what = ev.mode ? `${title} starts` : ev.off.length && !ev.on.length ? "Lights go off" : ev.on.length && !ev.off.length ? "Lights come on" : "Lights change";
    const names = (xs) => xs.map((x) => esc(x.name)).join(", ");
    const rows = [["on", "▲", "on"], ["off", "▼", "off"], ["dim", "●", "dimmed"], ["bright", "●", "brighter"]]
      .filter(([k]) => ev[k].length).map(([k, sym, w]) => `<li><span class="n-${k}">${sym}</span><span><b>${names(ev[k])}</b> — ${w}</span></li>`).join("");
    const later = nx.events.slice(1, 4).map((e) => `<li><span class="muted">${hm(e.time)}</span><span>${e.mode ? esc(ov.modes.find((m) => m.mode === e.mode)?.title || e.mode) + " · " : ""}${
      [["on", "on"], ["off", "off"], ["dim", "dimmed"], ["bright", "brighter"]].filter(([k]) => e[k].length).map(([k, w]) => `${e[k].length} ${w}`).join(", ")}</span></li>`).join("");
    return `<section class="card pad">
      <div class="n-h">Next change</div>
      <div><span class="n-big">${hm(ev.time)}</span> <span class="muted">${inn}</span></div>
      <div class="n-what">${esc(what)}</div>
      <ul class="n-list">${rows}</ul>
      ${later ? `<div class="small" style="margin-top:10px">Then</div><ul class="n-list">${later}</ul>` : ""}
      <div class="small" style="margin-top:8px">Assumes ${esc(nx.assumes.replace(/^if /, ""))}.</div>
    </section>`;
  }

  _today(ov) {
    const now = new Date(ov.now);
    const nowMin = now.getHours() * 60 + now.getMinutes();
    const bands = (ov.today || []).map(([a, b, m]) => [a, Math.min(b, nowMin), m]);
    // projected future, from the look-ahead
    let cur = ov.mode, from = nowMin;
    for (const [t, m] of ov.next?.modes || []) {
      const d = new Date(t);
      if (d.toDateString() !== now.toDateString()) break;
      const mm = d.getHours() * 60 + d.getMinutes();
      bands.push([from, mm, cur, true]); cur = m; from = mm;
    }
    bands.push([from, 1440, cur, true]);
    const evs = (ov.next?.events || []).filter((e) => new Date(e.time).toDateString() === now.toDateString()).slice(0, 8);
    const pct = (m) => (m / 1440) * 100;
    const title = (m) => ov.modes.find((x) => x.mode === m)?.title || m;
    return `<section class="card pad">
      <div class="n-h">Today <span class="muted" style="text-transform:none;letter-spacing:0">recorded so far · projected from now</span></div>
      <div class="n-tl">
        ${bands.filter(([a, b]) => b > a).map(([a, b, m, fut]) => `<div class="n-band ${fut ? "fut" : ""}" style="left:${pct(a)}%;width:calc(${pct(b - a)}% - 2px);background:${this._color(m)}" title="${esc(title(m))} ${String(Math.floor(a / 60)).padStart(2, "0")}:${String(a % 60).padStart(2, "0")}">${b - a > 70 ? esc(title(m)) : ""}</div>`).join("")}
        <div class="n-now" style="left:${pct(nowMin)}%"></div>
        ${evs.map((e, i) => { const d = new Date(e.time), m = d.getHours() * 60 + d.getMinutes();
          const lbl = e.mode ? title(e.mode) : [["on", "on"], ["off", "off"], ["dim", "dim"], ["bright", "up"]].filter(([k]) => e[k].length).map(([k, w]) => `${e[k].length} ${w}`).join(", ");
          return `<div class="n-ev" style="left:${pct(m)}%;height:${i % 2 ? 24 : 10}px"></div><div class="n-evl" style="left:${pct(m)}%;top:${i % 2 ? 62 : 48}px">${hm(e.time)} ${esc(lbl)}</div>`; }).join("")}
        <div class="n-hours">${[0, 3, 6, 9, 12, 15, 18, 21, 24].map((h) => `<span style="left:${(h / 24) * 100}%">${String(h).padStart(2, "0")}</span>`).join("")}</div>
      </div>
    </section>`;
  }

  _legendModes(ov) {
    return `<ul class="modes">${ov.modes.map((m) => `
      <li class="${m.mode === ov.mode ? "cur" : ""}"><span class="chip" style="--mode:${this._color(m.mode)}"><ha-icon icon="${MODE_ICON[m.mode]}"></ha-icon>${esc(m.title)}</span>
      <span class="muted">${esc(m.does)}</span></li>`).join("")}</ul>`;
  }

  _room(r, ov) {
    const [label, explain] = STATUS[r.status];
    const extra = r.status === "manual" ? ` Back to automatic at ${hm(r.manual_until)} or when the mode changes.` : r.status === "scene" ? ` Since ${hm(r.scene_since)}.` : "";
    const ctl = r.lights.filter((l) => l.control === "own" || l.control === "idle").length;
    return `<section class="card room">
      <header>
        <h3>${esc(r.name)}</h3>
        <span class="small">${ctl}/${r.lights.length} in control</span>
        <span class="status s-${r.status}" title="${esc(explain + extra)}">${label}</span>
        ${r.live_entity ? `<button class="live ${r.live ? "on" : ""}" data-act="live" data-v="${r.live_entity}" data-on="${r.live ? 1 : 0}"
          title="${r.live ? "Live: the controller switches these lights. Click for shadow mode." : "Shadow mode: only shows what it would do. Click to go live."}">${r.live ? "Live" : "Shadow"}</button>` : ""}
      </header>
      ${r.status !== "auto" ? `<p class="small">${esc(explain + extra)}</p>` : ""}
      <ul class="lights">${r.lights.map((l) => this._light(l, ov)).join("")}</ul>
    </section>`;
  }

  _light(l, ov) {
    const on = l.state === "on";
    const gone = l.state === "unavailable" || l.state === "missing";
    const glow = on ? (l.rgb ? `rgb(${l.rgb.join(",")})` : l.kelvin ? kelvinColor(l.kelvin) : "var(--primary-text-color)") : "transparent";
    const op = on ? 0.35 + 0.65 * ((l.brightness ?? 100) / 100) : 1;
    const state = gone ? "offline" : on ? `on${l.brightness != null ? ` · ${l.brightness} %` : ""}${l.kelvin ? ` · ${l.kelvin} K` : ""}` : "off";
    const c = CONTROL[l.control] || CONTROL.idle;
    const label = l.control === "dim" && l.can === "on/off" ? "Left on" : c[0];
    const open = this._open.has("l:" + l.entity_id);
    const dimmed = this._hl && this._hl !== l.control ? "n-dimmed" : "";
    const kind = l.kind, reason = l.why.split(": ").slice(1).join(": ");
    const trace = `<div class="n-trace">
      <div><span class="k">mode</span>${esc(ov.mode_title)}</div>
      <div><span class="k">wants</span>${esc(l.why === "-" ? "not managed" : `${kind}: ${reason}`)}</div>
      <div><span class="k">who has it</span>${esc(c[2])}</div>
      <div><span class="k">can set</span>${esc(l.can)}${l.colour_on_segments ? " (colour on the segments)" : ""}${l.follow_curve ? ", follows the day curve" : ""}</div>
      <div class="fin"><span class="k">result</span>${esc(l.text)}</div>
      ${l.on_in.length ? `<div><span class="k">on in</span>${l.on_in.map((t) => esc(TRIGGER_LABEL[t] || t)).join(", ")}${l.beamer_off ? " · off for the projector" : ""}</div>` : ""}
    </div>`;
    return `<li class="${dimmed}" data-act="toggle" data-v="l:${esc(l.entity_id)}" style="cursor:pointer;flex-wrap:wrap">
      <span class="bulb ${on ? "lit" : ""} ${gone ? "gone" : ""}" style="--glow:${glow};opacity:${op}"></span>
      <div class="grow"><div class="ln"><b>${esc(l.name)}</b> <span class="muted">${state}</span></div>
      <div class="small">${esc(l.text)}</div></div>
      <span class="n-ctl" style="--c:${c[1]}" title="${esc(c[2])}">${esc(label)}</span>
      ${open ? trace : ""}
    </li>`;
  }

  // ------------------------------------------------------------------ history

  _history(ov) {
    const jr = this._jr;
    const ranges = RANGES.map(([l, h]) => `<button class="pill ${this._range === h ? "on" : ""}" data-act="range" data-v="${h}">${l}</button>`).join("");
    if (!jr) return `<section class="card pad"><div class="row">${ranges}</div>Loading…</section>`;
    const feedBtns = [["all", "Everything"], ["people", "People & scenes"], ["controller", "Controller"]]
      .map(([k, l]) => `<button class="pill ${this._feed === k ? "on" : ""}" data-act="feed" data-v="${k}">${l}</button>`).join("");
    return `<section class="card pad">
        <div class="row"><h2>Timeline</h2><span class="grow"></span>${ranges}</div>
        <p class="muted">The coloured band shows the mode. Below it, each room: <span class="key k-ctl"></span> the controller changed a light,
          <span class="key k-human"></span> a person changed one, <span class="key k-scene"></span> a scene did. Hover for details.</p>
        ${this._timeline(ov, jr)}
      </section>
      <section class="card pad">
        <div class="row"><h2>Activity</h2><span class="grow"></span>${feedBtns}</div>
        ${this._feedList(jr)}
      </section>`;
  }

  _timeline(ov, jr) {
    const W = Math.max(640, Math.min(1400, (this.clientWidth || 1000) - 72));
    const L = 96, R = 12, top = 20, band = 30, rowH = 26;
    const end = Date.now(), start = end - this._range * 3600e3;
    const x = (t) => L + ((new Date(t) - start) / (end - start)) * (W - L - R);
    const rooms = ov.rooms;
    const H = top + band + 10 + rooms.length * rowH + 22;
    // mode segments
    const ms = jr.modes.map((m) => ({ ...m, t: +new Date(m.time) })).sort((a, b) => a.t - b.t);
    const segs = [];
    let cur = null;
    for (const m of ms) {
      if (m.t <= start) { cur = m; continue; }
      if (!cur) cur = { mode: m.from || ov.mode, title: m.from ? (ov.modes.find((x) => x.mode === m.from) || {}).title : ov.mode_title, t: start };
      segs.push([cur, Math.max(cur.t, start), m.t]);
      cur = m;
    }
    if (!cur) cur = { mode: ov.mode, title: ov.mode_title, t: start };
    segs.push([cur, Math.max(cur.t, start), end]);
    let svg = "";
    // ticks
    const stepH = this._range <= 24 ? 3 : this._range <= 72 ? 12 : 24;
    const t0 = new Date(start); t0.setMinutes(0, 0, 0);
    for (let t = +t0; t <= end; t += 3600e3) {
      const d = new Date(t);
      if (d.getHours() % stepH) continue;
      const X = x(t);
      if (X < L) continue;
      svg += `<line class="grid" x1="${X}" x2="${X}" y1="${top}" y2="${H - 18}"/>
        <text class="axis" x="${X}" y="${H - 4}" text-anchor="middle">${stepH >= 24 || d.getHours() === 0 ? day(d) : `${String(d.getHours()).padStart(2, "0")}:00`}</text>`;
    }
    svg += `<text class="lbl" x="${L - 8}" y="${top + band / 2 + 4}" text-anchor="end">Mode</text>`;
    for (const [m, a, b] of segs) {
      const X0 = x(a), X1 = x(b), w = Math.max(0, X1 - X0 - 2);
      const tip = `${m.title || m.mode}: ${hm(a)}–${hm(b)}${m.why ? ` — ${m.why}` : ""}`;
      svg += `<g class="tip" data-tip="${esc(tip)}"><rect x="${X0 + 1}" y="${top}" width="${w}" height="${band}" rx="4" fill="${this._color(m.mode)}"/>
        ${w > 64 ? `<text class="seg" x="${X0 + 8}" y="${top + band / 2 + 4}">${esc(m.title || m.mode)}</text>` : ""}</g>`;
    }
    rooms.forEach((r, i) => {
      const Y = top + band + 10 + i * rowH + rowH / 2;
      svg += `<text class="lbl" x="${L - 8}" y="${Y + 4}" text-anchor="end">${esc(r.name)}</text>
        <line class="rowline" x1="${L}" x2="${W - R}" y1="${Y}" y2="${Y}"/>`;
      // controller decisions: thin ticks, grouped per minute so a fade does not paint a solid bar
      const seen = new Set();
      for (const d of jr.decisions) {
        if (d.room !== r.room_id) continue;
        const k = d.time.slice(0, 16);
        if (seen.has(k)) continue;
        seen.add(k);
        const same = jr.decisions.filter((e) => e.room === r.room_id && e.time.slice(0, 16) === k);
        const tip = `${hm(d.time)} · controller${d.live ? "" : " (shadow, nothing switched)"}: ` + same.slice(0, 4).map((e) => `${e.name} ${e.on ? "on" : "off"} — ${e.text}`).join("; ") + (same.length > 4 ? ` (+${same.length - 4})` : "");
        svg += `<g class="tip" data-tip="${esc(tip)}"><rect x="${x(d.time) - 4}" y="${Y - 10}" width="8" height="20" fill="transparent"/>
          <line class="ctl ${d.live ? "" : "shadow"}" x1="${x(d.time)}" x2="${x(d.time)}" y1="${Y - 7}" y2="${Y + 7}"/></g>`;
      }
      for (const o of jr.overrides) {
        if (o.room !== r.room_id || o.kind === "automation") continue;
        const tip = `${hm(o.time)} · ${o.text}`;
        svg += `<g class="tip" data-tip="${esc(tip)}"><circle class="hit" cx="${x(o.time)}" cy="${Y}" r="9"/>
          ${o.kind === "scene" ? `<rect class="k-scene" x="${x(o.time) - 5}" y="${Y - 5}" width="10" height="10" transform="rotate(45 ${x(o.time)} ${Y})"/>`
            : `<circle class="k-human" cx="${x(o.time)}" cy="${Y}" r="5"/>`}</g>`;
      }
    });
    svg += `<line class="nowline" x1="${x(end)}" x2="${x(end)}" y1="${top - 6}" y2="${H - 18}"/>`;
    return `<div class="tlwrap"><svg viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="Timeline of modes and light changes">${svg}</svg><div class="tooltip" hidden></div></div>`;
  }

  _feedList(jr) {
    let items = [];
    if (this._feed !== "controller") {
      // one line per scene press / per person and minute, instead of one per light
      const groups = new Map();
      for (const o of jr.overrides) {
        if (o.kind === "automation") continue;
        const k = `${o.kind}|${o.scene || o.who || ""}|${o.to}|${o.time.slice(0, 16)}`;
        if (!groups.has(k)) groups.set(k, []);
        groups.get(k).push(o);
      }
      items = items.concat([...groups.values()].map((g) => {
        const o = g[0];
        if (g.length === 1) return { t: o.time, cls: o.kind === "scene" ? "k-scene" : "k-human", text: o.text };
        const names = [...new Set(g.map((x) => x.name))];
        const actor = o.kind === "scene" ? (o.scene ? `The scene ${o.scene}` : "A scene") : (o.who || "Someone");
        const verb = g.every((x) => x.to === "off") ? "switched off" : g.every((x) => x.to === "on" && !x.sim_on) ? "switched on" : "changed";
        const then = o.kind === "scene" ? "These rooms now only get dimmed and warmed until the mode changes."
          : "These rooms are hands off until the mode changes (at most 3 h).";
        return { t: o.time, cls: o.kind === "scene" ? "k-scene" : "k-human", text: `${actor} ${verb} ${names.length} lights: ${names.join(", ")}. ${then}` };
      }));
    }
    if (this._feed !== "people") {
      // collapse a fade/ramp (many steps of one light) into one line
      const groups = new Map();
      for (const d of jr.decisions) {
        const k = `${d.light}|${d.reason}|${d.time.slice(0, 15)}`;
        if (!groups.has(k)) groups.set(k, { ...d, n: 0 });
        groups.get(k).n++;
      }
      items = items.concat([...groups.values()].map((d) => ({
        t: d.time, cls: "k-ctl", room: d.room,
        text: `${d.live ? "" : "(shadow) "}${d.name}: ${d.on ? "on" : "off"}${d.brightness != null && d.on ? ` ${d.brightness} %` : ""} — ${d.text}${d.n > 1 ? ` (${d.n} steps)` : ""}`,
      })));
    }
    if (this._feed === "all" || this._feed === "controller") {
      items = items.concat(jr.modes.filter((m) => new Date(m.time) > Date.now() - this._range * 3600e3).map((m) => ({
        t: m.time, cls: "k-mode", mode: m.mode, text: `Mode → ${m.title}. ${m.why || ""}`,
      })));
    }
    items.sort((a, b) => new Date(b.t) - new Date(a.t));
    if (!items.length) return `<p class="muted">Nothing yet in this period. The journal starts when the controller is installed.</p>`;
    let lastDay = "";
    return `<ul class="feed">${items.slice(0, 300).map((i) => {
      const d = day(i.t), head = d !== lastDay ? `<li class="dayhead">${d}</li>` : "";
      lastDay = d;
      return `${head}<li><span class="time">${hm(i.t)}</span><span class="key ${i.cls}" ${i.mode ? `style="background:${this._color(i.mode)}"` : ""}></span><span>${esc(i.text)}</span></li>`;
    }).join("")}</ul>`;
  }

  // ------------------------------------------------------------------ learning

  _learning() {
    const ln = this._ln;
    if (!ln) return `<section class="card pad">Loading…</section>`;
    const how = `<section class="card pad how">
      <h2>How it learns</h2>
      <ol class="steps">
        <li><b>It watches.</b> Every time a person or a scene changes a light, it notes what the controller wanted at that moment, the mode, the time and the light level.</li>
        <li><b>It counts.</b> Each night it looks at the last ${ln.days} days. A light that keeps getting switched off right after the controller switched it on, or that people keep switching on themselves, becomes a suggestion: at least 3 times, on 2 different days, and more often for than against.</li>
        <li><b>You decide.</b> Nothing changes until you accept a suggestion. Accepting changes when that light comes on; dismissing hides it.</li>
      </ol></section>`;
    const maxRoom = Math.max(1, ...Object.values(ln.by_room));
    const stats = `<section class="card pad">
      <h2>Changes by people in the last ${ln.days} days</h2>
      <div class="kpis"><div><b>${ln.total}</b><span>changes</span></div><div><b>${ln.by_kind.human || 0}</b><span>by hand</span></div>
        <div><b>${ln.by_kind.scene || 0}</b><span>by scenes</span></div><div><b>${ln.suggestions.filter((s) => !s.dismissed).length}</b><span>suggestions</span></div></div>
      <h3>By room</h3>
      <ul class="bars">${Object.entries(ln.by_room).sort((a, b) => b[1] - a[1]).map(([k, v]) => `
        <li class="tip" data-tip="${esc(`${ln.rooms[k] || k}: ${v} changes`)}"><span class="bl">${esc(ln.rooms[k] || k)}</span><span class="bar"><span style="width:${(v / maxRoom) * 100}%"></span></span><span class="bv">${v}</span></li>`).join("") || `<li class="muted">No changes recorded yet.</li>`}</ul>
      <h3>By mode</h3>
      <div class="chips">${Object.entries(ln.by_mode).sort((a, b) => b[1] - a[1]).map(([m, v]) => `<span class="chip" style="--mode:${this._color(m)}">${esc(ln.modes[m] || m)} <b>${v}</b></span>`).join("") || `<span class="muted">–</span>`}</div>
    </section>`;
    const open = ln.suggestions.filter((s) => !s.dismissed), hidden = ln.suggestions.filter((s) => s.dismissed);
    const sugg = `<h2 class="sec">Suggestions</h2>${open.length ? open.map((s) => this._sugg(s, ln)).join("") : `<section class="card pad muted">No suggestions right now. They appear once the same correction happens on several days.</section>`}
      ${hidden.length ? `<details class="card pad"><summary>${hidden.length} dismissed</summary>${hidden.map((s) => `<div class="row"><span class="grow">${esc(s.title)}</span><button class="pill" data-act="sugg" data-a="restore" data-v="${esc(s.key)}">Show again</button></div>`).join("")}</details>` : ""}`;
    const applied = ln.applied.length ? `<section class="card pad"><h2>Already learned</h2><ul class="feed">${ln.applied.slice().reverse().map((a) => `
      <li><span class="time">${day(a.time)}</span><span class="key k-ok"></span><span>${esc(a.name)}: ${a.kind === "drop_trigger" ? "no longer switched on" : "now switched on"} for “${esc((a.trigger || "").replace("_", " "))}” (based on ${a.votes} changes)</span></li>`).join("")}</ul></section>` : "";
    return how + `<div class="cols">${stats}<div>${sugg}${applied}</div></div>`;
  }

  _sugg(s, ln) {
    const pct = Math.round(s.confidence * 100);
    // 30-day strip: one cell per day, filled when a supporting change happened that day
    const days = [];
    const today = new Date(); today.setHours(0, 0, 0, 0);
    for (let i = ln.days - 1; i >= 0; i--) days.push(new Date(+today - i * 86400e3));
    const per = {};
    s.evidence.forEach((e) => { const k = new Date(e.time).toDateString(); per[k] = (per[k] || 0) + 1; });
    const strip = days.map((d) => { const n = per[d.toDateString()] || 0; return `<span class="cell ${n ? "f" : ""} tip" data-tip="${esc(`${day(d)}: ${n || "no"} change${n === 1 ? "" : "s"}`)}"></span>`; }).join("");
    const hours = Array(24).fill(0);
    s.evidence.forEach((e) => hours[new Date(e.time).getHours()]++);
    const hmax = Math.max(1, ...hours);
    const hist = hours.map((n, h) => `<span class="hb tip" data-tip="${String(h).padStart(2, "0")}:00 – ${n} change${n === 1 ? "" : "s"}" style="height:${4 + (n / hmax) * 28}px;${n ? "" : "opacity:.25"}"></span>`).join("");
    const k = `ev:${s.key}`;
    return `<section class="card pad sugg">
      <div class="row"><span class="chip" style="--mode:${this._color(s.mode)}">${esc(s.mode_title)}</span><h3 class="grow">${esc(s.title)}</h3></div>
      <p>${s.votes} times on ${s.days} different days${s.against ? `, while ${s.against} time${s.against > 1 ? "s" : ""} people agreed with the controller` : ""}.</p>
      <div class="conf"><span class="bar"><span style="width:${pct}%"></span></span><span class="small">${pct} % of the related changes point this way</span></div>
      <div class="evid"><div><div class="small muted">Last ${ln.days} days</div><div class="strip">${strip}</div></div>
        <div><div class="small muted">Time of day</div><div class="hist">${hist}</div><div class="haxis"><span>0</span><span>6</span><span>12</span><span>18</span><span>24</span></div></div></div>
      <button class="link" data-act="toggle" data-v="${esc(k)}">${this._open.has(k) ? "Hide" : "Show"} the ${s.evidence.length} changes</button>
      ${this._open.has(k) ? `<ul class="feed">${s.evidence.slice().reverse().map((e) => `<li><span class="time">${day(e.time)} ${hm(e.time)}</span><span class="key ${e.kind === "scene" ? "k-scene" : "k-human"}"></span><span>${esc(e.who)} switched it ${e.to}</span></li>`).join("")}</ul>` : ""}
      <p class="q">${esc(s.question)}</p>
      <div class="row">${s.actionable ? `<button class="primary" data-act="sugg" data-a="accept" data-v="${esc(s.key)}">Yes, change it</button>` : ""}
        <button class="pill" data-act="sugg" data-a="dismiss" data-v="${esc(s.key)}">${s.actionable ? "No, keep it" : "Hide"}</button></div>
    </section>`;
  }


  // ------------------------------------------------------------------ day by day (plan + history)

  _dayKey() { return this._dsel === "plan" ? `plan:${this._planDate || "today"}` : this._dsel; }

  async _loadDays() {
    if (!this._hass) return;
    try {
      if (!this._dayList || Date.now() - (this._dayListAt || 0) > 300000) {
        this._dayList = await this._hass.callWS({ type: "light_controller/history_days" });
        this._dayListAt = Date.now();
      }
      const k = this._dayKey();
      const today = this._dayList.today;
      const stale = this._dayCache[k] && (k === today || k.startsWith("plan")) && Date.now() - this._dayCache[k].at > 60000;
      if (!this._dayCache[k] || stale) {
        const data = this._dsel === "plan"
          ? await this._hass.callWS({ type: "light_controller/simulate", ...(this._planDate ? { date: this._planDate } : {}) })
          : await this._hass.callWS({ type: "light_controller/history", date: this._dsel });
        this._dayCache[k] = { at: Date.now(), data };
      }
      this._err = null;
    } catch (e) { this._err = e.message || String(e); }
    if (this._tab === "days") this._render();
  }

  _stepDay(dir) {
    const days = this._dayList?.days || [];
    if (!days.length) return;
    let i = this._dsel === "plan" ? days.length : days.indexOf(this._dsel);
    i = Math.max(0, Math.min(days.length - 1, i + dir));
    this._dsel = days[i];
    this._render();
    this._loadDays();
  }

  _daysTab(ov) {
    const days = this._dayList?.days || [];
    const recent = days.slice(-10).reverse();
    const lbl = (d) => new Date(`${d}T12:00:00`).toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" });
    const plan = this._dsel === "plan";
    const entry = this._dayCache[this._dayKey()];
    const rec = entry?.data;
    const pick = `<div class="row dayrow">
      <button class="chip ${plan ? "on" : ""}" data-act="dsel" data-v="plan">Plan</button>
      <input type="date" class="plandate" value="${esc(this._planDate || "")}" title="Simulate another date (season, weekday)">
      <span class="sep"></span>
      <button class="chip" data-act="dstep" data-v="-1" title="Earlier day">‹</button>
      ${recent.map((d) => `<button class="chip ${this._dsel === d ? "on" : ""}" data-act="dsel" data-v="${d}">${esc(lbl(d))}</button>`).join("")}
      <button class="chip" data-act="dstep" data-v="1" title="Later day">›</button>
      ${days.length > 10 ? `<select class="daypick" onchange="this.getRootNode().host._pickDay(this.value)"><option value="">Older…</option>${days.slice(0, -10).reverse().map((d) => `<option ${this._dsel === d ? "selected" : ""}>${d}</option>`).join("")}</select>` : ""}
    </div>`;
    const head = plan
      ? `<h2>The plan${rec ? ` for ${esc(lbl(rec.date))}` : ""}</h2><p class="small">A typical day run through the engine with the live configuration. ${esc(rec?.scenario || "")}
         ${rec?.daylight_h != null ? `Daylight: ${Math.floor(rec.daylight_h)} h ${String(Math.round((rec.daylight_h % 1) * 60)).padStart(2, "0")} min.` : ""} Pick a date to see another season or weekday.</p>`
      : `<h2>What actually happened on ${esc(lbl(this._dsel))}</h2><p class="small">Each light once a minute, the controller's mode on top and the inputs below it.
         Markers: <b class="mk you">●</b> ${esc(ov.person)} by hand, <b class="mk oth">●</b> someone else, <b class="mk sw">●</b> HomeKit / a switch, <b class="mk rec">●</b> reconstructed from the old history (who is unknown), ◇ a scene. Dotted: unavailable.
         ${rec && !(rec.modes || []).some(Boolean) ? "<br><b>Before the Light Controller ran:</b> only on/off was recorded, no modes or brightness." : ""}
         ${rec && rec.imported && (rec.modes || []).some(Boolean) ? "<br>Imported from the recorder: brightness only where the controller set it." : ""}
         ${rec && rec.labels && rec.labels.dull && (rec.modes || []).includes("dull") ? "<br>On this day dull/day still came from the office light sensor (the old rule), so it switches back and forth. Since v0.7.0 the season decides: one daytime mode per day." : ""}</p>`;
    const body = !rec ? `<p class="muted">${this._err ? esc(this._err) : "Loading…"}</p>` : this._daySvg(rec, !plan, ov);
    const legend = `<div class="legend small">${["sleep", "wake", "day", "dull", "evening", "wind_down", "beamer", "away"].map((m) =>
      `<span><i style="background:${this._color(m)}"></i>${esc({ ...(rec?.mode_info || {}), ...(rec?.labels || {}) }[m] || m)}</span>`).join("")}
      <span>Colour: 2000 K <i class="kbar"></i> 6500 K</span><span><i class="hatch"></i>white / on-off only</span><span>Bar height = brightness</span><span><i class="unk"></i>on, brightness not recorded</span></div>`;
    return `<div class="card pad">${pick}${head}<div class="dayscroll">${body}</div>${legend}</div>`;
  }

  _pickDay(d) { if (d) { this._dsel = d; this._render(); this._loadDays(); } }

  _daySvg(rec, real, ov) {
    const W = Math.max(760, Math.min(1360, (this.clientWidth || 1200) - 72)), LW = 170, PW = W - LW - 12, ROW = 18, GAP = 4;
    const x = (m) => LW + (m / 1440) * PW;
    const hm2 = (m) => `${String(Math.floor(m / 60) % 24).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;
    const names = rec.names || {};
    const groups = (ov.rooms || []).map((r) => [r.name, r.lights.map((l) => l.entity_id).filter((e) => rec.lights[e])]).filter((g) => g[1].length);
    const ctx = Object.keys(rec.ctx || {});
    const rows = groups.reduce((n, g) => n + g[1].length, 0);
    const H = 52 + ctx.length * 13 + 14 + rows * (ROW + GAP) + groups.length * 16 + 8;
    const mi = { ...(rec.mode_info || {}), ...(rec.labels || {}) };
    let svg = `<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" class="day">
      <defs><pattern id="hatch" width="5" height="5" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="5" height="5" fill="var(--card-background-color)"/><line x1="0" y1="0" x2="0" y2="5" stroke="var(--secondary-text-color)" stroke-width="1.6"/></pattern></defs>`;
    for (let h = 0; h <= 24; h += 2) svg += `<line x1="${x(h * 60)}" x2="${x(h * 60)}" y1="20" y2="${H}" class="grid"/><text x="${x(h * 60)}" y="13" text-anchor="middle" class="ax">${hm2(h * 60)}</text>`;
    // modes
    let y = 22;
    svg += `<text x="0" y="${y + 14}" class="lb b">Mode</text>`;
    const md = rec.modes || [];
    for (let i = 0; i < md.length;) {
      let j = i + 1; while (j < md.length && md[j] === md[i]) j++;
      if (md[i]) {
        const w = Math.max(1, x(j) - x(i) - 2), title = mi[md[i]] || md[i];
        svg += `<g class="tip" data-tip="${esc(`${title}: ${hm2(i)}–${hm2(j)}`)}"><rect x="${x(i) + 1}" y="${y}" width="${w}" height="20" rx="4" fill="${this._color(md[i])}"/>
          ${w > 54 ? `<text x="${x(i) + 1 + w / 2}" y="${y + 14}" text-anchor="middle" class="ml">${esc(title)}</text>` : ""}</g>`;
      }
      i = j;
    }
    y += 28;
    for (const n of ctx) {
      const v = rec.ctx[n];
      svg += `<text x="10" y="${y + 9}" class="lb s">${esc(n)}</text>`;
      for (let i = 0; i < v.length;) {
        let j = i + 1; while (j < v.length && v[j] === v[i]) j++;
        if (v[i]) svg += `<rect class="tip ctx" data-tip="${esc(`${n}: ${hm2(i)}–${hm2(j)}`)}" x="${x(i)}" y="${y + 2}" width="${Math.max(1, x(j) - x(i))}" height="8" rx="2"/>`;
        i = j;
      }
      y += 13;
    }
    y += 10;
    const ovBy = {};
    for (const o of rec.ov || []) (ovBy[o[1]] = ovBy[o[1]] || []).push(o);
    const person = ov.person;
    for (const [room, ents] of groups) {
      svg += `<text x="0" y="${y + 11}" class="lb rm">${esc(room.toUpperCase())}</text>`;
      y += 16;
      for (const e of ents) {
        const v = rec.lights[e] || [];
        svg += `<text x="10" y="${y + ROW - 5}" class="lb">${esc(names[e] || e.split(".")[1])}</text><rect x="${LW}" y="${y}" width="${PW}" height="${ROW}" rx="4" class="track"/>`;
        const key = (p) => (p == null ? "n" : Array.isArray(p) ? `${p[0]}/${p[1]}` : String(p));
        for (let i = 0; i < v.length;) {
          let j = i + 1; while (j < v.length && key(v[j]) === key(v[i])) j++;
          const p = v[i], x0 = x(i), w = Math.max(1, x(j) - x0);
          if (p === -1) svg += `<line x1="${x0}" x2="${x0 + w}" y1="${y + ROW / 2}" y2="${y + ROW / 2}" class="unav"/>`;
          else if (Array.isArray(p) && p[0] == null) {  // on, brightness not recorded (imported days)
            svg += `<rect class="tip unk" data-tip="${esc(`${names[e] || e}: on ${hm2(i)}–${hm2(j)} (brightness not recorded)`)}" x="${x0}" y="${y + 1}" width="${w}" height="${ROW - 2}" rx="2"/>`;
          } else if (Array.isArray(p)) {
            const [b, k] = p, h = Math.max(3, (ROW * b) / 100);
            svg += `<rect class="tip lt" data-tip="${esc(`${names[e] || e}: ${hm2(i)}–${hm2(j)} · ${mi[md[i]] || md[i] || ""} · ${b}%${k ? ` · ${k} K` : ""}`)}" x="${x0}" y="${y + ROW - h}" width="${w}" height="${h}" rx="${j - i > 3 ? 2 : 0}" fill="${k ? kelvinColor(k) : "url(#hatch)"}"/>`;
          }
          i = j;
        }
        if (real) for (const [m, , kind, who, to, scene, mode, why] of ovBy[e] || []) {
          const cx = x(m), cy = y + 3;
          const cls = who === person ? "you" : /HomeKit|switch|automation/i.test(who) ? "sw" : /reconstructed/.test(who) ? "rec" : "oth";
          const tip = `${names[e] || e}: ${kind === "scene" ? `scene ${scene}` : "by hand"} → ${to} at ${hm2(m)} (${who}); mode ${mi[mode] || mode}; the controller wanted: ${why}`;
          svg += kind === "scene"
            ? `<path class="tip mks" data-tip="${esc(tip)}" d="M${cx} ${cy - 4}L${cx + 4} ${cy}L${cx} ${cy + 4}L${cx - 4} ${cy}Z"/>`
            : `<circle class="tip mk ${cls}" data-tip="${esc(tip)}" cx="${cx}" cy="${cy}" r="4"/>`;
        }
        y += ROW + GAP;
      }
    }
    return svg + "</svg>";
  }

  _wireTips() {
    const root = this.shadowRoot;
    root.querySelectorAll(".tip").forEach((el) => {
      el.addEventListener("mouseenter", (e) => this._tip(e, el.dataset.tip));
      el.addEventListener("mousemove", (e) => this._tip(e, el.dataset.tip));
      el.addEventListener("mouseleave", () => { const t = root.querySelector(".gtip"); if (t) t.hidden = true; });
    });
  }
  _tip(e, text) {
    let t = this.shadowRoot.querySelector(".gtip");
    if (!t) { t = document.createElement("div"); t.className = "gtip"; this.shadowRoot.appendChild(t); }
    t.textContent = text;
    t.hidden = false;
    const w = Math.min(360, window.innerWidth - 24);
    t.style.maxWidth = `${w}px`;
    t.style.left = `${Math.min(e.clientX + 14, window.innerWidth - w - 12)}px`;
    t.style.top = `${e.clientY + 16}px`;
  }
}

const CSS = `
.n-top{display:grid;grid-template-columns:minmax(0,1.25fr) minmax(0,1fr) minmax(0,1fr);gap:16px}.n-top>.card{margin-bottom:16px}
.n-model{display:grid;grid-template-columns:minmax(260px,330px) minmax(0,1fr);gap:16px}
@media (max-width:1000px){.n-top,.n-model{grid-template-columns:1fr}}
.n-h{font-size:12px;letter-spacing:.08em;text-transform:uppercase;color:var(--secondary-text-color);font-weight:600;margin-bottom:10px}
.n-mode{border-left:6px solid var(--mode)}
.n-chips{display:flex;flex-wrap:wrap;gap:6px;margin-top:10px}
.n-chip{font-size:12px;padding:3px 10px;border-radius:999px;background:var(--secondary-background-color);color:var(--secondary-text-color)}.n-chip b{color:var(--primary-text-color);font-weight:600}
.n-big{font-size:38px;font-weight:700;font-variant-numeric:tabular-nums}
.n-bar{display:flex;height:12px;border-radius:999px;overflow:hidden;margin:10px 0;background:var(--secondary-background-color)}.n-bar span{display:block;height:100%}
.n-legend{display:grid;grid-template-columns:1fr 1fr;gap:4px 12px}
.n-leg{display:flex;align-items:center;gap:8px;font:inherit;font-size:13px;color:inherit;background:none;border:0;border-radius:6px;padding:3px 5px;cursor:pointer;text-align:left}
.n-leg:hover,.n-leg.on{background:var(--secondary-background-color)}.n-leg i{width:10px;height:10px;border-radius:3px;flex:none}.n-leg .c{margin-left:auto;color:var(--secondary-text-color)}
.n-warn{margin-top:12px;font-size:13px;line-height:1.4;background:color-mix(in srgb,#e3a21a 12%,transparent);border:1px solid color-mix(in srgb,#e3a21a 45%,transparent);border-radius:10px;padding:9px 11px}
.n-what{font-size:16px;font-weight:600;margin:2px 0 6px}
.n-list{list-style:none;padding:0;margin:4px 0 0;font-size:13px}.n-list li{display:flex;gap:8px;padding:2px 0}
.n-on{color:#2ea86b;font-weight:600}.n-off{color:var(--secondary-text-color);text-decoration:line-through}.n-dim,.n-bright{color:#e3a21a}
li .n-off{color:#d9534f;text-decoration:none}
.n-tl{position:relative;height:94px}
.n-band{position:absolute;top:6px;height:26px;border-radius:6px;font-size:11px;padding:6px 8px;white-space:nowrap;overflow:hidden;color:#191919;font-weight:600}
.n-band.fut{opacity:.55;background-image:repeating-linear-gradient(135deg,rgba(255,255,255,.25) 0 6px,transparent 6px 12px)!important}
.n-now{position:absolute;top:0;bottom:16px;width:2px;background:var(--primary-text-color)}
.n-ev{position:absolute;top:36px;width:1px;background:var(--secondary-text-color)}
.n-evl{position:absolute;font-size:10.5px;color:var(--secondary-text-color);transform:translateX(-50%);white-space:nowrap}
.n-hours{position:absolute;left:0;right:0;bottom:0;height:14px}.n-hours span{position:absolute;font-size:10px;color:var(--secondary-text-color);transform:translateX(-50%)}
.n-ladder{list-style:none;margin:0;padding:0}
.n-ladder li{display:grid;grid-template-columns:18px 1fr;gap:10px;padding:7px 9px;border-radius:10px;position:relative}
.n-ladder li .dot{width:12px;height:12px;border-radius:50%;margin-top:3px;border:2px solid var(--mode);background:var(--card-background-color);z-index:1}
.n-ladder li::before{content:"";position:absolute;left:15px;top:22px;bottom:-8px;width:2px;background:var(--divider-color)}.n-ladder li:last-child::before{display:none}
.n-ladder .t{font-weight:600;font-size:14px}.n-ladder .x{font-size:12.5px;color:var(--secondary-text-color);margin-top:2px}
.n-ladder li.no .t{color:var(--secondary-text-color)}.n-ladder li.skip{opacity:.45}
.n-ladder li.hit{background:color-mix(in srgb,var(--mode) 14%,transparent);outline:1px solid var(--mode)}.n-ladder li.hit .dot{background:var(--mode)}
.n-win{font-size:10.5px;padding:1px 7px;border-radius:999px;background:var(--mode);color:#191919;font-weight:700;margin-left:4px}
.n-flow{display:grid;grid-template-columns:1fr 28px 1fr 28px 1.25fr;margin-bottom:10px}
@media (max-width:1000px){.n-flow{grid-template-columns:1fr}.n-arrow{transform:rotate(90deg)}}
.n-box{background:var(--secondary-background-color);border-radius:12px;padding:12px 14px}.n-box h4{margin:0 0 8px;font-size:12px;text-transform:uppercase;letter-spacing:.07em;color:var(--secondary-text-color)}
.n-arrow{display:grid;place-items:center;color:var(--secondary-text-color);font-size:18px}
.n-r{display:flex;justify-content:space-between;gap:8px;font-size:13px;padding:3px 0}
.n-mod{display:flex;gap:8px;font-size:13px;padding:4px 0}
.n-mod .sw{width:28px;height:16px;border-radius:999px;background:var(--divider-color);flex:none;position:relative;margin-top:1px}
.n-mod .sw::after{content:"";position:absolute;width:12px;height:12px;border-radius:50%;background:var(--secondary-text-color);top:2px;left:2px}
.n-mod.on .sw{background:color-mix(in srgb,#2ea86b 45%,transparent)}.n-mod.on .sw::after{left:14px;background:#2ea86b}
.n-ctl{font-size:11px;padding:2px 8px;border-radius:6px;font-weight:600;white-space:nowrap;align-self:center;color:var(--c);background:color-mix(in srgb,var(--c) 18%,transparent)}
.n-trace{flex-basis:100%;margin:6px 0 2px 30px;font-size:12px;color:var(--secondary-text-color);border-left:2px solid var(--divider-color);padding-left:10px}
.n-trace div{padding:2px 0}.n-trace .k{display:inline-block;width:80px;color:var(--secondary-text-color);opacity:.75}.n-trace .fin{color:var(--primary-text-color);font-weight:600}
.n-dimmed{opacity:.25}
.n-modes summary{cursor:pointer;font-weight:600}
.dayrow{gap:6px;margin-bottom:12px}.chip{background:transparent;border:1px solid var(--divider-color);border-radius:16px;padding:4px 12px;font:inherit;font-size:13px;color:inherit;cursor:pointer}
.chip.on{border-color:var(--primary-text-color);font-weight:600}.sep{width:12px}
.plandate,.daypick{font:inherit;font-size:13px;padding:3px 6px;border:1px solid var(--divider-color);border-radius:8px;background:var(--card-background-color);color:inherit}
.dayscroll{overflow-x:auto}
svg.day text{fill:var(--primary-text-color);font-size:12px}svg.day .ax,svg.day .s,svg.day .rm{fill:var(--secondary-text-color)}svg.day .s,svg.day .rm{font-size:11px}svg.day .b,svg.day .rm{font-weight:600}
svg.day .ml{fill:#191919;font-weight:600;pointer-events:none}svg.day .grid{stroke:var(--divider-color)}svg.day .track{fill:var(--secondary-background-color,rgba(127,127,127,.12))}
svg.day .ctx{fill:var(--secondary-text-color);opacity:.55}svg.day .lt{stroke:rgba(120,100,60,.55);stroke-width:.75}svg.day .unav{stroke:var(--secondary-text-color);stroke-dasharray:2 3}
svg.day .mk{stroke:var(--card-background-color);stroke-width:1.5}svg.day .mk.you,.mk.you{fill:#257de0;color:#257de0}svg.day .mk.oth,.mk.oth{fill:#f47230;color:#f47230}svg.day .mk.sw,.mk.sw{fill:var(--secondary-text-color);color:var(--secondary-text-color)}
svg.day .unk{fill:transparent;stroke:var(--secondary-text-color);stroke-width:1;stroke-dasharray:3 2}
svg.day .mk.rec,.mk.rec{fill:#6a4ce2;color:#6a4ce2}
svg.day .mks{fill:var(--card-background-color);stroke:var(--primary-text-color);stroke-width:1.5}
.legend{display:flex;flex-wrap:wrap;gap:14px;margin-top:10px;align-items:center}.legend i{display:inline-block;width:12px;height:12px;border-radius:3px;vertical-align:-2px;margin-right:5px}
.legend .kbar{width:90px;background:linear-gradient(90deg,#ff9329,#ffbe78,#ffefdc,#e8f0ff);border:1px solid var(--divider-color)}
.legend .unk{border:1px dashed var(--secondary-text-color)}
.legend .hatch{background:repeating-linear-gradient(45deg,var(--secondary-text-color) 0 2px,transparent 2px 5px)}
:host{display:block;min-height:100vh;background:var(--primary-background-color);color:var(--primary-text-color);font-family:var(--paper-font-body1_-_font-family,system-ui,sans-serif);--r:12px}
.top{display:flex;align-items:center;gap:12px;padding:8px 16px;background:var(--app-header-background-color,var(--primary-color));color:var(--app-header-text-color,#fff);position:sticky;top:0;z-index:2;flex-wrap:wrap}
.top h1{font-size:20px;font-weight:500;margin:0 12px 0 0}
nav{display:flex;gap:4px}
.tab{background:transparent;border:0;color:inherit;opacity:.75;padding:10px 12px;font:inherit;cursor:pointer;border-bottom:2px solid transparent}
.tab.on{opacity:1;border-bottom-color:currentColor}
main{padding:16px;max-width:1400px;margin:0 auto}
.err{background:var(--error-color,#db4437);color:#fff;padding:8px 16px}
.card{background:var(--card-background-color);border-radius:var(--ha-card-border-radius,var(--r));box-shadow:var(--ha-card-box-shadow,none);border:1px solid var(--divider-color);margin-bottom:16px}
.pad{padding:16px}
h2{font-size:17px;font-weight:600;margin:0 0 6px}h2.sec{margin:20px 4px 10px}h3{font-size:15px;margin:0}
p{margin:6px 0;line-height:1.45}
.muted{color:var(--secondary-text-color)}.small{font-size:13px;color:var(--secondary-text-color);line-height:1.4}
.row{display:flex;align-items:center;gap:8px;flex-wrap:wrap}.grow{flex:1;min-width:0}
.cols{display:grid;grid-template-columns:minmax(0,1.2fr) minmax(0,1fr);gap:16px}.cols>*{min-width:0}
@media (max-width:900px){.cols{grid-template-columns:1fr}}
.hero{display:flex;gap:16px;align-items:center;padding:20px;border-left:6px solid var(--mode)}
.badge{width:56px;height:56px;border-radius:50%;background:var(--mode);display:grid;place-items:center;color:#fff;flex:none}
.badge ha-icon{--mdc-icon-size:30px}
.eyebrow{font-size:12px;text-transform:uppercase;letter-spacing:.06em;color:var(--secondary-text-color)}
.mode{font-size:28px;font-weight:600}.since{font-size:14px;font-weight:400;color:var(--secondary-text-color)}
.note{font-size:13px;background:var(--secondary-background-color);padding:6px 10px;border-radius:8px;display:inline-block}
.curve{display:flex;gap:10px;align-items:center;font-size:14px}
.swatch{width:40px;height:40px;border-radius:50%;border:1px solid var(--divider-color);box-shadow:0 0 18px 2px rgba(255,200,120,.35)}
.ladder{list-style:none;padding:0;margin:10px 0 0}
.ladder li{display:grid;grid-template-columns:14px 110px 40px 1fr;gap:8px;align-items:baseline;padding:7px 8px;border-radius:8px}
.ladder li .dot{width:10px;height:10px;border-radius:50%;background:var(--mode);align-self:center}
.ladder li.no{opacity:.75}.ladder li.skip{opacity:.4}
.ladder li.hit{background:var(--secondary-background-color);outline:2px solid var(--mode)}
.ladder .q{font-weight:600}.ladder .ans{font-weight:600}.ladder li.hit .ans{color:var(--primary-text-color)}
.ladder .why{font-size:13px;color:var(--secondary-text-color)}
.modes{list-style:none;padding:0;margin:8px 0 0;display:grid;gap:8px}
.modes li{display:grid;grid-template-columns:130px 1fr;gap:10px;align-items:baseline;font-size:13px}
.modes li.cur .chip{outline:2px solid var(--primary-text-color)}
.chip{display:inline-flex;align-items:center;gap:4px;padding:3px 10px 3px 6px;border-radius:999px;font-size:13px;background:color-mix(in srgb,var(--mode) 18%,transparent);border:1px solid var(--mode);white-space:nowrap}
.chip ha-icon{--mdc-icon-size:16px;color:var(--mode)}
.chips{display:flex;flex-wrap:wrap;gap:6px}
.rooms{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:16px}
.room{padding:14px 16px;margin:0}
.room header{display:flex;align-items:center;gap:8px;margin-bottom:6px}.room header h3{flex:1;font-size:16px}
.status{font-size:12px;padding:2px 8px;border-radius:999px;border:1px solid var(--divider-color);cursor:help}
.status.s-manual{border-color:var(--warning-color,#fbb315)}.status.s-scene{border-color:var(--info-color,#338ced)}
.status::before{content:"";display:inline-block;width:7px;height:7px;border-radius:50%;margin-right:5px;background:var(--success-color,#0aac23)}
.status.s-manual::before{background:var(--warning-color,#fbb315)}.status.s-scene::before{background:var(--info-color,#338ced)}
.live{font:inherit;font-size:12px;padding:3px 10px;border-radius:999px;border:1px solid var(--divider-color);background:transparent;color:var(--secondary-text-color);cursor:pointer}
.live.on{background:var(--primary-color);border-color:var(--primary-color);color:var(--text-primary-color,#fff)}
.lights{list-style:none;padding:0;margin:0}
.lights li{display:flex;gap:12px;padding:8px 0;border-top:1px solid var(--divider-color)}
.lights li:first-child{border-top:0}
.ln{font-size:14px}
.bulb{width:18px;height:18px;border-radius:50%;flex:none;margin-top:2px;border:2px solid var(--divider-color);background:var(--glow)}
.bulb.lit{border-color:transparent;box-shadow:0 0 10px 2px var(--glow)}
.bulb.gone{border-style:dashed}
.mini{display:inline-block;font-size:11px;padding:1px 7px;margin:4px 4px 0 0;border-radius:999px;background:var(--secondary-background-color);color:var(--secondary-text-color)}
.pill{font:inherit;font-size:13px;padding:5px 12px;border-radius:999px;border:1px solid var(--divider-color);background:transparent;color:var(--primary-text-color);cursor:pointer}
.pill.on{background:var(--primary-color);border-color:var(--primary-color);color:var(--text-primary-color,#fff)}
.primary{font:inherit;font-size:14px;padding:7px 16px;border-radius:999px;border:0;background:var(--primary-color);color:var(--text-primary-color,#fff);cursor:pointer}
.link{font:inherit;font-size:13px;background:none;border:0;color:var(--primary-color);cursor:pointer;padding:4px 0}
.tlwrap{position:relative;overflow-x:auto;margin-top:8px}
svg text{font-family:inherit}
.grid{stroke:var(--divider-color);stroke-width:1}.rowline{stroke:var(--divider-color);stroke-dasharray:2 4}
.axis{font-size:11px;fill:var(--secondary-text-color)}.lbl{font-size:12px;fill:var(--primary-text-color)}
.seg{font-size:12px;fill:#fff;font-weight:600;pointer-events:none}
.ctl{stroke:var(--secondary-text-color);stroke-width:2;stroke-linecap:round}.ctl.shadow{stroke-dasharray:2 2;opacity:.6}
circle.hit{fill:transparent}
.k-human{fill:var(--primary-text-color);stroke:var(--card-background-color);stroke-width:2}
rect.k-scene{fill:var(--card-background-color);stroke:var(--primary-text-color);stroke-width:2}
.nowline{stroke:var(--primary-text-color);stroke-width:1.5;stroke-dasharray:3 3}
.key{display:inline-block;width:10px;height:10px;margin:0 2px;vertical-align:-1px;flex:none}
span.key.k-ctl{width:3px;height:12px;background:var(--secondary-text-color);border-radius:2px}
span.key.k-human{border-radius:50%;background:var(--primary-text-color)}
span.key.k-scene{border:2px solid var(--primary-text-color);transform:rotate(45deg);width:7px;height:7px}
span.key.k-mode{border-radius:3px}span.key.k-ok{border-radius:50%;background:var(--success-color,#0aac23)}
.feed{list-style:none;padding:0;margin:8px 0 0;font-size:14px}
.feed li{display:flex;gap:10px;align-items:baseline;padding:5px 0;border-top:1px solid var(--divider-color)}
.feed li.dayhead{border:0;padding-top:12px;font-weight:600;font-size:13px;color:var(--secondary-text-color)}
.feed .time{font-variant-numeric:tabular-nums;color:var(--secondary-text-color);min-width:48px}
.steps{margin:8px 0 0;padding-left:20px;line-height:1.5}.steps li{margin-bottom:6px}
.kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin:10px 0 14px}
.kpis div{background:var(--secondary-background-color);border-radius:10px;padding:10px;text-align:center}
.kpis b{display:block;font-size:24px}.kpis span{font-size:12px;color:var(--secondary-text-color)}
.bars{list-style:none;padding:0;margin:6px 0 14px}
.bars li{display:grid;grid-template-columns:110px 1fr 36px;gap:8px;align-items:center;font-size:13px;padding:3px 0}
.bar{display:block;height:10px;background:var(--secondary-background-color);border-radius:4px;overflow:hidden}
.bar>span{display:block;height:100%;background:var(--primary-color);border-radius:0 4px 4px 0}
.bv{text-align:right;font-variant-numeric:tabular-nums}
.sugg h3{font-size:15px}.sugg .q{font-weight:600;margin-top:12px}
.conf{display:grid;grid-template-columns:160px 1fr;gap:10px;align-items:center;margin:8px 0}
.evid{display:flex;gap:24px;flex-wrap:wrap;margin:10px 0 4px}
.strip{display:flex;gap:2px;margin-top:4px}
.cell{width:9px;height:18px;border-radius:2px;background:var(--secondary-background-color)}.cell.f{background:var(--primary-color)}
.hist{display:flex;gap:2px;align-items:flex-end;height:34px;margin-top:4px}
.hb{width:7px;background:var(--primary-color);border-radius:2px 2px 0 0}
.haxis{display:flex;justify-content:space-between;font-size:10px;color:var(--secondary-text-color);width:216px}
details summary{cursor:pointer}
.gtip{position:fixed;z-index:10;background:var(--card-background-color);color:var(--primary-text-color);border:1px solid var(--divider-color);box-shadow:0 4px 16px rgba(0,0,0,.25);border-radius:8px;padding:8px 10px;font-size:13px;line-height:1.4;pointer-events:none}

  /* Right now, condensed */
  .c-head { display: flex; align-items: center; gap: 12px; }
  .badge.sm { width: 38px; height: 38px; flex: none; }
  .badge.sm ha-icon { --mdc-icon-size: 22px; }
  .c-mode { font-size: 17px; font-weight: 600; }
  .c-mode .muted { font-size: 13px; font-weight: 400; }
  .c-desk { margin-top: 3px; font-size: 13px; color: var(--secondary-text-color); }
  .c-desk ha-icon { --mdc-icon-size: 15px; vertical-align: -2px; margin-right: 2px; }
  .c-desk b { color: var(--primary-text-color); }
  .curve.sm { display: inline-flex; align-items: center; gap: 5px; margin-left: 6px; font-size: 12.5px; font-weight: 400; color: var(--secondary-text-color); white-space: nowrap; }
  .curve.sm .swatch { width: 10px; height: 10px; border-radius: 50%; flex: none; }
  .c-key { margin-left: auto; display: inline-flex; align-items: center; gap: 5px; text-transform: none; letter-spacing: 0; font-weight: 400; }
  .c-key i { width: 14px; height: 8px; border-radius: 2px; display: inline-block; }
  .c-key i.rec { background: #f5c46b; }
  .c-key i.plan { background: rgba(245, 196, 107, .25); border: 1px dashed #f5c46b; box-sizing: border-box; margin-left: 6px; }
  .c-lights { display: flex; flex-direction: column; gap: 10px; }
  .c-h { font-size: 12px; font-weight: 600; text-transform: uppercase; letter-spacing: .05em; color: var(--secondary-text-color); display: flex; align-items: center; gap: 6px; margin-bottom: 6px; }
  .c-h i { width: 8px; height: 8px; border-radius: 50%; display: inline-block; }
  .c-h .c { font-weight: 500; opacity: .7; }
  .c-h .muted { text-transform: none; letter-spacing: 0; font-weight: 400; }
  .c-pills { display: flex; flex-wrap: wrap; gap: 5px; }
  .c-pill { display: inline-flex; align-items: center; gap: 6px; padding: 3px 9px 3px 7px; border-radius: 999px; border: 1px solid var(--divider-color);
    background: none; color: var(--secondary-text-color); font: inherit; font-size: 12.5px; cursor: pointer; }
  .c-pill.on { color: var(--primary-text-color); }
  .c-pill.open { border-color: var(--primary-text-color); }
  .c-pill .dot { width: 9px; height: 9px; border-radius: 50%; background: var(--glow); border: 1px solid var(--divider-color); flex: none; }
  .c-pill.on .dot { border-color: transparent; box-shadow: 0 0 6px var(--glow); }
  .c-pill .v { opacity: .65; font-variant-numeric: tabular-nums; }
  .c-pill .w { opacity: .65; font-size: 11.5px; }
  .c-trace { border-top: 1px solid var(--divider-color); padding-top: 8px; font-size: 13px; }
  .c-grid { display: grid; grid-template-columns: minmax(56px, 110px) 1fr; column-gap: 8px; row-gap: 3px; position: relative; align-items: center; }
  @media (max-width: 600px) { .c-grid { grid-template-columns: 76px 1fr; } }
  .c-lab { font-size: 11.5px; color: var(--secondary-text-color); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .c-lane { width: 100%; height: 14px; display: block; background: color-mix(in srgb, var(--primary-text-color) 4%, transparent); border-radius: 3px; }
  .c-lane.mode { height: 8px; background: none; }
  .c-lab.mode { font-size: 10.5px; text-transform: uppercase; letter-spacing: .05em; }
  .c-lane rect.rec { fill: var(--f); }
  .c-lane rect.plan { fill: var(--f); fill-opacity: .25; stroke: var(--f); stroke-width: 1; stroke-dasharray: 3 2; vector-effect: non-scaling-stroke; }
  .c-lane line.now { stroke: var(--primary-text-color); stroke-width: 1.5; vector-effect: non-scaling-stroke; opacity: .8; }
  .c-hours { grid-column: 2; position: relative; height: 14px; font-size: 10.5px; color: var(--secondary-text-color); }
  .c-hours span { position: absolute; transform: translateX(-50%); }
  .c-rooms { display: flex; flex-wrap: wrap; gap: 8px; }
  .c-room { display: inline-flex; align-items: center; gap: 6px; font-size: 13px; }
  .c-more summary { cursor: pointer; font-weight: 600; font-size: 13px; color: var(--secondary-text-color); }
  main > .card + .card { margin-top: 10px; }
`;

customElements.define("light-controller-panel", LightControllerPanel);
