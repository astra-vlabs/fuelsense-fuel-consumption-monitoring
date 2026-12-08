// Charts drawn as plain SVG (no libraries: the dashboard runs offline).
// One axis per chart, 2px lines, hairline grid, method bands as 10% washes plus lanes,
// a crosshair + tooltip on every plot, gaps drawn as breaks, never as zero.

import { el, svg, num, clock, duration, METHOD_NAMES, QUALITY_NAMES } from "./core.js";

const M = { top: 40, right: 16, bottom: 34, left: 40 };
const LANES = [["iforest", "IF", "lane-if", "band-if"], ["threshold", "TH", "lane-th", "band-th"]];
export const PHASE_TEXT = {
  draining: (g) => `Draining${g.rate_lpm !== null && g.rate_lpm !== undefined ? ` · ${num(g.rate_lpm, 2)} L/min` : ""}`,
  steady: () => "Steady",
  rising: () => "Rising",
};
const TIME_STEPS = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800].map((s) => s * 1000);

export function toPoints(cols) {
  const out = new Array(cols.id.length);
  for (let i = 0; i < out.length; i++) {
    out[i] = {
      id: cols.id[i], sample: cols.sample_id[i], t: cols.acquired_at_ms[i], d: cols.distance_cm[i],
      v: cols.volume_l[i], q: cols.quality[i], ifs: cols.if_score[i], rate: cols.rate[i],
      iff: cols.if_flag[i], thf: cols.th_flag[i],
      water: cols.water_raw?.[i] ?? null, temp: cols.temperature_c?.[i] ?? null, rh: cols.humidity_pct?.[i] ?? null,
    };
  }
  return out;
}

function niceStep(span, target) {
  const raw = span / target;
  const mag = Math.pow(10, Math.floor(Math.log10(raw)));
  const n = raw / mag;
  return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 2.5 ? 2.5 : n <= 5 ? 5 : 10) * mag;
}

// decimals that show a tick step exactly: 5 -> 0, 0.5 -> 1, 0.25 -> 2
function stepDigits(step) {
  if (step >= 1) return 0;
  return Math.abs(step * 10 - Math.round(step * 10)) < 1e-9 ? 1 : 2;
}

function lowerBound(points, t) {
  let lo = 0, hi = points.length;
  while (lo < hi) { const mid = (lo + hi) >> 1; if (points[mid].t < t) lo = mid + 1; else hi = mid; }
  return lo;
}

class Base {
  constructor(container, height) {
    this.container = container;
    this.container.classList.add("chart");
    this.height = height;
    this.svg = svg("svg", { height, role: "img" });
    this.tip = el("div", { class: "tooltip", role: "presentation" });
    this.container.replaceChildren(this.svg, this.tip);
    this.width = container.clientWidth || 600;
    this.ro = new ResizeObserver(() => {
      const w = this.container.clientWidth;
      if (w && Math.abs(w - this.width) > 1) { this.width = w; this.draw(); }
    });
    this.ro.observe(container);
  }
  showTip(x, y, rows, title) {
    this.tip.replaceChildren(
      el("div", { class: "t-time" }, title),
      ...rows.map(([label, value, color]) => el("div", { class: "t-row" },
        el("span", {}, color ? el("i", { style: `background:${color}` }) : null, label), el("b", {}, value))),
    );
    const tw = this.tip.offsetWidth || 180;
    const left = x + 16 + tw > this.width ? x - tw - 16 : x + 16;
    this.tip.style.left = `${Math.max(0, left)}px`;
    this.tip.style.top = `${Math.max(0, y)}px`;
    this.tip.classList.add("is-on");
  }
  hideTip() { this.tip.classList.remove("is-on"); }
}

// ---------------------------------------------------------------- volume over time
export class VolumeChart extends Base {
  constructor(container, opts) {
    super(container, opts.height ?? 300);
    this.opts = { capacity: 20, gapLimitMs: 3000, brush: false, onBrush: null, onset: null, focus: null, future: 0.2, ...opts };
    this.points = [];
    this.alerts = [];
    this.forecast = null; // projection from /api/insights, drawn past "now"
    this.phases = null; // draining / steady / rising segments, drawn as a lane
    this.rises = [];
    this.range = null; // {start, end} or null = everything
    this.nowMs = null;
    this.hoverIdx = null;
    this.hoverT = null; // a hovered moment in the projection, kept across live redraws
    this.container.tabIndex = 0;
    this.container.setAttribute("aria-label", "Volume over time. Use the left and right arrow keys to step through readings.");
    this.bindPointer();
  }

  setData({ points, alerts, nowMs }) {
    if (points) this.points = points;
    if (alerts) this.alerts = alerts;
    if (nowMs !== undefined) this.nowMs = nowMs;
    this.draw();
  }
  appendPoint(p) { this.points.push(p); }
  upsertAlert(a) {
    const i = this.alerts.findIndex((x) => x.id === a.id);
    if (i >= 0) this.alerts[i] = a; else this.alerts.push(a);
  }
  setRange(range) { this.range = range; this.draw(); }
  setForecast(f) {
    this.forecast = f && f.anchor_ms ? f : null;
    this.draw();
  }
  setPhases(segments, rises = []) { this.phases = segments; this.rises = rises; this.draw(); }

  domain() {
    const pts = this.points;
    this.nowT = null;
    if (!pts.length) return null;
    const last = Math.max(pts[pts.length - 1].t, this.nowMs ?? 0);
    if (this.range?.start !== undefined) return [this.range.start, this.range.end];
    // a young session fills the plot instead of hugging the right edge of the range
    const d = this.range?.span
      ? [Math.max(last - this.range.span, Math.min(pts[0].t, last - 60_000)), last]
      : [pts[0].t, Math.max(last, pts[0].t + 60_000)];
    if (this.forecast) {  // leave room on the right for the projection
      this.nowT = last;
      d[1] = last + (d[1] - d[0]) * this.opts.future;
    }
    return d;
  }

  draw() {
    const W = this.width, H = this.height;
    const s = this.svg;
    s.setAttribute("viewBox", `0 0 ${W} ${H}`);
    s.setAttribute("width", W);
    s.replaceChildren();
    const x0 = M.left, x1 = W - M.right, y0 = M.top + (this.phases?.length ? 12 : 0), y1 = H - M.bottom;
    const dom = this.domain();
    if (!dom) {
      s.append(svg("line", { class: "baseline", x1: x0, x2: x1, y1, y2: y1 }));
      s.append(svg("text", { class: "empty", x: (x0 + x1) / 2, y: (y0 + y1) / 2, "text-anchor": "middle" }, "No readings yet"));
      this.scale = null;
      return;
    }
    const [t0, t1] = dom;
    const cap = this.opts.capacity;
    const sx = (t) => x0 + ((t - t0) / (t1 - t0)) * (x1 - x0);
    const sy = (v) => y1 - (v / cap) * (y1 - y0);
    this.scale = { sx, sy, t0, t1, x0, x1, y0, y1 };

    // grid + y axis
    const gy = svg("g", { class: "grid" });
    const ay = svg("g", { class: "axis" });
    const ystep = niceStep(cap, 4);
    for (let v = 0; v <= cap + 1e-9; v += ystep) {
      const yy = Math.round(sy(v)) + 0.5;
      if (v > 0) gy.append(svg("line", { x1: x0, x2: x1, y1: yy, y2: yy }));
      ay.append(svg("text", { x: x0 - 8, y: yy + 4, "text-anchor": "end" }, num(v, stepDigits(ystep))));
    }
    s.append(gy, ay);

    // alert bands + lanes
    const end = this.nowMs ?? t1;
    LANES.forEach(([method, label, laneCls, bandCls], li) => {
      const ly = 4 + li * 12;
      s.append(svg("text", { class: "lane-label", x: x0 - 8, y: ly + 6, "text-anchor": "end" }, label));
      s.append(svg("rect", { x: x0, y: ly + 2, width: x1 - x0, height: 2, fill: "#eef1f3", rx: 1 }));
      for (const a of this.alerts.filter((a) => a.method === method)) {
        const a0 = Math.max(a.onset_at_ms, t0), a1 = Math.min(a.closed_at_ms ?? end, t1);
        if (a1 < t0 || a0 > t1 || a1 < a0) continue;
        const bx = sx(a0), bw = Math.max(2, sx(a1) - bx);
        s.append(svg("rect", { class: bandCls, x: bx, y: y0, width: bw, height: y1 - y0 }));
        s.append(svg("rect", { class: laneCls, x: bx, y: ly, width: bw, height: 6, rx: 3 }));
      }
    });

    if (this.phases?.length) this.drawPhases(sx, x0, x1, t0, t1);

    // brush selection
    if (this.selection) {
      const [b0, b1] = this.selection;
      s.append(svg("rect", { class: "brush", x: sx(b0), y: y0, width: Math.max(1, sx(b1) - sx(b0)), height: y1 - y0 }));
    }

    // the series: break on missing values and on gaps longer than the gap limit
    const i0 = Math.max(0, lowerBound(this.points, t0) - 1);
    const i1 = Math.min(this.points.length, lowerBound(this.points, t1) + 1);
    const vis = this.points.slice(i0, i1);
    this.visible = vis;
    let d = "", prev = null;
    const stride = Math.max(1, Math.floor(vis.length / ((x1 - x0) * 1.5)));
    for (let i = 0; i < vis.length; i += 1) {
      const p = vis[i];
      if (p.v === null || p.v === undefined) { prev = null; continue; }
      if (stride > 1 && i % stride !== 0 && prev && i !== vis.length - 1) continue;
      const brk = !prev || p.t - prev.t > this.opts.gapLimitMs * Math.max(1, stride);
      d += `${brk ? "M" : "L"}${sx(p.t).toFixed(1)},${sy(p.v).toFixed(1)}`;
      prev = p;
    }
    s.append(svg("path", { class: "series", d }));

    // rug of readings that did not count (sensor error, spike, out of range)
    const rug = svg("g", {});
    for (const p of vis) {
      if (p.q === "valid" || p.t < t0 || p.t > t1) continue;
      const rx = Math.round(sx(p.t)) + 0.5;
      rug.append(svg("line", { class: `rug-${p.q}`, x1: rx, x2: rx, y1: y1 + 3, y2: y1 + 9 }));
    }
    s.append(svg("line", { class: "baseline", x1: x0, x2: x1, y1: Math.round(y1) + 0.5, y2: Math.round(y1) + 0.5 }), rug);

    if (this.nowT !== null) this.drawForecast(sx, sy, x1, y0, y1, t1);
    for (const r of this.rises) {
      if (r.t0 < t0 || r.t0 > t1) continue;
      const rx = Math.round(sx(r.t0)) + 0.5;
      s.append(svg("line", { class: "rise-mark", x1: rx, x2: rx, y1: y0 + 16, y2: y1 }),
        svg("text", { class: "rise-label", x: rx + 5, y: y0 + 26 }, `Rise +${num(r.gain_l, cap <= 5 ? 2 : 1)} L`));
    }

    // x axis
    const ax = svg("g", { class: "axis" });
    const span = t1 - t0;
    const step = TIME_STEPS.find((st) => span / st <= 7) ?? TIME_STEPS[TIME_STEPS.length - 1];
    const tz = new Date(t0).getTimezoneOffset() * 60000;
    for (let t = Math.ceil((t0 - tz) / step) * step + tz; t <= t1; t += step) {
      ax.append(svg("text", { x: sx(t), y: H - 8, "text-anchor": "middle" }, clock(t, step < 60000)));
    }
    s.append(ax);

    // onset marker (evidence view)
    if (this.opts.onset !== null && this.opts.onset >= t0 && this.opts.onset <= t1) {
      const ox = Math.round(sx(this.opts.onset)) + 0.5;
      s.append(svg("line", { class: "onset", x1: ox, x2: ox, y1: y0 - 2, y2: y1 }));
      s.append(svg("text", { class: "onset-label", x: ox + 6, y: y0 + 10 }, "Onset"));
    }
    if (this.opts.focus !== null && this.opts.focus !== undefined) this.drawCursor(this.opts.focus, false);

    // crosshair layer
    this.cross = svg("line", { class: "crosshair", y1: y0, y2: y1, opacity: 0 });
    this.marker = svg("circle", { class: "marker", r: 4.5, opacity: 0 });
    s.append(this.cross, this.marker);
    if (this.hoverT !== null && this.nowT !== null && this.hoverT > this.nowT) this.showProjection(this.hoverT);
    else if (this.hoverIdx !== null) this.showIndex(this.hoverIdx);
  }

  bindPointer() {
    const pos = (e) => {
      const r = this.svg.getBoundingClientRect();
      return { x: e.clientX - r.left, y: e.clientY - r.top };
    };
    const timeAt = (x) => {
      const sc = this.scale;
      return sc.t0 + ((Math.min(Math.max(x, sc.x0), sc.x1) - sc.x0) / (sc.x1 - sc.x0)) * (sc.t1 - sc.t0);
    };
    this.svg.addEventListener("pointermove", (e) => {
      if (!this.scale) return;
      const { x } = pos(e);
      if (this.dragging) {
        const t = timeAt(x);
        this.selection = [Math.min(this.dragStart, t), Math.max(this.dragStart, t)];
        this.draw();
        return;
      }
      const t = timeAt(x);
      if (this.nowT !== null && t > this.nowT) this.showProjection(t);
      else this.hoverAt(t);
    });
    this.svg.addEventListener("pointerleave", () => { if (!this.dragging) this.clearHover(); });
    if (this.opts.brush) {
      this.svg.style.cursor = "crosshair";
      this.svg.addEventListener("pointerdown", (e) => {
        if (!this.scale) return;
        this.svg.setPointerCapture(e.pointerId);
        this.dragging = true;
        this.dragStart = timeAt(pos(e).x);
        this.selection = null;
      });
      this.svg.addEventListener("pointerup", (e) => {
        if (!this.dragging) return;
        this.dragging = false;
        const t = timeAt(pos(e).x);
        if (Math.abs(t - this.dragStart) < (this.scale.t1 - this.scale.t0) / 200) this.selection = null;
        this.draw();
        this.opts.onBrush?.(this.selection);
      });
    }
    this.container.addEventListener("keydown", (e) => {
      if (!this.visible?.length || !["ArrowLeft", "ArrowRight", "Escape"].includes(e.key)) return;
      e.preventDefault();
      if (e.key === "Escape") return this.clearHover();
      const n = this.visible.length;
      const cur = this.hoverIdx ?? n - 1;
      this.showIndex(Math.min(n - 1, Math.max(0, cur + (e.key === "ArrowRight" ? 1 : -1))));
    });
    this.container.addEventListener("blur", () => this.clearHover());
  }

  hoverAt(t) {
    const vis = this.visible;
    if (!vis?.length) return;
    let i = lowerBound(vis, t);
    if (i >= vis.length) i = vis.length - 1;
    if (i > 0 && Math.abs(vis[i - 1].t - t) < Math.abs(vis[i].t - t)) i -= 1;
    this.showIndex(i);
  }

  showIndex(i) {
    const p = this.visible[i];
    if (!p || !this.scale) return;
    this.hoverIdx = i;
    this.hoverT = null;
    const { sx, sy, y0 } = this.scale;
    const x = Math.round(sx(p.t)) + 0.5;
    this.cross.setAttribute("x1", x); this.cross.setAttribute("x2", x); this.cross.setAttribute("opacity", 1);
    if (p.v !== null && p.v !== undefined) {
      this.marker.setAttribute("cx", x); this.marker.setAttribute("cy", sy(p.v)); this.marker.setAttribute("opacity", 1);
    } else this.marker.setAttribute("opacity", 0);
    const rows = [];
    if (p.v !== null && p.v !== undefined) rows.push(["Volume", `${num(p.v, 2)} L`, "#15191d"]);
    else rows.push([QUALITY_NAMES[p.q] ?? p.q, "No volume"]);
    rows.push(["Distance", p.d === null || p.d === undefined ? "—" : `${num(p.d, 1)} cm`]);
    if (p.ifs !== null && p.ifs !== undefined) rows.push([METHOD_NAMES.iforest, num(p.ifs, 3), "#00939c"]);
    if (p.rate !== null && p.rate !== undefined) rows.push(["Trailing rate", `${num(p.rate, 2)} L/min`, "#6250d6"]);
    const seg = this.phases?.find((g) => g.t0 <= p.t && p.t <= g.t1 && g.kind);
    if (seg) rows.push(["Trend", PHASE_TEXT[seg.kind](seg)]);
    this.showTip(x, y0, rows, `${clock(p.t)} · sample ${p.sample}`);
    this.opts.onHover?.(p);
  }

  clearHover() {
    this.hoverIdx = null;
    this.hoverT = null;
    this.cross?.setAttribute("opacity", 0);
    this.marker?.setAttribute("opacity", 0);
    this.hideTip();
    this.opts.onHover?.(null);
  }

  // the projection: a dashed line at the fitted rate and a wash between the 90 % rates
  projectAt(t, rate) {
    const f = this.forecast;
    const v = f.volume_now_l - (rate * (t - f.anchor_ms)) / 60_000;
    return Math.min(f.max_volume_l, Math.max(f.min_volume_l, v));
  }

  drawForecast(sx, sy, x1, y0, y1, t1) {
    const f = this.forecast, s = this.svg, nx = Math.round(sx(this.nowT)) + 0.5;
    s.append(svg("rect", { class: "future", x: nx, y: y0, width: Math.max(0, x1 - nx), height: y1 - y0 }));
    s.append(svg("line", { class: "now-line", x1: nx, x2: nx, y1: y0, y2: y1 }),
      svg("text", { class: "now-label", x: nx - 6, y: y0 + 12, "text-anchor": "end" }, "Now"));
    const steps = 32;
    const ts = Array.from({ length: steps + 1 }, (_, i) => f.anchor_ms + ((t1 - f.anchor_ms) * i) / steps);
    const at = (t, rate) => `${sx(t).toFixed(1)},${sy(this.projectAt(t, rate)).toFixed(1)}`;
    const upper = ts.map((t) => at(t, f.rate_low_lpm));
    const lower = ts.map((t) => at(t, f.rate_high_lpm)).reverse();
    s.append(svg("polygon", { class: "cone", points: [...upper, ...lower].join(" ") }));
    s.append(svg("path", { class: "projection", d: ts.map((t, i) => `${i ? "L" : "M"}${at(t, f.rate_lpm)}`).join("") }));
    if (!f.eta_ms) return;
    const label = `${f.target === "empty" ? "Empty" : "Full"} ~${clock(f.eta_ms, false)}`;
    if (f.eta_ms <= t1) {
      const ex = sx(f.eta_ms), ey = sy(f.target === "empty" ? f.min_volume_l : f.max_volume_l);
      const left = ex > x1 - 90;
      s.append(svg("circle", { class: "eta-dot", cx: ex, cy: ey, r: 4.5 }),
        svg("text", { class: "eta-label", x: left ? ex - 8 : ex + 8, y: f.target === "empty" ? ey - 10 : ey + 18,
          "text-anchor": left ? "end" : "start" }, label));
    } else {
      const ey = sy(this.projectAt(t1, f.rate_lpm));
      s.append(svg("text", { class: "eta-label", x: x1 - 2, y: f.target === "empty" ? ey + 18 : ey - 10, "text-anchor": "end" },
        `${label} \u2192`));
    }
  }

  showProjection(t) {
    const f = this.forecast, sc = this.scale;
    if (!sc) return;
    this.hoverIdx = null;
    this.hoverT = t;
    const x = Math.round(sc.sx(t)) + 0.5;
    const v = this.projectAt(t, f.rate_lpm);
    const a = this.projectAt(t, f.rate_high_lpm), b = this.projectAt(t, f.rate_low_lpm);
    this.cross.setAttribute("x1", x); this.cross.setAttribute("x2", x); this.cross.setAttribute("opacity", 1);
    this.marker.setAttribute("cx", x); this.marker.setAttribute("cy", sc.sy(v)); this.marker.setAttribute("opacity", 1);
    const d = this.opts.capacity <= 5 ? 2 : 1;
    this.showTip(x, sc.y0, [["Projected", `${num(v, d)} L`, "#15191d"],
      ["90 % range", `${num(Math.min(a, b), d)}\u2013${num(Math.max(a, b), d)} L`]],
    `${clock(t, false)} · in ${duration(t - this.nowT)}`);
    this.opts.onHover?.({ t, v, projected: true });
  }

  // draining = filled bar, rising = outlined bar, steady = hairline: shape, not colour,
  // so the lane never competes with the method colours above it
  drawPhases(sx, x0, x1, t0, t1) {
    const s = this.svg, ly = 28;
    s.append(svg("text", { class: "lane-label", x: x0 - 8, y: ly + 6, "text-anchor": "end" }, "Trend"));
    s.append(svg("rect", { x: x0, y: ly + 2, width: x1 - x0, height: 2, fill: "#eef1f3", rx: 1 }));
    for (const g of this.phases) {
      if (!g.kind || g.t1 < t0 || g.t0 > t1) continue;
      const a = sx(Math.max(g.t0, t0)), w = Math.max(2, sx(Math.min(g.t1, t1)) - a - 2);
      if (g.kind === "steady") s.append(svg("rect", { class: "ph-steady", x: a + 1, y: ly + 2, width: w, height: 2, rx: 1 }));
      else if (g.kind === "rising") s.append(svg("rect", { class: "ph-rising", x: a + 1.75, y: ly + 0.75, width: Math.max(1, w - 1.5), height: 4.5, rx: 2.25 }));
      else s.append(svg("rect", { class: "ph-draining", x: a + 1, y: ly, width: w, height: 6, rx: 3 }));
    }
  }

  drawCursor(t, withTip = true) {
    if (!this.scale) return;
    const x = Math.round(this.scale.sx(t)) + 0.5;
    this.svg.append(svg("line", { x1: x, x2: x, y1: this.scale.y0, y2: this.scale.y1, stroke: "#016a71", "stroke-width": 1.5 }));
    if (withTip) this.hoverAt(t);
  }
  setFocus(t) { this.opts.focus = t; this.draw(); }
}

// ---------------------------------------------------------------- detector sparkline
export class Sparkline extends Base {
  constructor(container, opts) {
    super(container, opts.height ?? 56);
    this.opts = { color: "#00939c", threshold: null, max: null, ...opts };
    this.values = [];
  }
  setData(values, threshold) {
    this.values = values;
    if (threshold !== undefined) this.opts.threshold = threshold;
    this.draw();
  }
  draw() {
    const W = this.width, H = this.height, s = this.svg;
    s.setAttribute("viewBox", `0 0 ${W} ${H}`);
    s.setAttribute("width", W);
    s.replaceChildren();
    const vals = this.values.filter((v) => v.y !== null && v.y !== undefined);
    const thr = this.opts.threshold;
    if (!vals.length) {
      s.append(svg("line", { class: "baseline", x1: 0, x2: W, y1: H - 1, y2: H - 1 }));
      return;
    }
    const t0 = this.values[0].t, t1 = Math.max(this.values[this.values.length - 1].t, t0 + 1);
    let lo = Math.min(0, ...vals.map((v) => v.y)), hi = Math.max(...vals.map((v) => v.y), thr ?? -Infinity);
    hi = hi + (hi - lo) * 0.12 || 1;
    const sx = (t) => 2 + ((t - t0) / (t1 - t0)) * (W - 10);
    const sy = (y) => H - 4 - ((y - lo) / (hi - lo)) * (H - 10);
    if (thr !== null && thr !== undefined) {
      const ty = Math.round(sy(thr)) + 0.5;
      s.append(svg("line", { class: "threshold-line", x1: 0, x2: W, y1: ty, y2: ty }));
    }
    let d = "", prev = null;
    for (const v of this.values) {
      if (v.y === null || v.y === undefined) { prev = null; continue; }
      d += `${prev ? "L" : "M"}${sx(v.t).toFixed(1)},${sy(v.y).toFixed(1)}`;
      prev = v;
    }
    s.append(svg("path", { class: "spark", d, stroke: this.opts.color }));
    const last = vals[vals.length - 1];
    s.append(svg("circle", { cx: sx(last.t), cy: sy(last.y), r: 4, fill: this.opts.color, stroke: "#fff", "stroke-width": 2 }));
  }
}

// ---------------------------------------------------------------- calibration curve
export class CalibrationChart extends Base {
  constructor(container, calibration, opts = {}) {
    super(container, opts.height ?? 340);
    this.cal = calibration;
    this.opts = opts;
    this.svg.addEventListener("pointermove", (e) => {
      if (!this.scale) return;
      const r = this.svg.getBoundingClientRect();
      const x = e.clientX - r.left;
      const { x0, x1, d0, d1 } = this.scale;
      this.show(d0 + ((Math.min(Math.max(x, x0), x1) - x0) / (x1 - x0)) * (d1 - d0));
    });
    this.svg.addEventListener("pointerleave", () => this.clear());
    this.draw();
  }
  volumeAt(d) {
    const f = this.cal.fitted;
    if (d < f[0].distance_cm || d > f[f.length - 1].distance_cm) return null;
    for (let i = 1; i < f.length; i++) {
      if (d <= f[i].distance_cm) {
        const a = f[i - 1], b = f[i];
        return a.volume_l + (b.volume_l - a.volume_l) * (d - a.distance_cm) / (b.distance_cm - a.distance_cm);
      }
    }
    return null;
  }
  draw() {
    const W = this.width, H = this.height, s = this.svg;
    s.setAttribute("viewBox", `0 0 ${W} ${H}`);
    s.setAttribute("width", W);
    s.replaceChildren();
    const f = this.cal.fitted;
    const d0 = Math.floor(f[0].distance_cm - 2), d1 = Math.ceil(f[f.length - 1].distance_cm + 2);
    const cap = this.cal.capacity_l;
    const x0 = 44, x1 = W - 16, y0 = 30, y1 = H - 40;
    const sx = (d) => x0 + ((d - d0) / (d1 - d0)) * (x1 - x0);
    const sy = (v) => y1 - (v / cap) * (y1 - y0);
    this.scale = { x0, x1, d0, d1, sx, sy, y0, y1 };
    const grid = svg("g", { class: "grid" }), axis = svg("g", { class: "axis" });
    const vstep = niceStep(cap, 4);
    for (let v = 0; v <= cap + 1e-9; v += vstep) {
      const yy = Math.round(sy(v)) + 0.5;
      if (v > 0) grid.append(svg("line", { x1: x0, x2: x1, y1: yy, y2: yy }));
      axis.append(svg("text", { x: x0 - 8, y: yy + 4, "text-anchor": "end" }, num(v, stepDigits(vstep))));
    }
    const dstep = niceStep(d1 - d0, 6);
    for (let d = Math.ceil(d0 / dstep) * dstep; d <= d1; d += dstep) {
      axis.append(svg("text", { x: sx(d), y: y1 + 18, "text-anchor": "middle" }, num(d, 0)));
    }
    axis.append(svg("text", { x: x1, y: H - 4, "text-anchor": "end" }, "Distance from sensor (cm)"));
    axis.append(svg("text", { x: x0 - 8, y: 10, "text-anchor": "start" }, "Volume (L)"));
    s.append(grid, axis, svg("line", { class: "baseline", x1: x0, x2: x1, y1: Math.round(y1) + 0.5, y2: Math.round(y1) + 0.5 }));
    // raw reference readings (three per poured volume)
    for (const p of this.cal.reference) {
      for (const r of p.readings_cm) s.append(svg("circle", { cx: sx(r), cy: sy(p.volume_l), r: 2.5, fill: "#6b737b", "fill-opacity": 0.55 }));
    }
    s.append(svg("path", { class: "series series-cal", d: f.map((p, i) => `${i ? "L" : "M"}${sx(p.distance_cm)},${sy(p.volume_l)}`).join("") }));
    for (const p of f) s.append(svg("circle", { cx: sx(p.distance_cm), cy: sy(p.volume_l), r: 4.5, fill: "#016a71", stroke: "#fff", "stroke-width": 2 }));
    this.cross = svg("line", { class: "crosshair", y1: y0, y2: y1, opacity: 0 });
    this.marker = svg("circle", { class: "marker", r: 4.5, opacity: 0 });
    s.append(this.cross, this.marker);
  }
  show(d) {
    const { sx, sy, y0 } = this.scale;
    const v = this.volumeAt(d);
    const x = sx(d);
    this.cross.setAttribute("x1", x); this.cross.setAttribute("x2", x); this.cross.setAttribute("opacity", 1);
    if (v !== null) { this.marker.setAttribute("cx", x); this.marker.setAttribute("cy", sy(v)); this.marker.setAttribute("opacity", 1); }
    else this.marker.setAttribute("opacity", 0);
    this.showTip(x, y0, [["Volume", v === null ? "Out of range" : `${num(v, 2)} L`, "#016a71"]], `Distance ${num(d, 1)} cm`);
    this.opts.onHover?.(d);
  }
  clear() {
    this.cross?.setAttribute("opacity", 0);
    this.marker?.setAttribute("opacity", 0);
    this.hideTip();
    this.opts.onHover?.(null);
  }
}

// ---------------------------------------------------------------- session small multiple (Insights)
// One session's volume as binned medians (empty bins break the line), with the alert
// periods washed in each method's colour and a lane tick on top. Same y scale for every
// session of a tank, so the cards compare at a glance.
export class MiniVolume extends Base {
  constructor(container, opts) {
    super(container, opts.height ?? 88);
    this.opts = { capacity: 1, ...opts };
    this.data = null;
    this.svg.addEventListener("pointermove", (e) => this.hover(e));
    this.svg.addEventListener("pointerleave", () => {
      this.hideTip();
      this.cross?.setAttribute("opacity", 0);
      this.dot?.setAttribute("opacity", 0);
    });
  }
  setData(d) { this.data = d; this.draw(); }
  draw() {
    const W = this.width, H = this.height, s = this.svg;
    s.setAttribute("viewBox", `0 0 ${W} ${H}`);
    s.setAttribute("width", W);
    s.replaceChildren();
    const x0 = 2, x1 = W - 6, y0 = 12, y1 = H - 3;
    s.append(svg("line", { class: "baseline", x1: x0, x2: x1, y1: y1 + 0.5, y2: y1 + 0.5 }));
    this.scale = null;
    const d = this.data;
    if (!d || d.series.t0 === null || !d.series.v.some((v) => v !== null)) {
      s.append(svg("text", { class: "empty", x: W / 2, y: (y0 + y1) / 2 + 4, "text-anchor": "middle" }, "No valid level"));
      return;
    }
    const { t0, t1, v } = d.series;
    const span = Math.max(1, t1 - t0), n = v.length;
    const sx = (t) => x0 + ((t - t0) / span) * (x1 - x0);
    const bx = (i) => x0 + ((i + 0.5) / n) * (x1 - x0);
    const sy = (val) => y1 - (val / this.opts.capacity) * (y1 - y0);
    for (const a of d.alerts) {
      const cls = a.method === "iforest" ? "if" : "th";
      const a0 = sx(a.onset_at_ms), w = Math.max(3, sx(a.closed_at_ms ?? t1) - a0);
      s.append(svg("rect", { class: `band-${cls}`, x: a0, y: y0, width: w, height: y1 - y0 }),
        svg("rect", { class: `lane-${cls}`, x: a0, y: a.method === "iforest" ? 1 : 6, width: w, height: 3, rx: 1.5 }));
    }
    let path = "", pen = false, last = null;
    v.forEach((val, i) => {
      if (val === null) { pen = false; return; }
      path += `${pen ? "L" : "M"}${bx(i).toFixed(1)},${sy(val).toFixed(1)}`;
      pen = true;
      last = i;
    });
    s.append(svg("path", { class: "series series-mini", d: path }));
    s.append(svg("circle", { cx: bx(last), cy: sy(v[last]), r: 3.5, fill: "#15191d", stroke: "#fff", "stroke-width": 2 }));
    this.cross = svg("line", { class: "crosshair", y1: y0, y2: y1, opacity: 0 });
    this.dot = svg("circle", { class: "marker", r: 3.5, opacity: 0 });
    s.append(this.cross, this.dot);
    this.scale = { x0, x1, n, bx, sy, t0, span, v };
  }
  hover(e) {
    const sc = this.scale;
    if (!sc) return;
    const x = e.clientX - this.svg.getBoundingClientRect().left;
    const i = Math.min(sc.n - 1, Math.max(0, Math.floor(((x - sc.x0) / (sc.x1 - sc.x0)) * sc.n)));
    const val = sc.v[i], cx = sc.bx(i);
    this.cross.setAttribute("x1", cx); this.cross.setAttribute("x2", cx); this.cross.setAttribute("opacity", 1);
    if (val !== null) { this.dot.setAttribute("cx", cx); this.dot.setAttribute("cy", sc.sy(val)); this.dot.setAttribute("opacity", 1); }
    else this.dot.setAttribute("opacity", 0);
    const digits = this.opts.capacity <= 5 ? 2 : 1;
    this.showTip(cx, 0, [["Volume", val === null ? "No valid reading" : `${num(val, digits)} L`, "#15191d"]],
      clock(sc.t0 + ((i + 0.5) / sc.n) * sc.span));
  }
}

// ---------------------------------------------------------------- alert latency strip (Insights)
// Onset-to-display time of every alert that reached a screen, one row per method, against
// the 30 s target (§2.2). Each dot is its own hover target (24px).
export class LatencyStrip extends Base {
  constructor(container, opts = {}) {
    super(container, opts.height ?? 136);
    this.opts = { targetMs: 30_000, ...opts };
    this.points = [];
    this.stats = null;
    this.svg.addEventListener("pointermove", (e) => this.hover(e));
    this.svg.addEventListener("pointerleave", () => { this.hideTip(); this.ring?.setAttribute("opacity", 0); });
  }
  setData(points, stats) { this.points = points; this.stats = stats; this.draw(); }
  draw() {
    const W = this.width, H = this.height, s = this.svg;
    s.setAttribute("viewBox", `0 0 ${W} ${H}`);
    s.setAttribute("width", W);
    s.replaceChildren();
    const x0 = 136, x1 = W - 20, axisY = H - 26;
    const rows = { iforest: 40, threshold: 78 };
    const max = Math.max(this.opts.targetMs * 1.3, ...this.points.map((p) => p.latency_ms * 1.08));
    const sx = (ms) => x0 + (ms / max) * (x1 - x0);
    const step = niceStep(max / 1000, 5) * 1000;
    const grid = svg("g", { class: "grid" }), axis = svg("g", { class: "axis" });
    for (let ms = 0; ms <= max; ms += step) {
      const x = Math.round(sx(ms)) + 0.5;
      if (ms > 0) grid.append(svg("line", { x1: x, x2: x, y1: 22, y2: axisY }));
      axis.append(svg("text", { x, y: H - 8, "text-anchor": "middle" }, `${num(ms / 1000, step < 1000 ? 1 : 0)} s`));
    }
    s.append(grid, axis, svg("line", { class: "baseline", x1: x0, x2: x1, y1: axisY + 0.5, y2: axisY + 0.5 }));
    for (const [m, y] of Object.entries(rows)) {
      s.append(svg("text", { class: "row-label", x: x0 - 14, y: y + 4, "text-anchor": "end" }, METHOD_NAMES[m]));
      s.append(svg("line", { x1: x0, x2: x1, y1: y + 0.5, y2: y + 0.5, stroke: "#eef1f3" }));
    }
    const tx = Math.round(sx(this.opts.targetMs)) + 0.5;
    s.append(svg("line", { class: "threshold-line", x1: tx, x2: tx, y1: 18, y2: axisY }),
      svg("text", { class: "target-label", x: tx, y: 12, "text-anchor": "middle" }, `Target ${this.opts.targetMs / 1000} s`));
    if (this.stats?.p95_ms !== null && this.stats?.p95_ms !== undefined) {
      const px = Math.round(sx(this.stats.p95_ms)) + 0.5;
      const before = px < tx && tx - px < 36;
      s.append(svg("line", { class: "p95-line", x1: px, x2: px, y1: 26, y2: axisY }),
        svg("text", { class: "p95-label", x: before ? px - 5 : px + 5, y: 30, "text-anchor": before ? "end" : "start" }, "p95"));
    }
    if (!this.points.length) {
      s.append(svg("text", { class: "empty", x: (x0 + x1) / 2, y: 62, "text-anchor": "middle" }, "No alert has been on screen yet"));
    }
    // overlapping dots fan out vertically so each stays visible and hoverable
    const seen = new Map();
    this.marks = this.points.map((p) => {
      const x = sx(p.latency_ms), key = `${p.method}:${Math.round(x / 8)}`;
      const k = seen.get(key) ?? 0;
      seen.set(key, k + 1);
      const y = rows[p.method] + (k ? (k % 2 ? -1 : 1) * Math.ceil(k / 2) * 7 : 0);
      s.append(svg("circle", { cx: x, cy: y, r: 5, fill: p.method === "iforest" ? "#00939c" : "#6250d6", stroke: "#fff", "stroke-width": 2 }));
      return { x, y, p };
    });
    this.ring = svg("circle", { r: 8.5, fill: "none", stroke: "#15191d", "stroke-width": 1.5, opacity: 0 });
    s.append(this.ring);
  }
  hover(e) {
    if (!this.marks?.length) return;
    const r = this.svg.getBoundingClientRect();
    const x = e.clientX - r.left, y = e.clientY - r.top;
    let best = null, bd = 24 * 24;
    for (const m of this.marks) {
      const d = (m.x - x) ** 2 + (m.y - y) ** 2;
      if (d < bd) { bd = d; best = m; }
    }
    if (!best) { this.hideTip(); this.ring.setAttribute("opacity", 0); return; }
    this.ring.setAttribute("cx", best.x); this.ring.setAttribute("cy", best.y); this.ring.setAttribute("opacity", 1);
    this.showTip(best.x, best.y + 12, [
      ["Onset to screen", `${num(best.p.latency_ms / 1000, 1)} s`, best.p.method === "iforest" ? "#00939c" : "#6250d6"],
      ["Method", METHOD_NAMES[best.p.method]],
    ], best.p.session_id);
  }
}
