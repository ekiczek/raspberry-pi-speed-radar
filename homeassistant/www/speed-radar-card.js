/*
 * speed-radar-card: per-vehicle speed scatter, speed distribution and summary
 * figures for the Speed Radar, read from Home Assistant's history.
 *
 *   type: custom:speed-radar-card
 *   entity: sensor.speed_radar_last_vehicle_speed
 *   speed_limit_entity: sensor.speed_radar_speed_limit   # or speed_limit: 25
 *   hours: 24                                            # initial range
 *
 * History comes from the recorder (10 days by default), so the longest range
 * offered is 7 days. Each vehicle is one recorded state of the entity (the
 * sensor uses force_update), timed by the radar's own "ts" attribute.
 */
const RANGES = [
  { hours: 1, label: "1 hour" },
  { hours: 6, label: "6 hours" },
  { hours: 24, label: "24 hours" },
  { hours: 72, label: "3 days" },
  { hours: 168, label: "7 days" },
];
const DIRECTIONS = [
  { key: "all", label: "Both directions" },
  { key: "approaching", label: "Approaching" },
  { key: "receding", label: "Receding" },
];

const STYLE = `
  :host { display: block; }
  .viz-root {
    --surface-1: var(--ha-card-background, var(--card-background-color, #ffffff));
    --text-primary: var(--primary-text-color, #191919);
    --text-secondary: var(--secondary-text-color, #666666);
    --grid: #e7e7e7; --axis: #c2c2c2;
    --under: #257de0; --over: #dc3c3d;
    --wash: rgba(11,11,11,0.05);
    font-family: var(--ha-font-family-body, system-ui, -apple-system, "Segoe UI", sans-serif);
    color: var(--text-primary);
    padding: 16px; position: relative;
  }
  .viz-root.dark { --grid: #303030; --axis: #474747; --under: #338ced; --over: #dc3c3d; --wash: rgba(255,255,255,0.06); }
  .head { display: flex; flex-wrap: wrap; gap: 8px 12px; align-items: center; justify-content: space-between; margin-bottom: 16px; }
  h2 { font-size: 20px; font-weight: 500; margin: 0; }
  .filters { display: flex; flex-wrap: wrap; gap: 8px; }
  .seg { display: inline-flex; border: 1px solid var(--axis); border-radius: 8px; overflow: hidden; }
  .seg button { font: inherit; font-size: 13px; border: 0; background: none; color: var(--text-secondary); padding: 5px 10px; cursor: pointer; }
  .seg button + button { border-left: 1px solid var(--axis); }
  .seg button[aria-pressed="true"] { background: var(--wash); color: var(--text-primary); font-weight: 600; }
  .tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(110px, 1fr)); gap: 12px; margin-bottom: 20px; }
  .tile .label { font-size: 13px; color: var(--text-secondary); }
  .tile .value { font-size: 28px; font-weight: 600; line-height: 1.2; }
  .tile .sub { font-size: 12px; color: var(--text-secondary); }
  .chart-title { font-size: 14px; font-weight: 600; margin: 4px 0 2px; }
  .chart-sub { font-size: 12px; color: var(--text-secondary); margin-bottom: 4px; }
  .legend { display: flex; gap: 16px; font-size: 12px; color: var(--text-secondary); margin: 0 0 6px; }
  .legend span { display: inline-flex; align-items: center; gap: 6px; }
  .legend i { width: 8px; height: 8px; border-radius: 50%; display: inline-block; }
  svg { display: block; width: 100%; overflow: visible; }
  svg text { fill: var(--text-secondary); font-size: 11px; font-variant-numeric: tabular-nums; }
  .chart { margin-bottom: 20px; position: relative; }
  .tip { position: absolute; pointer-events: none; background: var(--surface-1); border: 1px solid var(--axis);
         border-radius: 8px; padding: 6px 10px; font-size: 12px; box-shadow: 0 2px 8px rgba(0,0,0,0.15);
         display: none; white-space: nowrap; z-index: 2; }
  .tip strong { display: block; font-size: 14px; color: var(--text-primary); }
  .tip span { color: var(--text-secondary); }
  .empty { color: var(--text-secondary); padding: 24px 0; text-align: center; }
  details { font-size: 13px; color: var(--text-secondary); }
  summary { cursor: pointer; }
  table { border-collapse: collapse; margin-top: 8px; font-variant-numeric: tabular-nums; }
  td, th { padding: 2px 16px 2px 0; text-align: right; }
  th { font-weight: 600; color: var(--text-primary); }
  .bar { cursor: default; }
  .bar:hover, .bar:focus { opacity: 0.8; outline: none; }
`;

function svgEl(tag, attrs, parent) {
  const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs || {})) el.setAttribute(k, v);
  if (parent) parent.appendChild(el);
  return el;
}

function el(tag, attrs, text, parent) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) e.setAttribute(k, v);
  if (text !== undefined && text !== null) e.textContent = text;
  if (parent) parent.appendChild(e);
  return e;
}

function percentile(sorted, p) {
  if (!sorted.length) return null;
  const rank = Math.ceil((p / 100) * sorted.length);
  return sorted[Math.min(sorted.length, Math.max(1, rank)) - 1];
}

class SpeedRadarCard extends HTMLElement {
  setConfig(config) {
    if (!config.entity) throw new Error("entity is required");
    this._config = config;
    this._hours = config.hours || 24;
    this._direction = "all";
    this._vehicles = [];
    this._loadedHours = 0;
    if (!this.shadowRoot) {
      this.attachShadow({ mode: "open" });
      const style = document.createElement("style");
      style.textContent = STYLE;
      this._card = document.createElement("ha-card");
      this._root = el("div", { class: "viz-root" }, null, this._card);
      this.shadowRoot.append(style, this._card);
      this._resize = new ResizeObserver(() => this._render());
      this._resize.observe(this._card);
    }
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    this._root.classList.toggle("dark", !!(hass.themes && hass.themes.darkMode));
    const st = hass.states[this._config.entity];
    if (first) {
      this._load();
      return;
    }
    // Append new vehicles live as they arrive.
    if (st && st.last_updated !== this._lastUpdated) {
      this._lastUpdated = st.last_updated;
      const v = this._vehicleFrom(st.state, st.attributes, Date.parse(st.last_updated) / 1000);
      if (v && !this._vehicles.some((x) => x.ts === v.ts)) {
        this._vehicles.push(v);
        this._render();
      }
    }
  }

  getCardSize() {
    return 12;
  }

  getGridOptions() {
    return { columns: "full", min_columns: 6 };
  }

  _speedLimit() {
    const id = this._config.speed_limit_entity;
    const st = id && this._hass && this._hass.states[id];
    const fromEntity = st ? parseFloat(st.state) : NaN;
    return Number.isFinite(fromEntity) ? fromEntity : this._config.speed_limit || 25;
  }

  _vehicleFrom(state, attrs, fallbackTs) {
    const speed = parseFloat(state);
    if (!Number.isFinite(speed)) return null;
    const a = attrs || {};
    const ts = typeof a.ts === "number" ? a.ts : fallbackTs;
    return { speed, ts, direction: a.direction || "unknown" };
  }

  async _load() {
    const hours = Math.max(...RANGES.map((r) => r.hours), this._hours);
    const end = new Date();
    const start = new Date(end.getTime() - hours * 3600 * 1000);
    this._loading = true;
    this._render();
    try {
      const res = await this._hass.callWS({
        type: "history/history_during_period",
        start_time: start.toISOString(),
        end_time: end.toISOString(),
        entity_ids: [this._config.entity],
        minimal_response: false,
        no_attributes: false,
        significant_changes_only: false,
      });
      const rows = res[this._config.entity] || [];
      const seen = new Set();
      this._vehicles = [];
      for (const r of rows) {
        const v = this._vehicleFrom(r.s, r.a, r.lu !== undefined ? r.lu : r.lc);
        if (!v || v.ts < start.getTime() / 1000 || seen.has(v.ts)) continue;
        seen.add(v.ts);
        this._vehicles.push(v);
      }
      const st = this._hass.states[this._config.entity];
      this._lastUpdated = st && st.last_updated;
      this._error = null;
    } catch (e) {
      this._error = (e && e.message) || String(e);
    }
    this._loading = false;
    this._render();
  }

  _selected() {
    const since = Date.now() / 1000 - this._hours * 3600;
    return this._vehicles
      .filter((v) => v.ts >= since)
      .filter((v) => this._direction === "all" || v.direction === this._direction)
      .sort((a, b) => a.ts - b.ts);
  }

  _render() {
    if (!this._root || !this._hass) return;
    const root = this._root;
    root.replaceChildren();
    const limit = this._speedLimit();

    // Header and filters (one row above the charts)
    const head = el("div", { class: "head" }, null, root);
    el("h2", {}, this._config.title || "Speed radar", head);
    const filters = el("div", { class: "filters" }, null, head);
    this._segmented(filters, RANGES.map((r) => ({ key: r.hours, label: r.label })), this._hours, (k) => {
      this._hours = k;
      this._render();
    }, "Time range");
    this._segmented(filters, DIRECTIONS, this._direction, (k) => {
      this._direction = k;
      this._render();
    }, "Direction");

    if (this._error) {
      el("div", { class: "empty" }, `Could not load history: ${this._error}`, root);
      return;
    }
    if (this._loading) {
      el("div", { class: "empty" }, "Loading…", root);
      return;
    }
    const data = this._selected();
    const speeds = data.map((v) => v.speed).sort((a, b) => a - b);
    const over = data.filter((v) => v.speed > limit).length;

    // Figures
    const tiles = el("div", { class: "tiles" }, null, root);
    const tile = (label, value, sub) => {
      const t = el("div", { class: "tile" }, null, tiles);
      el("div", { class: "label" }, label, t);
      el("div", { class: "value" }, value, t);
      if (sub) el("div", { class: "sub" }, sub, t);
    };
    const fmt = (n) => (n === null || n === undefined ? "–" : `${Math.round(n)} mph`);
    const mean = speeds.length ? speeds.reduce((a, b) => a + b, 0) / speeds.length : null;
    tile("Vehicles", speeds.length.toLocaleString());
    tile("Over limit", over.toLocaleString(), speeds.length ? `${Math.round((100 * over) / speeds.length)}% of vehicles` : null);
    tile("Average", fmt(mean));
    tile("85th percentile", fmt(percentile(speeds, 85)), "85% drive at or below");
    tile("Fastest", fmt(speeds.length ? speeds[speeds.length - 1] : null));

    if (!data.length) {
      el("div", { class: "empty" }, "No vehicles recorded in this period.", root);
      return;
    }

    const width = Math.max(280, Math.floor(root.clientWidth - 32) || 600);
    const legend = () => {
      const lg = el("div", { class: "legend" }, null, root);
      const a = el("span", {}, null, lg);
      el("i", { style: "background: var(--under)" }, null, a);
      a.append(`At or under ${limit} mph`);
      const b = el("span", {}, null, lg);
      el("i", { style: "background: var(--over)" }, null, b);
      b.append(`Over ${limit} mph`);
    };

    el("div", { class: "chart-title" }, "Each vehicle", root);
    el("div", { class: "chart-sub" }, "Peak speed of each vehicle (mph)", root);
    legend();
    this._scatter(root, data, limit, width);

    el("div", { class: "chart-title" }, "Speed distribution", root);
    el("div", { class: "chart-sub" }, "Number of vehicles per 2 mph band", root);
    const bins = this._histogram(root, speeds, limit, width);

    // Table view
    const det = el("details", {}, null, root);
    el("summary", {}, "Data table", det);
    const table = el("table", {}, null, det);
    const hr = el("tr", {}, null, table);
    el("th", {}, "Speed (mph)", hr);
    el("th", {}, "Vehicles", hr);
    for (const b of bins) {
      const tr = el("tr", {}, null, table);
      el("td", {}, `${b.lo}–${b.lo + 1}`, tr);
      el("td", {}, String(b.count), tr);
    }
  }

  _segmented(parent, options, current, onPick, label) {
    const seg = el("div", { class: "seg", role: "group", "aria-label": label }, null, parent);
    for (const o of options) {
      const b = el("button", { type: "button", "aria-pressed": String(o.key === current) }, o.label, seg);
      b.addEventListener("click", () => onPick(o.key));
    }
  }

  _tooltip(container) {
    const tip = el("div", { class: "tip", role: "status" }, null, container);
    return {
      show(x, y, strong, detail) {
        tip.replaceChildren();
        el("strong", {}, strong, tip);
        el("span", {}, detail, tip);
        tip.style.display = "block";
        const w = tip.offsetWidth;
        const left = Math.min(Math.max(0, x - w / 2), container.clientWidth - w);
        tip.style.left = `${left}px`;
        tip.style.top = `${Math.max(0, y - tip.offsetHeight - 12)}px`;
      },
      hide() {
        tip.style.display = "none";
      },
    };
  }

  _scatter(root, data, limit, width) {
    const wrap = el("div", { class: "chart" }, null, root);
    const height = 240;
    const m = { l: 32, r: 8, t: 8, b: 24 };
    const end = Date.now() / 1000;
    const start = end - this._hours * 3600;
    const maxSpeed = Math.max(limit + 10, ...data.map((v) => v.speed));
    const yMax = Math.ceil(maxSpeed / 10) * 10;
    const x = (ts) => m.l + ((ts - start) / (end - start)) * (width - m.l - m.r);
    const y = (s) => m.t + (1 - s / yMax) * (height - m.t - m.b);
    const svg = svgEl("svg", {
      viewBox: `0 0 ${width} ${height}`, height,
      role: "img",
      "aria-label": `Scatter plot of ${data.length} vehicle speeds over the last ${this._hours} hours; speed limit ${limit} mph.`,
    }, wrap);

    for (let s = 0; s <= yMax; s += 10) {
      svgEl("line", { x1: m.l, x2: width - m.r, y1: y(s), y2: y(s), stroke: s === 0 ? "var(--axis)" : "var(--grid)", "stroke-width": 1 }, svg);
      svgEl("text", { x: m.l - 6, y: y(s) + 4, "text-anchor": "end" }, svg).textContent = s;
    }
    for (const t of this._timeTicks(start, end, width)) {
      svgEl("text", { x: x(t.ts), y: height - 6, "text-anchor": "middle" }, svg).textContent = t.label;
    }
    // Speed limit reference line, labeled
    svgEl("line", { x1: m.l, x2: width - m.r, y1: y(limit), y2: y(limit), stroke: "var(--over)", "stroke-width": 1 }, svg);
    // Label sits on a surface-colored halo so dots never make it unreadable.
    const limitLabel = svgEl("text", {
      x: m.l + 6, y: y(limit) - 5, "text-anchor": "start",
      stroke: "var(--surface-1)", "stroke-width": 4, "paint-order": "stroke", "stroke-linejoin": "round",
    }, svg);
    limitLabel.textContent = `Speed limit ${limit} mph`;

    const pts = data.map((v) => ({ v, px: x(v.ts), py: y(v.speed) }));
    for (const p of pts) {
      svgEl("circle", {
        cx: p.px, cy: p.py, r: 4,
        fill: p.v.speed > limit ? "var(--over)" : "var(--under)",
        stroke: "var(--surface-1)", "stroke-width": 2,
      }, svg);
    }
    svg.appendChild(limitLabel);
    const highlight = svgEl("circle", { r: 7, fill: "none", stroke: "var(--text-primary)", "stroke-width": 2, visibility: "hidden" }, svg);

    // Nearest-point hover: the pointer only has to be closest, within 24 px.
    const tip = this._tooltip(wrap);
    svg.addEventListener("pointermove", (ev) => {
      const box = svg.getBoundingClientRect();
      const sx = ((ev.clientX - box.left) / box.width) * width;
      const sy = ((ev.clientY - box.top) / box.height) * height;
      let best = null;
      let bestD = 24 * 24;
      for (const p of pts) {
        const d = (p.px - sx) ** 2 + (p.py - sy) ** 2;
        if (d < bestD) { bestD = d; best = p; }
      }
      if (!best) { tip.hide(); highlight.setAttribute("visibility", "hidden"); return; }
      highlight.setAttribute("cx", best.px);
      highlight.setAttribute("cy", best.py);
      highlight.setAttribute("visibility", "visible");
      const when = new Date(best.v.ts * 1000).toLocaleString([], { weekday: "short", hour: "numeric", minute: "2-digit" });
      const dir = best.v.direction === "unknown" ? "" : `${best.v.direction[0].toUpperCase()}${best.v.direction.slice(1)} · `;
      tip.show((best.px / width) * box.width, (best.py / height) * box.height, `${best.v.speed} mph`, `${dir}${when}`);
    });
    svg.addEventListener("pointerleave", () => { tip.hide(); highlight.setAttribute("visibility", "hidden"); });
  }

  _timeTicks(start, end, width) {
    // Steps in minutes, so the 1-hour and 6-hour ranges get useful labels too.
    const minutes = (end - start) / 60;
    const maxTicks = Math.max(2, Math.floor(width / 70));
    const steps = [10, 15, 30, 60, 120, 180, 360, 720, 1440, 2880];
    const step = steps.find((m) => minutes / m <= maxTicks) || 2880;
    const ticks = [];
    const d = new Date(start * 1000);
    d.setSeconds(0, 0);
    if (step < 60) {
      d.setMinutes(Math.ceil(d.getMinutes() / step) * step);
    } else {
      const hoursStep = Math.min(step / 60, 24);
      d.setMinutes(0);
      d.setHours(Math.ceil(d.getHours() / hoursStep) * hoursStep);
    }
    while (d.getTime() / 1000 <= end) {
      const ts = d.getTime() / 1000;
      if (ts >= start) {
        let label;
        if (step >= 1440 || (d.getHours() === 0 && d.getMinutes() === 0 && step >= 60)) {
          label = `${d.toLocaleDateString([], { weekday: "short" })} ${d.getDate()}`;
        } else if (step < 60) {
          label = d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
        } else {
          label = d.toLocaleTimeString([], { hour: "numeric" });
        }
        ticks.push({ ts, label });
      }
      d.setMinutes(d.getMinutes() + step);
    }
    return ticks;
  }

  _histogram(root, speeds, limit, width) {
    const wrap = el("div", { class: "chart" }, null, root);
    const height = 200;
    const m = { l: 32, r: 8, t: 8, b: 24 };
    // 2 mph bins aligned so that limit+1 starts a bin: no bin mixes over and under.
    const align = (limit + 1) % 2;
    const lo = Math.floor((speeds[0] - align) / 2) * 2 + align;
    const hi = speeds[speeds.length - 1];
    const bins = [];
    for (let b = lo; b <= hi; b += 2) bins.push({ lo: b, count: 0 });
    for (const s of speeds) bins[Math.floor((s - lo) / 2)].count += 1;
    const maxCount = Math.max(...bins.map((b) => b.count));
    const yStep = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000].find((s) => maxCount / s <= 5) || 1000;
    const yMax = Math.ceil(maxCount / yStep) * yStep;
    const band = (width - m.l - m.r) / bins.length;
    const barW = Math.max(2, Math.min(24, band - 2));
    const y = (c) => m.t + (1 - c / yMax) * (height - m.t - m.b);
    const svg = svgEl("svg", {
      viewBox: `0 0 ${width} ${height}`, height, role: "img",
      "aria-label": `Histogram of ${speeds.length} vehicle speeds in 2 mph bands.`,
    }, wrap);
    for (let c = 0; c <= yMax; c += yStep) {
      svgEl("line", { x1: m.l, x2: width - m.r, y1: y(c), y2: y(c), stroke: c === 0 ? "var(--axis)" : "var(--grid)", "stroke-width": 1 }, svg);
      svgEl("text", { x: m.l - 6, y: y(c) + 4, "text-anchor": "end" }, svg).textContent = c.toLocaleString();
    }
    const labelEvery = Math.ceil(28 / band);
    const tip = this._tooltip(wrap);
    bins.forEach((b, i) => {
      const cx = m.l + band * (i + 0.5);
      if (i % labelEvery === 0) svgEl("text", { x: m.l + band * i, y: height - 6, "text-anchor": "middle" }, svg).textContent = b.lo;
      const g = svgEl("g", { class: "bar", tabindex: 0 }, svg);
      // Hit target: the whole band, not just the painted bar.
      svgEl("rect", { x: m.l + band * i, y: m.t, width: band, height: height - m.t - m.b, fill: "transparent" }, g);
      if (b.count > 0) {
        const x0 = cx - barW / 2;
        const top = y(b.count);
        const base = y(0);
        const r = Math.min(4, base - top, barW / 2);
        svgEl("path", {
          d: `M${x0},${base} V${top + r} Q${x0},${top} ${x0 + r},${top} H${x0 + barW - r} Q${x0 + barW},${top} ${x0 + barW},${top + r} V${base} Z`,
          fill: b.lo > limit ? "var(--over)" : "var(--under)",
        }, g);
      }
      const show = () => {
        const box = svg.getBoundingClientRect();
        tip.show((cx / width) * box.width, (y(b.count) / height) * box.height,
          `${b.count.toLocaleString()} vehicle${b.count === 1 ? "" : "s"}`, `${b.lo}–${b.lo + 1} mph`);
      };
      g.addEventListener("pointerenter", show);
      g.addEventListener("focus", show);
      g.addEventListener("pointerleave", () => tip.hide());
      g.addEventListener("blur", () => tip.hide());
    });
    return bins;
  }
}

customElements.define("speed-radar-card", SpeedRadarCard);
window.customCards = window.customCards || [];
window.customCards.push({
  type: "speed-radar-card",
  name: "Speed radar",
  description: "Vehicle speeds, distribution and summary from the Speed Radar.",
});
