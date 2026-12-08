// Shared helpers: DOM, formatting, API calls, the live stream and the header status pill.

export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
export const SVG_NS = "http://www.w3.org/2000/svg";
export const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
export const DASH = "—";

// Build DOM without innerHTML: strings become text nodes (labels can be untrusted data).
export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  setAttrs(node, attrs);
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return node;
}

export function svg(tag, attrs = {}, ...children) {
  const node = document.createElementNS(SVG_NS, tag);
  setAttrs(node, attrs);
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return node;
}

function setAttrs(node, attrs) {
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") node.setAttribute("class", v);
    else if (k === "text") node.textContent = v;
    else if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v === true ? "" : String(v));
  }
}

export function icon(name, cls = "") {
  return svg("svg", { class: `icon ${cls}`, "aria-hidden": "true" }, svg("use", { href: `#i-${name}` }));
}

// ---------------------------------------------------------------- formatting
const nf = new Map();
export function num(v, digits = 1) {
  if (v === null || v === undefined || Number.isNaN(v)) return DASH;
  if (!nf.has(digits)) nf.set(digits, new Intl.NumberFormat(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits }));
  return nf.get(digits).format(v);
}

const pad = (n) => String(n).padStart(2, "0");
export function clock(ms, seconds = true) {
  if (ms === null || ms === undefined) return DASH;
  const d = new Date(ms);
  return seconds ? `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}` : `${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function dateTime(ms) {
  if (ms === null || ms === undefined) return DASH;
  const d = new Date(ms);
  return `${d.toLocaleDateString(undefined, { day: "numeric", month: "short" })}, ${clock(ms)}`;
}

export function ago(ms, now) {
  if (ms === null || ms === undefined) return DASH;
  const s = Math.max(0, Math.round((now - ms) / 1000));
  if (s < 2) return "just now";
  if (s < 60) return `${s} s ago`;
  const m = Math.round(s / 60);
  if (m < 60) return `${m} min ago`;
  const h = Math.round(m / 60);
  if (h < 48) return `${h} h ago`;
  return `${Math.round(h / 24)} days ago`;
}

export function duration(ms) {
  if (ms === null || ms === undefined) return DASH;
  const s = Math.round(ms / 1000);
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
  if (h) return `${h} h ${pad(m)} min`;
  if (m) return `${m} min ${pad(r)} s`;
  return `${r} s`;
}

export const METHOD_NAMES = { iforest: "Isolation Forest", threshold: "Threshold baseline" };
export const QUALITY_NAMES = { valid: "Valid", sensor_error: "Sensor error", out_of_range: "Out of range", spike: "Spike" };
export const ALERT_TEXT = "Unusual depletion – investigate"; // F22: fixed, neutral wording

// ---------------------------------------------------------------- motion
export const easeOut = (t) => 1 - Math.pow(1 - t, 3);
export function tween(from, to, ms, onUpdate, ease = easeOut) {
  if (reducedMotion || from === null || from === undefined || !Number.isFinite(from)) { onUpdate(to); return () => {}; }
  let raf, start;
  const step = (now) => {
    start ??= now;
    const t = Math.min(1, (now - start) / ms);
    onUpdate(from + (to - from) * ease(t));
    if (t < 1) raf = requestAnimationFrame(step);
  };
  raf = requestAnimationFrame(step);
  return () => cancelAnimationFrame(raf);
}

// ---------------------------------------------------------------- API
const csrf = () => document.querySelector('meta[name="csrf-token"]')?.content || "";

export async function api(path, { method = "GET", body } = {}) {
  const res = await fetch(path, {
    method,
    headers: { "Accept": "application/json", ...(body ? { "Content-Type": "application/json" } : {}), "X-CSRF-Token": csrf() },
    body: body ? JSON.stringify(body) : undefined,
    credentials: "same-origin",
  });
  if (res.status === 401) { window.location.assign("/login"); throw new Error("signed out"); }
  if (!res.ok) throw new Error(`${method} ${path} failed: ${res.status}`);
  return res.json();
}

// ---------------------------------------------------------------- live stream (F25)
class LiveStream {
  constructor(url) {
    this.handlers = new Map();
    this.connected = false;
    this.source = new EventSource(url, { withCredentials: true });
    this.source.addEventListener("open", () => { this.connected = true; this.emit("connection", true); });
    this.source.addEventListener("error", () => { this.connected = false; this.emit("connection", false); });
    for (const type of ["reading", "alert", "session"]) {
      this.source.addEventListener(type, (e) => this.emit(type, JSON.parse(e.data)));
    }
  }
  on(type, fn) {
    if (!this.handlers.has(type)) this.handlers.set(type, new Set());
    this.handlers.get(type).add(fn);
    return () => this.handlers.get(type).delete(fn);
  }
  emit(type, data) { for (const fn of this.handlers.get(type) || []) fn(data); }
}

let shared;
export function liveStream() {
  shared ??= new LiveStream("/api/stream");
  return shared;
}

// ---------------------------------------------------------------- header connection pill (T2)
const PILL = {
  live: ["pill-live", "Live"],
  stale: ["pill-stale", "Stale"],
  no_data: ["pill-quiet", "No data"],
  closed: ["pill-closed", "Session closed"],
  offline: ["pill-stale", "Server unreachable"],
};

export function setConnectionPill(pill, state) {
  if (!pill) return;
  const [cls, text] = PILL[state] || PILL.no_data;
  pill.className = `pill ${cls}`;
  pill.querySelector(".txt").textContent = text;
  pill.dataset.state = state;
}

export function initConnectionPill(pill) {
  if (!pill || pill.dataset.managed) return;
  let status = null, offset = 0, lastReceived = null, sessionId = null, serverUp = true;

  const render = () => {
    if (!serverUp) return setConnectionPill(pill, "offline");
    if (!status) return;
    if (status.connection === "closed" || status.connection === "no_data") return setConnectionPill(pill, status.connection);
    const now = Date.now() + offset;
    setConnectionPill(pill, lastReceived !== null && now - lastReceived <= status.config.stale_after_ms ? "live" : "stale");
  };
  const refresh = async () => {
    try {
      status = await api("/api/status");
      serverUp = true;
      offset = status.server_time_ms - Date.now();
      sessionId = status.session?.id ?? null;
      lastReceived = status.latest?.received_at_ms ?? null;
    } catch { serverUp = false; }
    render();
  };
  const stream = liveStream();
  stream.on("reading", (r) => {
    if (sessionId === null || r.session_id !== sessionId) return refresh();
    lastReceived = r.received_at_ms;
    if (status) status.connection = "live";
    render();
  });
  stream.on("session", refresh);
  refresh();
  setInterval(render, 1000);
  setInterval(refresh, 15000);
}
