// Session detail: the whole session with a brush that measures net depletion (F15).
// The interval's ends use the median of the five valid readings nearest each edge,
// the same rule the server and the evaluation use. It is always called net depletion:
// only the evaluation, which knows the reference events, may call it consumption.

import { $, el, icon, num, clock, duration } from "./core.js";
import { VolumeChart, toPoints } from "./charts.js";

const P = JSON.parse($("#payload").textContent);
// no-echo samples are skipped silently, as on the dashboard (the CSV keeps them)
const points = toPoints(P.points).filter((p) => p.q !== "sensor_error");

function median(xs) {
  const s = xs.slice().sort((a, b) => a - b);
  const m = s.length >> 1;
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
}

function depletion(t0, t1) {
  const inside = points.filter((p) => p.v !== null && p.v !== undefined && p.t >= t0 && p.t <= t1);
  if (inside.length < 2) return null;
  const k = Math.max(1, Math.min(5, inside.length >> 1));
  const start = median(inside.slice(0, k).map((p) => p.v));
  const end = median(inside.slice(-k).map((p) => p.v));
  const span = inside[inside.length - 1].t - inside[0].t;
  return { start, end, dep: start - end, span, n: inside.length };
}

const readout = $("#readout");
const hint = readout.innerHTML;

const chart = new VolumeChart($("#session-chart"), {
  capacity: P.calibration.capacity_l, gapLimitMs: P.config.gap_limit_ms, height: 320, brush: true,
  onBrush: (sel) => {
    if (!sel) { readout.innerHTML = hint; return; }
    const r = depletion(sel[0], sel[1]);
    if (!r) { readout.replaceChildren(icon("ruler", "icon-sm"), " Not enough valid readings in that interval."); return; }
    readout.replaceChildren(
      el("span", {}, `${clock(sel[0])} to ${clock(sel[1])}`),
      el("span", {}, "Net depletion ", el("b", {}, `${num(r.dep, 2)} L`)),
      el("span", {}, "From ", el("b", {}, `${num(r.start, 2)} L`), " to ", el("b", {}, `${num(r.end, 2)} L`)),
      el("span", {}, "Over ", el("b", {}, duration(r.span))),
      el("span", {}, "Average ", el("b", {}, `${num(r.span > 0 ? (r.dep / r.span) * 60000 : 0, 2)} L/min`)),
      el("span", { class: "subtle" }, `${r.n} valid readings`),
    );
  },
});
chart.setData({ points, alerts: P.alerts, nowMs: P.session.closed_at_ms ?? (points.length ? points[points.length - 1].t : null) });
// the phase lane (draining / steady / rising) and the level rises, from app/insights.py
chart.setPhases(P.segments, P.rises);
