// Alert evidence (F26): the minute either side, with a replay scrubber that moves a
// to-scale tank through the stored readings.

import { $, num, clock, QUALITY_NAMES } from "./core.js";
import { Tank } from "./tank.js";
import { VolumeChart, toPoints } from "./charts.js";

const P = JSON.parse($("#payload").textContent);
const a = P.alert;
// No-echo samples are skipped silently on charts (task brief); the raw table below
// and the CSV export still list them with their quality.
const points = toPoints(P.points).filter((p) => p.q !== "sensor_error");
const end = P.end_ms;

const tank = new Tank($("#ev-tank"), P.calibration, { compact: true, interactive: true });
const slider = $("#scrub");
let syncing = false;

const chart = new VolumeChart($("#ev-chart"), {
  capacity: P.calibration.capacity_l, gapLimitMs: P.config.gap_limit_ms, height: 280, onset: a.onset_at_ms,
  onHover: (p) => {
    if (!p || syncing) return;
    const i = points.findIndex((x) => x.sample === p.sample);
    if (i >= 0) { slider.value = String(i); show(i, false); }
  },
});
chart.setData({ points, alerts: [a], nowMs: end });
chart.setRange({ start: a.onset_at_ms - 60_000, end: end + 60_000 });

function lastValid(i) {
  for (let j = i; j >= 0; j--) if (points[j].v !== null && points[j].v !== undefined) return points[j];
  return null;
}

function show(i, moveChart = true) {
  const p = points[i];
  if (!p) return;
  const lv = lastValid(i);
  const inside = p.t >= a.onset_at_ms && p.t <= end;
  tank.set({ mode: inside ? "alert" : "live", distance: lv?.d ?? null, volume: lv?.v ?? null, quality: p.q, alert: inside });
  const rel = (p.t - a.onset_at_ms) / 1000;
  $("#scrub-title").textContent = `${clock(p.t)} · ${p.v === null || p.v === undefined ? "no volume" : `${num(p.v, 2)} L`}`;
  const parts = [
    QUALITY_NAMES[p.q] ?? p.q,
    p.d === null || p.d === undefined ? "no echo" : `${num(p.d, 1)} cm`,
  ];
  if (p.ifs !== null && p.ifs !== undefined) parts.push(`IF ${num(p.ifs, 3)}`);
  if (p.rate !== null && p.rate !== undefined) parts.push(`${num(p.rate, 2)} L/min`);
  parts.push(inside ? "inside the alert" : rel < 0 ? `${num(-rel, 0)} s before onset` : `${num(rel - (end - a.onset_at_ms) / 1000, 0)} s after the end`);
  $("#scrub-sub").textContent = parts.join(" · ");
  if (moveChart) { syncing = true; chart.hoverAt(p.t); syncing = false; }
}

if (points.length) {
  slider.max = String(points.length - 1);
  const onsetIdx = Math.max(0, points.findIndex((p) => p.sample === a.onset_sample));
  slider.value = String(onsetIdx);
  $("#scrub-start").textContent = clock(points[0].t);
  $("#scrub-end").textContent = clock(points[points.length - 1].t);
  show(onsetIdx, false);
  slider.addEventListener("input", () => show(Number(slider.value)));
}
