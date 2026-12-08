// Live dashboard (F24, F25): hero volume, tank, trend, detectors and the per-reading journey.

import {
  $, $$, el, icon, num, clock, ago, duration, api, liveStream, tween, reducedMotion, setConnectionPill,
  METHOD_NAMES, QUALITY_NAMES, ALERT_TEXT,
} from "./core.js";
import { Tank } from "./tank.js";
import { VolumeChart, Sparkline, toPoints } from "./charts.js";

const initial = JSON.parse($("#initial").textContent);
const pinned = new URLSearchParams(location.search).get("session");
const METHODS = ["iforest", "threshold"];

const S = {
  status: initial,
  offset: initial.server_time_ms - Date.now(),
  sessionId: initial.session?.id ?? null,
  lastReceived: initial.latest?.received_at_ms ?? null,
  lastQuality: initial.latest_valid?.quality ?? null,
  volume: initial.latest_valid?.volume_l ?? null,
  distance: initial.latest_valid?.distance_cm ?? null,
  aux: initial.aux ?? null,
  echo: initial.latest?.quality !== "sensor_error" ? initial.latest : initial.latest_valid ?? null,
  procState: initial.processing_state,
  detectors: initial.detectors,
  features: initial.features,
  openAlerts: new Map((initial.open_alerts || []).map((a) => [a.id, a])),
  acked: new Set(),
  points: [],
  serverMs: null,
  shownVolume: null,
  insights: initial.insights ?? null,
};
const now = () => Date.now() + S.offset;

const tank = new Tank($("#tank"), initial.calibration);
const chart = new VolumeChart($("#chart"), {
  capacity: initial.calibration.capacity_l, gapLimitMs: initial.config.gap_limit_ms, height: 300,
  onHover: replay,
});
chart.range = { span: 900_000 };
const sparks = {
  iforest: new Sparkline($("#det-iforest .spark-wrap"), { color: "#00939c", height: 56 }),
  threshold: new Sparkline($("#det-threshold .spark-wrap"), { color: "#6250d6", height: 56 }),
};
const sensorSparks = {
  ultra: new Sparkline($("#sn-ultra .spark-wrap"), { color: "#016a71", height: 40 }),
  water: new Sparkline($("#sn-water .spark-wrap"), { color: "#016a71", height: 40 }),
  temp: new Sparkline($("#sn-temp .spark-wrap"), { color: "#016a71", height: 40 }),
  rh: new Sparkline($("#sn-rh .spark-wrap"), { color: "#016a71", height: 40 }),
};
// volume decimals: 0.39 L on the 1 L bench tank, 14.2 L on the 20 L demo tank
const volumeDigits = () => (S.status.calibration.capacity_l <= 5 ? 2 : 1);

// ---------------------------------------------------------------- derived state
function connection() {
  if (!S.sessionId || S.lastReceived === null) return "no_data";
  if (S.status.session?.closed_at_ms) return "closed";
  return now() - S.lastReceived > S.status.config.stale_after_ms ? "stale" : "live";
}

function overallState() {
  const c = connection();
  if (c !== "live") return c;
  if (S.openAlerts.size) return "alert_open";
  return S.procState ?? "monitoring";
}

function median(xs) {
  if (!xs.length) return null;
  const s = xs.slice().sort((a, b) => a - b);
  const m = s.length >> 1;
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
}

function netDepletion() {
  const start = S.status.stats?.start_volume_l;
  const recent = [];
  for (let i = S.points.length - 1; i >= 0 && recent.length < 5; i--) {
    if (S.points[i].v !== null && S.points[i].v !== undefined) recent.push(S.points[i].v);
  }
  const end = recent.length ? median(recent) : S.status.stats?.end_volume_l;
  return start === null || start === undefined || end === null || end === undefined ? null : start - end;
}

// ---------------------------------------------------------------- hero + tiles
const STATE_PILL = {
  no_data: ["pill-quiet", "No data yet"],
  warming_up: ["pill-quiet", "Warming up · detection paused"],
  monitoring: ["pill-live", "Monitoring"],
  alert_open: ["pill-alert", "Alert open"],
  stale: ["pill-stale", "Stale · showing the last known volume"],
  closed: ["pill-closed", "Session closed"],
};

function renderHero() {
  const cal = S.status.calibration;
  const v = S.volume;
  const valueEl = $("#vol");
  if (v === null || v === undefined) {
    valueEl.textContent = "—";
    S.shownVolume = null;
  } else {
    tween(S.shownVolume, v, 600, (x) => { valueEl.textContent = num(x, volumeDigits()); });
    S.shownVolume = v;
  }
  const pct = v === null || v === undefined ? null : (100 * v) / cal.capacity_l;
  $("#capbar").style.width = pct === null ? "0" : `${Math.max(0, Math.min(100, pct))}%`;
  const sub = $("#vol-sub");
  sub.replaceChildren();
  if (pct === null) sub.append("Estimated volume will appear with the first valid reading");
  else {
    const floor = cal.tank?.floor_distance_cm;
    const depth = floor !== undefined && S.distance !== null ? floor - S.distance : null;
    // within range_tolerance_cm of a calibrated end the volume is clamped to that end,
    // so the raw depth would not match it (e.g. 2.02 cm, above the 2.25 cm top)
    const fit = cal.fitted || [];
    const edge = !fit.length || S.distance === null ? null
      : S.distance < fit[0].distance_cm ? "top" : S.distance > fit[fit.length - 1].distance_cm ? "bottom" : null;
    sub.append(el("b", {}, `${num(pct, cal.capacity_l <= 5 ? 1 : 0)}%`),
      ` of ${num(cal.capacity_l, cal.capacity_l < 10 ? 1 : 0)} L usable capacity · `,
      edge ? `at the ${edge} of the calibrated range, ` : depth !== null ? `water depth ${num(depth, 2)} cm, ` : "",
      `surface ${num(S.distance, 2)} cm below the sensor`);
  }

  const eb = $("#eyebrow");
  const sess = S.status.session;
  const tankName = (cal.tank?.name || "Tank").split(" (")[0];
  eb.replaceChildren(
    icon("droplet", "icon-sm"), tankName,
    sess ? ` · ${sess.device_id} · session ${sess.id}` : " · no session yet",
  );
  if (pinned) eb.append(" · ", el("a", { href: "/" }, "Return to live view"));
}

function renderState() {
  const state = overallState();
  const conn = connection();
  const [cls, text] = STATE_PILL[state] || STATE_PILL.no_data;
  const pill = $("#state-pill");
  pill.className = `pill ${cls}`;
  pill.querySelector(".txt").textContent = text;
  if (!pinned) setConnectionPill($("#conn-pill"), conn);

  const t = now();
  $("#when").textContent = S.lastReceived === null ? "" : `Last reading ${ago(S.lastReceived, t)}`;
  const connNames = { live: "Live", stale: "Stale", no_data: "No data", closed: "Closed" };
  $("#conn-value").textContent = connNames[conn];
  $("#conn-sub").textContent = conn === "live"
    ? `Every ${num(S.status.config.interval_s, 0)} s${S.serverMs !== null ? ` · ${num(S.serverMs, 1)} ms on the server` : ""}`
    : conn === "stale" ? `Nothing for ${ago(S.lastReceived, t).replace(" ago", "")}; volume is the last known`
    : conn === "closed" ? "This session has ended" : "Waiting for the sensor node";

  tank.set({
    mode: state === "alert_open" ? "alert" : state === "warming_up" || state === "monitoring" ? "live" : state,
    distance: S.distance, volume: S.volume, quality: S.lastQuality,
    rate: S.features?.rate_trailing_lpm ?? 0, alert: S.openAlerts.size > 0, collected: Math.max(0, netDepletion() ?? 0),
    waterRaw: S.aux?.water_raw ?? null, temperature: S.aux?.temperature_c ?? null, humidity: S.aux?.humidity_pct ?? null,
  });
}

function renderDepletion() {
  const dep = netDepletion();
  $("#dep-value").textContent = dep === null ? "—" : num(dep, 2);
  const st = S.status.stats;
  $("#dep-sub").textContent = st?.first_ms ? `Since ${clock(st.first_ms)} · median of first and last 5 valid readings` : "";
}

function renderAlertTile() {
  const n = S.openAlerts.size;
  $("#alerts-value").textContent = String(n);
  $("#tile-alerts").classList.toggle("is-alert", n > 0);
  const methods = [...new Set([...S.openAlerts.values()].map((a) => METHOD_NAMES[a.method]))];
  $("#alerts-sub").textContent = n ? methods.join(" · ") : "Nothing unusual right now";
}

// ---------------------------------------------------------------- alert cards (F22, F25)
function renderAlerts() {
  const stack = $("#alerts");
  const alerts = [...S.openAlerts.values()].sort((a, b) => a.onset_at_ms - b.onset_at_ms);
  stack.replaceChildren(...alerts.map((a) => el("article", { class: "alert-card", "data-id": a.id },
    el("div", { class: "badge" }, icon("alert")),
    el("div", {},
      el("h3", {}, ALERT_TEXT),
      el("div", { class: "facts" },
        el("span", {}, el("b", {}, METHOD_NAMES[a.method])),
        el("span", {}, "Onset ", el("b", {}, clock(a.onset_at_ms))),
        el("span", {}, "Start ", el("b", {}, `${num(a.start_volume_l, volumeDigits())} L`)),
        el("span", {}, "Change ", el("b", {}, `${num(a.last_volume_l - a.start_volume_l, 2)} L`)),
        el("span", {}, "Peak rate ", el("b", {}, `${num(a.peak_rate_lpm, 2)} L/min`)),
      ),
    ),
    el("a", { class: "btn btn-quiet", href: `/alerts/${a.id}` }, "Open evidence", icon("chevron", "icon-sm")),
  )));
  renderAlertTile();
  if (pinned) return;
  requestAnimationFrame(() => {
    for (const a of alerts) {
      if (S.acked.has(a.id) || a.displayed_at_ms) continue;
      S.acked.add(a.id);
      api(`/api/alerts/${a.id}/displayed`, { method: "POST", body: { displayed_at_ms: Math.round(now()) } }).catch(() => S.acked.delete(a.id));
    }
  });
}

// ---------------------------------------------------------------- sensor node (Uno: HC-SR04, A0 probe, DHT11)
function renderSensors() {
  const cal = S.status.calibration;
  const show = S.aux !== null || cal.tank?.board === "UNO";
  $("#sensors").hidden = !show;
  if (!show) return;
  const floor = cal.tank?.floor_distance_cm;
  const set = (id, value, digits, sub) => {
    const card = $(id);
    card.querySelector(".v").textContent = value === null || value === undefined ? "—" : num(value, digits);
    if (sub !== undefined) card.querySelector(".sub").textContent = sub;
  };
  // the newest echo, valid or not: a reading outside the tank is still a working sensor
  const echo = S.echo;
  const d = echo?.distance_cm ?? S.distance;
  let sub = "";
  if (echo && echo.quality === "out_of_range" && floor !== undefined && d > floor) {
    sub = `Beyond the tank floor (${num(floor, 0)} cm): is the sensor over the water?`;
  } else if (echo && echo.quality === "out_of_range") {
    sub = "Closer than the calibrated range: the tank may be over-full";
  } else if (echo && echo.quality === "spike") {
    sub = "Momentary jump, not used for the volume";
  } else if (S.distance !== null && floor !== undefined) {
    const level = S.volume !== null ? (100 * S.volume) / cal.capacity_l : null;
    sub = `Water depth ${num(floor - S.distance, 2)} cm · level ${num(level, 2)} %`;
  }
  set("#sn-ultra", d, 2, sub);
  const raw = S.aux?.water_raw ?? null;
  set("#sn-water", raw, 0, raw === null ? "" : `${num((100 * raw) / 1023, 0)} % of the ADC range`);
  set("#sn-temp", S.aux?.temperature_c ?? null, 1);
  set("#sn-rh", S.aux?.humidity_pct ?? null, 0);
  const t1 = S.points.length ? S.points[S.points.length - 1].t : now();
  const recent = S.points.filter((p) => p.t >= t1 - 120_000);
  sensorSparks.ultra.setData(recent.map((p) => ({ t: p.t, y: p.d })));
  sensorSparks.water.setData(recent.map((p) => ({ t: p.t, y: p.water })));
  sensorSparks.temp.setData(recent.map((p) => ({ t: p.t, y: p.temp })));
  sensorSparks.rh.setData(recent.map((p) => ({ t: p.t, y: p.rh })));
}

// ---------------------------------------------------------------- replay: chart crosshair -> tank
function replay(p) {
  const chip = $("#replay");
  if (!p || p.v === null || p.v === undefined) {
    tank.endPreview();
    chip.hidden = true;
    return;
  }
  tank.preview({ distance: p.projected ? tank.distanceAt(p.v) : p.d, volume: p.v, quality: "valid" });
  chip.hidden = false;
  chip.querySelector("span").textContent =
    `${p.projected ? "Projected" : "Replaying"} ${clock(p.t, !p.projected)} · ${num(p.v, volumeDigits())} L`;
}

// ---------------------------------------------------------------- outlook: projection + node checks
// Both come from /api/insights (app/insights.py): read-only analytics, never fed back
// into detection. "Net depletion", not consumption (F15).
function relative(ms) {
  if (ms <= 60_000) return ["<1", "min"];
  const m = Math.round(ms / 60_000);
  if (m < 60) return [String(m), "min"];
  const h = Math.floor(m / 60);
  return [`${h} h ${String(m % 60).padStart(2, "0")}`, ""];
}

function renderForecast(redrawChart = false) {
  const f = S.insights?.forecast;
  const cal = S.status.calibration, vd = volumeDigits(), rd = cal.capacity_l <= 5 ? 3 : 2;
  const pill = $("#f-pill"), range = $("#f-range");
  const setPill = (cls, text, ic) => {
    pill.className = `pill ${cls}`;
    pill.replaceChildren(ic ? icon(ic) : el("span", { class: "dot" }), el("span", { class: "txt" }, text));
  };
  const usable = f && f.state !== "insufficient";
  if (redrawChart) {
    chart.setForecast(usable && !S.status.session?.closed_at_ms ? f : null);
    $("#key-projection").hidden = !usable;
  }
  $("#f-rate").textContent = usable ? `${num(f.rate_lpm, rd)} ± ${num((f.rate_high_lpm - f.rate_low_lpm) / 2, rd)} L/min` : "—";
  $("#f-now").textContent = usable ? `${num(f.volume_now_l, vd)} L` : "—";
  $("#f-fit").textContent = usable ? `${duration(f.window_ms)} · ${f.points} readings` : "—";
  range.hidden = true;
  if (S.insights?.closed) {
    $("#f-title").textContent = "Projection";
    $("#f-value").textContent = "—"; $("#f-unit").textContent = "";
    $("#f-sub").textContent = "This session has ended.";
    setPill("pill-closed", "Closed");
    return;
  }
  if (!usable) {
    $("#f-title").textContent = "Projection";
    $("#f-value").textContent = "—"; $("#f-unit").textContent = "";
    $("#f-sub").textContent = f?.reason ? `${f.reason}.` : "Needs continuous valid readings.";
    setPill("pill-quiet", "Waiting");
    return;
  }
  if (f.state === "steady") {
    $("#f-title").textContent = "Level steady";
    $("#f-value").textContent = "Steady"; $("#f-unit").textContent = "";
    $("#f-sub").textContent = `No measurable net depletion over the last ${duration(f.window_ms)}: the rate is within ±${num(Math.max(Math.abs(f.rate_low_lpm), Math.abs(f.rate_high_lpm)), rd)} L/min of zero.`;
    setPill("pill-live", "Steady", "steady");
    return;
  }
  const draining = f.state === "draining";
  $("#f-title").textContent = draining ? "Time to empty" : "Time to full";
  setPill("pill-quiet", draining ? "Draining" : "Rising", draining ? "trend-down" : "trend-up");
  const t = now();
  if (f.beyond_horizon) {
    $("#f-value").textContent = "> 1"; $("#f-unit").textContent = "day";
  } else {
    const [v, u] = relative(Math.max(0, f.eta_ms - t));
    $("#f-value").textContent = v; $("#f-unit").textContent = u;
  }
  const target = draining ? `the bottom of the calibrated range (${num(f.min_volume_l, vd)} L)` : `the calibrated top (${num(f.max_volume_l, vd)} L)`;
  $("#f-sub").textContent = f.beyond_horizon
    ? `At ${num(Math.abs(f.rate_lpm), rd)} L/min the tank would take more than a day to reach ${target}.`
    : `Around ${clock(f.eta_ms, false)}, ${draining ? "falling" : "rising"} at ${num(Math.abs(f.rate_lpm), rd)} L/min towards ${target}. A projection, not a promise: it assumes the rate holds.`;
  if (!f.beyond_horizon) {
    // the 90 % range on a track that runs from now to the latest estimate
    const late = f.eta_late_ms ?? f.eta_ms + (f.eta_ms - t) * 0.5;
    const frac = (ms) => Math.max(0, Math.min(1, (ms - t) / Math.max(1, late - t)));
    range.hidden = false;
    const band = range.querySelector(".band");
    band.style.left = `${frac(f.eta_early_ms) * 100}%`;
    band.style.right = `${(1 - frac(late)) * 100}%`;
    range.querySelector(".mark").style.left = `${frac(f.eta_ms) * 100}%`;
    const [ev, eu] = relative(Math.max(0, f.eta_early_ms - t));
    $("#f-early").textContent = `Earliest ${ev}${eu ? ` ${eu}` : ""}`;
    if (f.eta_late_ms) {
      const [lv, lu] = relative(Math.max(0, f.eta_late_ms - t));
      $("#f-late").textContent = `Latest ${lv}${lu ? ` ${lu}` : ""}`;
    } else $("#f-late").textContent = "Latest: over a day";
  }
}

const CHECK_ICON = { ok: "check", attention: "alert", waiting: "clock" };

function renderChecks() {
  const checks = S.insights?.checks ?? [];
  $("#check-list").replaceChildren(...(checks.length ? checks.map((c) => el("li", { class: `check is-${c.status}` },
    el("span", { class: "c-badge" }, icon(CHECK_ICON[c.status] ?? "info", "icon-sm")),
    el("div", { class: "c-body" },
      el("div", { class: "c-line" }, el("b", {}, c.name), el("span", { class: "c-value" }, c.value)),
      c.advice ? el("p", { class: "c-advice" }, c.advice) : null),
  )) : [el("li", { class: "check is-waiting" }, el("span", { class: "c-badge" }, icon("clock", "icon-sm")),
    el("div", { class: "c-body" }, el("div", { class: "c-line" }, el("b", {}, "No live session"),
      el("span", { class: "c-value" }, S.insights?.closed ? "This session has ended" : "Waiting for the sensor node"))))]));
  const pill = $("#checks-pill");
  const attention = checks.filter((c) => c.status === "attention").length;
  const ok = checks.filter((c) => c.status === "ok").length;
  const [cls, text, ic] = attention ? ["pill-warning", `${attention} need${attention === 1 ? "s" : ""} attention`, "alert"]
    : ok ? ["pill-live", `${ok} of ${checks.length} pass`, "check"] : ["pill-quiet", "Waiting", null];
  pill.className = `pill ${cls}`;
  pill.replaceChildren(ic ? icon(ic) : el("span", { class: "dot" }), el("span", { class: "txt" }, text));
}

let insightsAt = 0, insightsBusy = false;
async function refreshInsights() {
  if (insightsBusy) return;
  insightsBusy = true;
  try {
    const sid = pinned || S.sessionId;
    S.insights = await api(`/api/insights${sid ? `?session=${encodeURIComponent(sid)}` : ""}`);
    insightsAt = Date.now();
    renderForecast(true);
    renderChecks();
  } catch { /* keep the last outlook; the connection pill reports the outage */ }
  finally { insightsBusy = false; }
}

// ---------------------------------------------------------------- detectors
function renderDetectors() {
  const dets = S.detectors;
  const warming = S.procState === "warming_up" || !dets;
  for (const m of METHODS) {
    const card = $(`#det-${m}`);
    const d = dets?.[m];
    const thr = m === "iforest" ? S.status.config.iforest_score_threshold : S.status.config.threshold_rate_lpm;
    const score = d?.score;
    const digits = m === "iforest" ? 3 : 2;
    card.querySelector(".num-score").textContent = score === null || score === undefined ? "—" : num(score, digits);
    card.querySelector(".d-of").textContent = m === "iforest" ? `threshold ${num(thr, 3)}` : `limit ${num(thr, 2)} L/min`;
    const max = thr * 1.6;
    const frac = score === null || score === undefined ? 0 : Math.max(0, Math.min(1, score / max));
    const fill = card.querySelector(".fill");
    fill.style.width = `${frac * 100}%`;
    fill.style.background = d?.final_flag ? "var(--critical)" : m === "iforest" ? "var(--series-if)" : "var(--series-th)";
    card.querySelector(".tick").style.left = `${(thr / max) * 100}%`;
    const tl = card.querySelector(".tick-label");
    tl.style.left = `${(thr / max) * 100}%`;
    tl.textContent = m === "iforest" ? "Threshold" : "Limit";
    card.querySelector(".d-raw").textContent = !d || score === null || score === undefined ? "—" : d.raw_flag ? "Above" : "Below";
    card.querySelector(".d-gate").textContent = !d || score === null || score === undefined ? "—" : d.gate_open ? "Open · losing liquid" : "Closed";
    const p = d?.persistence ?? S.status.config.persistence_samples;
    const run = d?.run ?? 0;
    card.querySelector(".d-dots").replaceChildren(...Array.from({ length: p }, (_, i) => el("i", { class: i < run ? "on" : "" })));
    card.querySelector(".d-run").textContent = `${Math.min(run, p)}/${p}`;
    const open = [...S.openAlerts.values()].some((a) => a.method === m);
    const pill = card.querySelector(".d-pill");
    let cls = "pill-quiet", text = "Clear";
    if (warming) text = "Paused · warming up";
    else if (open) { cls = "pill-alert"; text = "Alert open"; }
    else if (run > 0) { cls = "pill-warning"; text = `Flagged ${Math.min(run, p)}/${p}`; }
    else cls = "pill-live";
    pill.className = `pill d-pill ${cls}`;
    pill.querySelector(".txt").textContent = text;
    card.classList.toggle("is-flagged", run > 0 || open);
  }
}

function updateSparks() {
  const t1 = S.points.length ? S.points[S.points.length - 1].t : now();
  const recent = S.points.filter((p) => p.t >= t1 - 120_000);
  sparks.iforest.setData(recent.map((p) => ({ t: p.t, y: p.ifs })), S.status.config.iforest_score_threshold);
  sparks.threshold.setData(recent.map((p) => ({ t: p.t, y: p.rate })), S.status.config.threshold_rate_lpm);
}

// ---------------------------------------------------------------- journey (§5.3)
const JOURNEY = [
  ["Receive", "inbox"], ["Guard", "shield"], ["Quality", "check"], ["Gap check", "unlink"],
  ["Calibrate", "ruler"], ["Features", "layers"], ["Detect", "activity"], ["Gate & persist", "gate"],
  ["Episode", "bell"], ["Store & push", "send"],
];
const journey = $("#journey");
const rail = el("div", { class: "rail" }, el("span", {}));
const pulse = el("div", { class: "pulse" });
const stepEls = JOURNEY.map(([name, ic]) => el("div", { class: "jstep" },
  el("div", { class: "node" }, icon(ic)), el("div", { class: "name" }, name), el("div", { class: "val" }, "—")));
journey.replaceChildren(rail, pulse, ...stepEls);
let journeyTimers = [];

function journeyModel(r) {
  const out = [];
  const valid = r.quality === "valid";
  out.push(["ok", `#${r.sample_id} · ${clock(r.acquired_at_ms)}`]);
  out.push(["ok", "Device key accepted"]);
  out.push([valid ? "ok" : "warn", `${QUALITY_NAMES[r.quality]}${r.distance_cm === null ? " · no echo" : ` · ${num(r.distance_cm, 1)} cm`}`]);
  if (!valid) {
    while (out.length < JOURNEY.length - 1) out.push(["skip", "Not used"]);
    out.push(["ok", r.server_ms !== undefined ? `Stored as ${QUALITY_NAMES[r.quality].toLowerCase()} · ${num(r.server_ms, 1)} ms` : "Stored"]);
    return out;
  }
  out.push([r.gap_reset ? "warn" : "ok", r.gap_reset ? "Gap found · history reset" : "Continuous"]);
  out.push(["ok", `${num(r.distance_cm, 1)} cm = ${num(r.volume_l, 2)} L`]);
  if (!r.features) {
    out.push(["warn", `Warming up ${r.window_fill ?? "—"}/${r.window_samples ?? "—"}`]);
    while (out.length < JOURNEY.length - 1) out.push(["skip", "Waiting for a full window"]);
    out.push(["ok", r.server_ms !== undefined ? `${num(r.server_ms, 1)} ms on the server` : "Stored"]);
    return out;
  }
  const di = r.detectors.iforest, dt = r.detectors.threshold;
  out.push(["ok", `${num(r.features.rate_trailing_lpm, 2)} L/min trailing`]);
  out.push([di.raw_flag || dt.raw_flag ? "warn" : "ok", `IF ${num(di.score, 2)} · TH ${num(dt.score, 2)}`]);
  const run = Math.max(di.run, dt.run);
  out.push([di.final_flag || dt.final_flag ? "bad" : run ? "warn" : "ok", `${di.gate_open ? "Gate open" : "Gate closed"} · ${Math.min(run, di.persistence)}/${di.persistence}`]);
  const n = S.openAlerts.size;
  out.push([n ? "bad" : "ok", n ? `${n} episode${n > 1 ? "s" : ""} open` : "None open"]);
  out.push(["ok", r.server_ms !== undefined ? `${num(r.server_ms, 1)} ms on the server` : "Stored"]);
  return out;
}

function renderJourney(r, animate) {
  if (!r) return;
  journeyTimers.forEach(clearTimeout);
  journeyTimers = [];
  const model = journeyModel(r);
  const lastIdx = model.reduce((acc, [st], i) => (st !== "skip" ? i : acc), 0);
  const n = JOURNEY.length;
  const apply = (i) => {
    const [st, val] = model[i];
    stepEls[i].className = `jstep ${st}`;
    stepEls[i].querySelector(".val").textContent = val;
  };
  const railSpan = rail.firstChild;
  const pct = (lastIdx / (n - 1)) * 100;
  if (!animate || reducedMotion) {
    model.forEach((_, i) => apply(i));
    railSpan.classList.remove("run");
    railSpan.style.width = `${pct}%`;
    return;
  }
  stepEls.forEach((s) => { s.className = "jstep"; });
  railSpan.classList.remove("run");
  railSpan.style.width = "0";
  void railSpan.offsetWidth;
  railSpan.classList.add("run");
  railSpan.style.width = `${pct}%`;
  const dur = 700;
  pulse.animate(
    [{ left: `${(0.5 / n) * 100}%`, opacity: 1 }, { left: `${((lastIdx + 0.5) / n) * 100}%`, opacity: 1 }, { opacity: 0 }],
    { duration: dur + 200, easing: "cubic-bezier(0.65, 0, 0.35, 1)" },
  );
  for (let i = 0; i < n; i++) {
    journeyTimers.push(setTimeout(() => apply(i), i <= lastIdx ? (i / Math.max(lastIdx, 1)) * dur : dur));
  }
}

function journeyFromStatus(st) {
  const m = st.latest?.quality === "sensor_error" ? st.latest_valid : st.latest;
  if (!m) return null;
  return {
    sample_id: m.sample_id, acquired_at_ms: m.acquired_at_ms, distance_cm: m.distance_cm, quality: m.quality,
    volume_l: m.volume_l, gap_reset: false, features: st.features, detectors: st.detectors,
    window_fill: st.window_fill, window_samples: st.config.window_samples,
  };
}

// ---------------------------------------------------------------- data flow
async function loadSeries() {
  if (!S.sessionId) { chart.setData({ points: [], alerts: [], nowMs: now() }); return; }
  chart.container.classList.add("is-loading");
  const res = await api(`/api/series?session=${encodeURIComponent(S.sessionId)}`);
  // A sample with no valid echo is skipped silently: no point, no mark, no gap of its own
  // (the server still stores it, for traceability and the CSV export).
  S.points = toPoints(res.points).filter((p) => p.q !== "sensor_error");
  chart.setData({ points: S.points, alerts: res.alerts, nowMs: now() });
  chart.container.classList.remove("is-loading");
  $("#chart-meta").textContent = `${S.points.length.toLocaleString()} readings`;
  updateSparks();
  renderSensors();
  renderDepletion();
}

async function refreshStatus(full = false) {
  const st = await api(`/api/status${S.sessionId || pinned ? `?session=${encodeURIComponent(pinned || S.sessionId)}` : ""}`);
  applyStatus(st);
  if (full) await loadSeries();
}

function applyStatus(st) {
  const changed = (st.session?.id ?? null) !== S.sessionId;
  S.status = st;
  S.offset = st.server_time_ms - Date.now();
  S.sessionId = st.session?.id ?? null;
  S.lastReceived = st.latest?.received_at_ms ?? null;
  S.lastQuality = st.latest_valid?.quality ?? null;
  S.volume = st.latest_valid?.volume_l ?? null;
  S.aux = st.aux ?? null;
  S.echo = st.latest?.quality !== "sensor_error" ? st.latest : st.latest_valid ?? null;
  S.distance = st.latest_valid?.distance_cm ?? null;
  S.procState = st.processing_state;
  S.detectors = st.detectors;
  S.features = st.features;
  S.openAlerts = new Map((st.open_alerts || []).map((a) => [a.id, a]));
  $("#footer-config").textContent = st.config.version;
  $("#footer-cal").textContent = st.calibration.version;
  renderHero(); renderState(); renderDepletion(); renderAlerts(); renderDetectors(); renderSensors();
  renderJourney(journeyFromStatus(st), false);
  if (changed) refreshInsights();
  return changed;
}

function onReading(r) {
  if (pinned && r.session_id !== pinned) return;
  if (r.session_id !== S.sessionId) { refreshStatus(true); return; }
  S.lastReceived = r.received_at_ms;  // the node is alive either way
  if (r.quality === "sensor_error") return;  // no valid echo: skip silently, keep the last valid figures
  S.lastQuality = r.quality;
  S.serverMs = r.server_ms;
  S.procState = r.state;
  S.detectors = r.detectors;
  S.features = r.features;
  if (r.quality === "valid") { S.volume = r.volume_l; S.distance = r.distance_cm; }
  S.echo = { distance_cm: r.distance_cm, quality: r.quality };
  if (r.water_raw !== undefined && (r.water_raw !== null || r.temperature_c !== null || r.humidity_pct !== null)) {
    S.aux = { water_raw: r.water_raw, temperature_c: r.temperature_c, humidity_pct: r.humidity_pct };
  }
  chart.appendPoint({
    id: null, sample: r.sample_id, t: r.acquired_at_ms, d: r.distance_cm, v: r.volume_l, q: r.quality,
    ifs: r.detectors.iforest.score, rate: r.detectors.threshold.score,
    iff: r.detectors.iforest.final_flag ? 1 : 0, thf: r.detectors.threshold.final_flag ? 1 : 0,
    water: r.water_raw ?? null, temp: r.temperature_c ?? null, rh: r.humidity_pct ?? null,
  });
  chart.setData({ nowMs: now() });
  $("#chart-meta").textContent = `${S.points.length.toLocaleString()} readings`;
  tank.ping(r.quality !== "sensor_error");
  renderHero(); renderState(); renderDepletion(); renderDetectors(); updateSparks(); renderSensors();
  renderJourney(r, true);
  if (Date.now() - insightsAt > 3000) refreshInsights();
}

function onAlert({ alert }) {
  if (alert.session_id !== S.sessionId) return;
  chart.upsertAlert(alert);
  if (alert.status === "open") S.openAlerts.set(alert.id, { ...S.openAlerts.get(alert.id), ...alert });
  else S.openAlerts.delete(alert.id);
  renderAlerts(); renderState(); renderDetectors();
  chart.setData({ nowMs: now() });
}

$$("#range .chip").forEach((chip) => chip.addEventListener("click", () => {
  $$("#range .chip").forEach((c) => c.setAttribute("aria-pressed", String(c === chip)));
  const span = chip.dataset.span;
  chart.setRange(span ? { span: Number(span) } : null);
}));

applyStatus(initial);
renderForecast(true);
renderChecks();
loadSeries();
const stream = liveStream();
stream.on("reading", onReading);
stream.on("alert", onAlert);
stream.on("session", () => { if (!pinned) refreshStatus(true); });
stream.on("connection", (up) => { if (up) refreshStatus(false); });
setInterval(() => {
  renderState();
  renderForecast();  // the countdown moves with the clock between refreshes
  if (S.openAlerts.size) chart.setData({ nowMs: now() });
}, 1000);
setInterval(() => refreshStatus(false).catch(() => {}), 30_000);
setInterval(() => { if (Date.now() - insightsAt > 9000) refreshInsights(); }, 10_000);
