// The tank illustration. Everything is drawn to scale from the calibration and the
// tank geometry: the sensor face is the origin, the liquid surface sits at the measured
// distance, graduations sit where the reference volumes were calibrated, and the hover
// readout converts any level back to litres with the same piecewise-linear map the
// server uses. Flat colours only.

import { svg, num, reducedMotion } from "./core.js";

const C = {
  ink: "#15191d", ink2: "#5b636b", ink3: "#6b737b", line: "#dadfe3", fill2: "#eef1f3", fill3: "#e6eaed",
  accent: "#016a71", accentSoft: "#e7f1f2", liquid: "#cfe6e8", liquidDeep: "#b9dadd", pcb: "#081f22",
  critical: "#d92d20", warning: "#b54708", white: "#ffffff",
};

let uid = 0;

export class Tank {
  constructor(root, calibration, opts = {}) {
    this.root = root;
    this.opts = { compact: false, interactive: true, beakerCapacity: null, ...opts };
    this.id = `tank${++uid}`;
    this.setCalibration(calibration);
    this.state = { mode: "no_data", distance: null, volume: null, quality: null, rate: 0, alert: false, collected: 0,
                   waterRaw: null, temperature: null, humidity: null };
    this.level = null; // animated surface y
    this.phase = 0;
    this.pings = [];
    this.drips = [];
    this.dripCarry = 0;
    this.last = performance.now();
    this.build();
    this.loop = this.loop.bind(this);
    this.raf = requestAnimationFrame(this.loop);
  }

  setCalibration(cal) {
    this.cal = cal;
    this.fitted = cal.fitted.slice().sort((a, b) => a.distance_cm - b.distance_cm);
    const t = cal.tank || {};
    const dMin = this.fitted[0].distance_cm;
    const dMax = this.fitted[this.fitted.length - 1].distance_cm;
    this.dMin = dMin; this.dMax = dMax;
    this.floorD = t.floor_distance_cm ?? dMax + 2;
    this.rimD = t.rim_distance_cm ?? Math.max(dMin - 3, 1);
    this.blindD = t.blind_zone_cm ?? null;
    this.a0 = t.base_area_cm2 ?? null;
    this.k = t.taper_cm2_per_cm ?? 0;
    this.board = t.board ?? "ESP32";  // what the node is drawn as
    this.link = t.link ?? "wifi";  // how it reaches the server
    this.probeLen = t.probe_length_cm ?? null;  // resistive water-level sensor, from the floor up
    this.vd = cal.capacity_l <= 5 ? 2 : 1;  // volume decimals: 0.39 L on the bench tank, 14.2 L on 20 L
    this.beakerCap = this.opts.beakerCapacity ?? cal.capacity_l / 2;
    const compact = this.opts.compact;
    this.W = compact ? 300 : 460;
    this.H = compact ? 372 : 552;
    this.y0 = compact ? 26 : 92;
    this.floorY = compact ? this.H - 16 : 470;
    this.s = (this.floorY - this.y0) / this.floorD;
    this.cx = compact ? 150 : 196;
  }

  // ---------------------------------------------------------------- geometry
  y(d) { return this.y0 + d * this.s; }
  dAt(y) { return (y - this.y0) / this.s; }
  hw(d) {
    const h = Math.max(0, this.floorD - d);
    if (this.a0) return Math.sqrt((this.a0 + this.k * h) / Math.PI) * this.s;
    return 0.42 * (this.floorD - this.rimD) * this.s;
  }
  volumeAt(d) {
    const f = this.fitted;
    if (d < f[0].distance_cm || d > f[f.length - 1].distance_cm) return null;
    for (let i = 1; i < f.length; i++) {
      if (d <= f[i].distance_cm) {
        const a = f[i - 1], b = f[i];
        return a.volume_l + (b.volume_l - a.volume_l) * (d - a.distance_cm) / (b.distance_cm - a.distance_cm);
      }
    }
    return f[f.length - 1].volume_l;
  }
  wallPoints(side) {
    const pts = [];
    const steps = 24;
    for (let i = 0; i <= steps; i++) {
      const d = this.rimD + (this.floorD - this.rimD) * (i / steps);
      pts.push([this.cx + side * this.hw(d), this.y(d)]);
    }
    return pts;
  }

  // ---------------------------------------------------------------- build
  build() {
    const r = this.root;
    const { W, H, cx } = this;
    const compact = this.opts.compact;
    r.replaceChildren();
    r.setAttribute("viewBox", `0 0 ${W} ${H}`);
    r.setAttribute("role", "img");
    r.classList.add("tank");

    const left = this.wallPoints(-1), right = this.wallPoints(1);
    const interior = [...left, ...right.slice().reverse()].map((p) => p.join(",")).join(" ");
    const rimY = this.y(this.rimD), floorY = this.floorY;
    const maxHw = Math.max(this.hw(this.rimD), this.hw(this.floorD));

    const defs = svg("defs", {},
      svg("clipPath", { id: `${this.id}-clip` }, svg("polygon", { points: interior })),
      svg("pattern", { id: `${this.id}-hatch`, width: 6, height: 6, patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)" },
        svg("line", { x1: 0, y1: 0, x2: 0, y2: 6, stroke: C.line, "stroke-width": 1.5 })),
    );
    r.append(defs);

    // gantry + mount (full view only)
    if (!compact) {
      const barY = this.y0 - 34;
      const postX = maxHw + 18;
      r.append(svg("g", { fill: "none", stroke: C.line, "stroke-width": 3, "stroke-linecap": "round" },
        svg("path", { d: `M${cx - postX},${rimY - 2} V${barY} H${cx + postX} V${rimY - 2}` }),
      ));
      // the node + cable to the ultrasonic sensor
      const uno = this.board === "UNO";
      const bx = 22, by = 14;
      this.cable = svg("path", {
        d: `M${bx + 74},${by + 22} C${bx + 120},${by + 22} ${cx - 40},${barY - 26} ${cx},${barY - 8} V${this.y0 - 26}`,
        fill: "none", stroke: C.ink3, "stroke-width": 1.5,
      });
      r.append(this.cable);
      const board = uno
        ? svg("g", {},  // Uno: long chip, header strip, USB-B socket on the left edge
          svg("rect", { x: bx, y: by, width: 74, height: 44, rx: 5, fill: "#0b5c63" }),
          svg("rect", { x: bx - 6, y: by + 6, width: 12, height: 13, rx: 2, fill: "#aeb6bd" }),
          svg("rect", { x: bx + 24, y: by + 24, width: 40, height: 9, rx: 1.5, fill: "#1d2b2f" }),
          svg("rect", { x: bx + 14, y: by + 3, width: 56, height: 4, rx: 1, fill: "#1d2b2f" }),
          svg("text", { x: bx + 30, y: by + 18.5, "text-anchor": "middle", fill: "#cfe6e8", "font-size": 8, "font-family": "Roboto, sans-serif", "font-weight": 700 }, "UNO"))
        : svg("g", {},
          svg("rect", { x: bx, y: by, width: 74, height: 44, rx: 7, fill: C.pcb }),
          svg("rect", { x: bx + 10, y: by + 11, width: 22, height: 22, rx: 3, fill: "#1d3a3e" }),
          svg("path", { d: `M${bx + 44},${by + 10} h18 v5 h-14 v5 h14 v5 h-14 v5 h14`, fill: "none", stroke: "#6fa7ad", "stroke-width": 1.4 }),
          svg("text", { x: bx + 21, y: by + 25.5, "text-anchor": "middle", fill: "#9cc5c9", "font-size": 7, "font-family": "Roboto, sans-serif", "font-weight": 500 }, this.board));
      this.led = svg("circle", { cx: bx + 64, cy: by + 36, r: 3.2, fill: C.ink3 });
      board.append(this.led);
      r.append(board);
      if (this.link === "usb") {  // the Uno reaches the laptop over its USB cable
        r.append(svg("path", { d: `M${bx - 6},${by + 12} H${bx - 16} V${by + 2}`, fill: "none", stroke: C.ink3, "stroke-width": 2.5, "stroke-linecap": "round" }));
        this.wifi = svg("text", { x: bx + 82, y: by + 14, fill: C.accent, "font-size": 9, "font-weight": 700, "font-family": "Roboto, sans-serif", opacity: 0.35 }, "USB");
      } else {
        this.wifi = svg("g", { fill: "none", stroke: C.accent, "stroke-width": 1.6, "stroke-linecap": "round", opacity: 0.18 },
          svg("path", { d: `M${bx + 86},${by + 6} a10 10 0 0 1 0 14` }),
          svg("path", { d: `M${bx + 92},${by + 1} a16 16 0 0 1 0 24` }),
        );
      }
      r.append(this.wifi);
      r.append(svg("text", { x: bx, y: by + 58, fill: C.ink3, "font-size": 11, "font-family": "Roboto, sans-serif", dy: 10 },
        uno ? "Arduino Uno" : "Sensor node"));
      if (uno) {  // DHT11 on D2, reading the air next to the tank (top right, clear of the tank)
        const dx = this.W - 118, dy = 10;
        r.append(svg("g", {},
          svg("rect", { x: dx, y: dy, width: 18, height: 24, rx: 2.5, fill: "#5fa8d3" }),
          ...[0, 1, 2, 3].map((i) => svg("rect", { x: dx + 3, y: dy + 4 + i * 5, width: 12, height: 2.4, rx: 1, fill: "#2c6f96" })),
          svg("text", { x: dx + 24, y: dy + 9, fill: C.ink3, "font-size": 10, "font-family": "Roboto, sans-serif" }, "DHT11"),
        ));
        this.envText = svg("text", { x: dx + 24, y: dy + 22, fill: C.ink2, "font-size": 11, "font-weight": 500, "font-family": "Roboto, sans-serif" });
        r.append(this.envText);
      }
    }

    // beam (blind zone is drawn later, over the tank)
    this.beam = svg("polygon", { fill: C.accent, "fill-opacity": 0.05 });
    r.append(this.beam);

    // tank body
    r.append(svg("polygon", { points: interior, fill: C.white }));
    this.liquidBack = svg("path", { fill: C.liquidDeep, "clip-path": `url(#${this.id}-clip)` });
    this.liquid = svg("path", { fill: C.liquid, "clip-path": `url(#${this.id}-clip)` });
    this.surface = svg("path", { fill: "none", stroke: C.accent, "stroke-width": 2, "clip-path": `url(#${this.id}-clip)` });
    r.append(this.liquidBack, this.liquid, this.surface);

    // blind zone (hatched): the sensor cannot measure closer than this
    if (this.blindD) {
      const by1 = this.y(this.blindD);
      const spread = (by1 - this.y0) * 0.22 + 12;
      r.append(svg("polygon", {
        points: `${cx - 10},${this.y0} ${cx + 10},${this.y0} ${cx + spread},${by1} ${cx - spread},${by1}`,
        fill: `url(#${this.id}-hatch)`,
      }));
      if (!compact) {
        const inside = this.blindD > this.rimD;  // reaches into the tank: label it beside the sensor
        r.append(svg("text", inside
          ? { x: cx - 34, y: this.y0 + 12, "text-anchor": "end", fill: C.ink3, "font-size": 11, "font-family": "Roboto, sans-serif" }
          : { x: cx + spread + 8, y: (this.y0 + by1) / 2 + 4, fill: C.ink3, "font-size": 11, "font-family": "Roboto, sans-serif" },
          `Blind zone ${num(this.blindD, 0)} cm`));
      }
    }

    // full mark
    const fullY = this.y(this.dMin);
    r.append(svg("line", { x1: cx - this.hw(this.dMin) + 1, x2: cx + this.hw(this.dMin) - 1, y1: fullY, y2: fullY, stroke: C.ink3, "stroke-opacity": 0.35, "stroke-width": 1 }));

    // walls
    const wall = (pts) => `M${pts.map((p) => p.join(",")).join(" L")}`;
    r.append(svg("path", {
      d: `${wall(left)} L${right[right.length - 1].join(",")} ${wall(right.slice().reverse()).replace("M", "L")}`,
      fill: "none", stroke: C.ink, "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round",
    }));
    // rim lips
    r.append(svg("path", {
      d: `M${left[0][0] - 8},${rimY} H${left[0][0]} M${right[0][0]},${rimY} H${right[0][0] + 8}`,
      stroke: C.ink, "stroke-width": 2, "stroke-linecap": "round",
    }));

    // graduations at the calibrated reference volumes
    const grads = svg("g", { "font-family": "Roboto, sans-serif", "font-size": compact ? 10 : 11, fill: C.ink3 });
    for (const p of this.fitted) {
      const gy = this.y(p.distance_cm);
      const wx = cx + this.hw(p.distance_cm);
      grads.append(svg("line", { x1: wx - 9, x2: wx, y1: gy, y2: gy, stroke: C.ink3, "stroke-width": 1 }));
      const v = p.volume_l;
      const dp = Math.abs(v - Math.round(v)) < 1e-9 ? 0 : Math.abs(v * 10 - Math.round(v * 10)) < 1e-9 ? 1 : 2;
      grads.append(svg("text", { x: wx + 7, y: gy + 3.5 }, `${num(v, dp)} L`));
    }
    r.append(grads);

    // calibrated range bracket
    const bx = cx - maxHw - (compact ? 20 : 26);
    const yTop = this.y(this.dMin), yBot = this.y(this.dMax);
    r.append(svg("path", {
      d: `M${bx + 4},${yTop} H${bx} V${yBot} H${bx + 4}`, fill: "none", stroke: C.ink3, "stroke-width": 1,
    }));
    r.append(svg("text", {
      x: bx - 7, y: (yTop + yBot) / 2, fill: C.ink3, "font-size": compact ? 10 : 11, "font-family": "Roboto, sans-serif",
      "text-anchor": "middle", transform: `rotate(-90 ${bx - 7} ${(yTop + yBot) / 2})`,
    }, "Calibrated range"));

    // outlet, valve, drips and the graduated collecting vessel
    if (!compact) {
      const py = floorY - 12;
      const px0 = cx + this.hw(this.floorD - 12 / this.s);
      const spoutX = px0 + 92;
      r.append(svg("path", { d: `M${px0},${py} H${spoutX} V${py + 14}`, fill: "none", stroke: C.ink, "stroke-width": 5, "stroke-linejoin": "round" }));
      r.append(svg("path", { d: `M${px0},${py} H${spoutX} V${py + 14}`, fill: "none", stroke: C.white, "stroke-width": 2, "stroke-linejoin": "round" }));
      this.valveX = px0 + 40; this.valveY = py;
      this.valveRing = svg("circle", { cx: this.valveX, cy: py, r: 14, fill: "none", stroke: C.critical, "stroke-width": 1.5, opacity: 0 });
      this.valve = svg("g", {},
        svg("circle", { cx: this.valveX, cy: py, r: 8, fill: C.white, stroke: C.ink, "stroke-width": 2 }),
      );
      this.handle = svg("rect", { x: this.valveX - 2, y: py - 20, width: 4, height: 13, rx: 2, fill: C.ink });
      r.append(this.valveRing, this.valve, this.handle);
      this.spout = { x: spoutX, y: py + 16 };
      // beaker
      const bw = 64, bh = 44, bxl = spoutX - bw / 2, byt = py + 30;
      this.beaker = { x: bxl, y: byt, w: bw, h: bh };
      this.beakerFill = svg("rect", { x: bxl + 2, width: bw - 4, fill: C.liquid, rx: 2 });
      r.append(this.beakerFill);
      const bk = svg("g", { fill: "none", stroke: C.ink3, "stroke-width": 1.5, "stroke-linejoin": "round" },
        svg("path", { d: `M${bxl - 4},${byt} H${bxl} V${byt + bh - 4} q0,4 4,4 H${bxl + bw - 4} q4,0 4,-4 V${byt}` }),
      );
      for (let i = 1; i < 5; i++) {
        const gy = byt + bh - (bh * i) / 5;
        bk.append(svg("line", { x1: bxl, x2: bxl + (i % 2 ? 7 : 12), y1: gy, y2: gy, "stroke-width": 1 }));
      }
      r.append(bk);
      this.beakerLabel = svg("text", { x: bxl + bw / 2, y: byt + bh + 15, "text-anchor": "middle", fill: C.ink3, "font-size": 11, "font-family": "Roboto, sans-serif" }, "Outflow");
      r.append(this.beakerLabel);
      this.dripLayer = svg("g", {});
      r.append(this.dripLayer);
    }

    if (this.board === "UNO") {
      // HC-SR04: a blue board with two transducers facing the water
      const k = compact ? 0.8 : 1;
      r.append(svg("g", {},
        svg("rect", { x: cx - 26 * k, y: this.y0 - 22 * k, width: 52 * k, height: 9 * k, rx: 2, fill: "#1f5fa8" }),
        svg("rect", { x: cx - 22 * k, y: this.y0 - 13 * k, width: 17 * k, height: 13 * k, rx: 3, fill: "#c9cfd4", stroke: C.ink3, "stroke-width": 1 }),
        svg("rect", { x: cx + 5 * k, y: this.y0 - 13 * k, width: 17 * k, height: 13 * k, rx: 3, fill: "#c9cfd4", stroke: C.ink3, "stroke-width": 1 }),
      ));
      if (!compact) {
        r.append(svg("text", { x: cx + 32, y: this.y0 - 10, fill: C.ink3, "font-size": 10, "font-family": "Roboto, sans-serif" }, "HC-SR04"));
      }
    } else {
      // JSN-SR04T-class waterproof probe
      r.append(svg("g", {},
        svg("rect", { x: cx - 12, y: this.y0 - 26, width: 24, height: 26, rx: 5, fill: C.ink }),
        svg("rect", { x: cx - 16, y: this.y0 - 30, width: 32, height: 7, rx: 3, fill: C.ink }),
        svg("ellipse", { cx, cy: this.y0, rx: 12, ry: 2.5, fill: "#3a4148" }),
      ));
    }

    // resistive water-level sensor standing on the floor (Uno rig, A0)
    if (this.probeLen) {
      const px = cx - this.hw(this.floorD) + (compact ? 8 : 12), pw = compact ? 9 : 12;
      const pTop = this.y(this.floorD - this.probeLen);
      const g = svg("g", {},
        svg("rect", { x: px, y: pTop, width: pw, height: this.floorY - pTop - 1, rx: 1.5, fill: "#2f3a40" }),
      );
      for (let i = 0; i < 4; i++) {
        const tx = px + 2 + i * (pw - 4) / 3;
        g.append(svg("line", { x1: tx, x2: tx, y1: pTop + 3, y2: this.floorY - 4, stroke: "#d4a35f", "stroke-width": 1 }));
      }
      r.append(g);
      if (!compact) {
        this.probeText = svg("text", { x: px + pw + 6, y: pTop + 9, fill: C.ink2, "font-size": 10, "font-weight": 500, "font-family": "Roboto, sans-serif" });
        r.append(this.probeText);
      }
    }
    this.pingLayer = svg("g", { "clip-path": null });
    r.append(this.pingLayer);

    // distance dimension (sensor face → surface)
    const dx = cx - (compact ? 34 : 44);
    this.dimX = dx;
    this.dim = svg("g", {},
      svg("line", { class: "dim-line", x1: dx, x2: dx, stroke: C.ink2, "stroke-width": 1 }),
      svg("path", { class: "dim-a1", fill: C.ink2 }),
      svg("path", { class: "dim-a2", fill: C.ink2 }),
    );
    this.dimChip = svg("g", {},
      svg("rect", { height: 22, rx: 6, fill: C.white, stroke: C.line, "stroke-width": 1 }),
      svg("text", { "font-size": 12, "font-weight": 500, fill: C.ink, "font-family": "Roboto, sans-serif", "text-anchor": "middle" }),
    );
    r.append(this.dim, this.dimChip);

    // percentage label + empty-state text
    this.pct = svg("text", { x: cx, "text-anchor": "middle", fill: C.accent, "font-family": "'Google Sans', Roboto, sans-serif", "font-size": compact ? 18 : 24, "font-weight": 500 });
    this.note = svg("text", { x: cx, y: (rimY + floorY) / 2, "text-anchor": "middle", fill: C.ink3, "font-size": 13, "font-family": "Roboto, sans-serif" });
    r.append(this.pct, this.note);

    // hover readout
    if (this.opts.interactive) {
      this.hover = svg("g", { opacity: 0, "pointer-events": "none" },
        svg("line", { x1: cx - maxHw - 6, x2: cx + maxHw + 6, stroke: C.ink, "stroke-width": 1, "stroke-opacity": 0.45 }),
        svg("rect", { height: 24, rx: 7, fill: C.ink }),
        svg("text", { "font-size": 12, "font-weight": 500, fill: C.white, "font-family": "Roboto, sans-serif", "text-anchor": "middle" }),
      );
      r.append(this.hover);
      const hit = svg("rect", { x: cx - maxHw - 6, y: this.y0, width: 2 * maxHw + 12, height: floorY - this.y0, fill: "transparent", style: "cursor: crosshair" });
      hit.addEventListener("pointermove", (e) => this.onHover(e));
      hit.addEventListener("pointerdown", (e) => this.onHover(e));
      hit.addEventListener("pointerleave", () => this.hideReadout());
      r.append(hit);
    }
    this.render(true);
  }

  // ---------------------------------------------------------------- state
  set(next) {
    if (this.live) { Object.assign(this.live, next); return; }  // replaying: keep the live state aside
    Object.assign(this.state, next);
    this.render(false);
  }

  // Show a past (or projected) level, driven by the volume chart's crosshair, without
  // losing the live state; endPreview() returns to it.
  preview(p) {
    if (!this.live) this.live = { ...this.state };
    this.state = { ...this.live, ...p, mode: "replay", alert: false, rate: 0 };
    this.render(false);
  }

  endPreview() {
    if (!this.live) return;
    this.state = this.live;
    this.live = null;
    this.render(false);
  }

  // Inverse of volumeAt: the distance at which the calibration gives volume v.
  distanceAt(v) {
    const f = this.fitted;
    if (v >= f[0].volume_l) return f[0].distance_cm;
    for (let i = 1; i < f.length; i++) {
      const a = f[i - 1], b = f[i];
      if (v >= b.volume_l) return a.distance_cm + ((b.distance_cm - a.distance_cm) * (a.volume_l - v)) / (a.volume_l - b.volume_l);
    }
    return f[f.length - 1].distance_cm;
  }

  ping(ok = true) {
    if (reducedMotion) return;
    this.pings.push({ t0: performance.now(), ok });
    if (this.wifi) {
      this.wifi.setAttribute("opacity", 1);
      this.wifiT = performance.now();
    }
  }

  surfaceY() {
    const d = this.state.distance;
    if (d === null || d === undefined) return null;
    return this.y(Math.min(Math.max(d, this.rimD), this.floorD));
  }

  render(initial) {
    const st = this.state;
    const target = this.surfaceY();
    if (initial || this.level === null || reducedMotion) this.level = target;
    this.target = target;
    const live = st.mode === "live" || st.mode === "alert";
    const dim = st.mode === "stale" || st.mode === "closed";
    this.liquid.setAttribute("fill", dim ? C.fill3 : C.liquid);
    this.liquidBack.setAttribute("fill", dim ? C.fill2 : C.liquidDeep);
    this.surface.setAttribute("stroke", dim ? C.ink3 : C.accent);
    if (this.led) {
      this.led.setAttribute("fill", !live ? C.ink3 : st.quality && st.quality !== "valid" ? C.warning : "#3fd0c9");
    }
    const show = target !== null;
    for (const n of [this.liquid, this.liquidBack, this.surface, this.dim, this.dimChip, this.pct]) n.style.display = show ? "" : "none";
    this.note.textContent = st.mode === "no_data" ? "Waiting for the first reading" : show ? "" : "No valid level yet";
    if (this.valve) {
      const flowing = live && st.rate > 0.05;
      this.handle.setAttribute("transform", flowing ? `rotate(90 ${this.valveX} ${this.valveY})` : "");
      this.handle.setAttribute("fill", st.alert ? C.critical : C.ink);
      this.valveRing.setAttribute("opacity", st.alert ? 1 : 0);
      const frac = Math.max(0, Math.min(1, (st.collected || 0) / this.beakerCap));
      const h = (this.beaker.h - 4) * frac;
      this.beakerFill.setAttribute("y", this.beaker.y + this.beaker.h - 2 - h);
      this.beakerFill.setAttribute("height", Math.max(0, h));
      this.beakerLabel.textContent = st.collected > 0 ? `Outflow ${num(st.collected, this.vd)} L` : "Outflow";
    }
    this.root.setAttribute("aria-label", show
      ? `Tank illustration: liquid surface ${num(st.distance, 1)} cm below the sensor, about ${num(st.volume, this.vd)} litres.`
      : "Tank illustration: no valid level reading yet.");
    if (this.envText) {
      const parts = [];
      if (st.temperature !== null && st.temperature !== undefined) parts.push(`${num(st.temperature, 1)} \u00b0C`);
      if (st.humidity !== null && st.humidity !== undefined) parts.push(`${num(st.humidity, 0)} %RH`);
      this.envText.textContent = parts.join("  ");
    }
    if (this.probeText) this.probeText.textContent = st.waterRaw === null || st.waterRaw === undefined ? "" : `A0 ${st.waterRaw}`;
    this.drawLevel();
  }

  drawLevel() {
    const ys = this.level;
    if (ys === null || ys === undefined) return;
    const { cx } = this;
    const maxHw = Math.max(this.hw(this.rimD), this.hw(this.floorD)) + 4;
    const x0 = cx - maxHw, x1 = cx + maxHw;
    const amp = this.state.mode === "live" || this.state.mode === "alert" ? 2.2 : 0;
    const wave = (phase, a, k) => {
      let d = "";
      for (let x = x0; x <= x1 + 0.1; x += 6) {
        const yy = ys + a * Math.sin(x * k + phase);
        d += `${d ? "L" : "M"}${x.toFixed(1)},${yy.toFixed(2)}`;
      }
      return d;
    };
    const front = wave(this.phase, amp, 0.045);
    const back = wave(this.phase * 0.8 + 2, amp * 1.25, 0.038);
    const bottom = `L${x1},${this.floorY + 4} L${x0},${this.floorY + 4} Z`;
    this.liquid.setAttribute("d", front + bottom);
    this.liquidBack.setAttribute("d", back.replace(/,(\-?[\d.]+)/g, (m, y) => `,${(+y - 3).toFixed(2)}`) + bottom);
    this.surface.setAttribute("d", front);

    // beam from sensor face to surface
    const spread = (ys - this.y0) * 0.16 + 10;
    this.beam.setAttribute("points", `${cx - 9},${this.y0} ${cx + 9},${this.y0} ${cx + spread},${ys} ${cx - spread},${ys}`);

    // dimension line + chip
    const dl = this.dim.querySelector(".dim-line");
    dl.setAttribute("y1", this.y0 + 4); dl.setAttribute("y2", ys - 4);
    const ax = this.dimX;
    this.dim.querySelector(".dim-a1").setAttribute("d", `M${ax},${this.y0 + 1} l-3.5,6 h7 z`);
    this.dim.querySelector(".dim-a2").setAttribute("d", `M${ax},${ys - 1} l-3.5,-6 h7 z`);
    const chipText = this.dimChip.querySelector("text");
    chipText.textContent = `${num(this.state.distance, 1)} cm`;
    const w = 58;
    const midY = Math.max(this.y0 + 26, Math.min((this.y0 + ys) / 2, ys - 18));
    const rect = this.dimChip.querySelector("rect");
    rect.setAttribute("x", ax - w / 2); rect.setAttribute("y", midY - 11); rect.setAttribute("width", w);
    chipText.setAttribute("x", ax); chipText.setAttribute("y", midY + 4);

    // percentage inside the liquid when there is room
    const cap = this.cal.capacity_l;
    const v = this.state.volume;
    const room = this.floorY - ys;
    this.pct.textContent = v !== null && v !== undefined && room > 44 ? `${Math.round((100 * v) / cap)}%` : "";
    this.pct.setAttribute("y", ys + Math.min(room / 2 + 8, 52));
  }

  onHover(e) {
    const pt = this.root.createSVGPoint();
    pt.x = e.clientX; pt.y = e.clientY;
    const p = pt.matrixTransform(this.root.getScreenCTM().inverse());
    this.showReadout(this.dAt(p.y));
  }

  // Horizontal guide at a distance with its volume; also driven by the calibration chart.
  showReadout(d) {
    if (!this.hover) return;
    if (d === null || d < this.rimD || d > this.floorD) { this.hideReadout(); return; }
    const y = this.y(d);
    const v = this.volumeAt(d);
    const label = v === null ? `${num(d, 1)} cm · outside calibrated range` : `${num(v, this.vd)} L at ${num(d, 1)} cm`;
    const [line, rect, text] = this.hover.children;
    line.setAttribute("y1", y); line.setAttribute("y2", y);
    const w = label.length * 6.4 + 18;
    const x = Math.min(Math.max(this.cx, w / 2 + 4), this.W - w / 2 - 4);
    rect.setAttribute("x", x - w / 2); rect.setAttribute("width", w); rect.setAttribute("y", y - 32);
    text.setAttribute("x", x); text.setAttribute("y", y - 16);
    text.textContent = label;
    this.hover.setAttribute("opacity", 1);
  }

  hideReadout() { this.hover?.setAttribute("opacity", 0); }

  // ---------------------------------------------------------------- animation
  loop(now) {
    const dt = Math.min(64, now - this.last) / 1000;
    this.last = now;
    const st = this.state;
    const live = st.mode === "live" || st.mode === "alert";
    if (this.target !== null && this.target !== undefined && this.level !== null) {
      this.level += (this.target - this.level) * Math.min(1, dt * 4);
    }
    if (!reducedMotion && live) this.phase += dt * 1.6;
    if (this.level !== null) this.drawLevel();
    this.animatePings(now);
    this.animateDrips(now, dt, live);
    if (this.wifi && this.wifiT && now - this.wifiT > 220) { this.wifi.setAttribute("opacity", 0.18); this.wifiT = null; }
    this.raf = requestAnimationFrame(this.loop);
  }

  animatePings(now) {
    const layer = this.pingLayer;
    layer.replaceChildren();
    const ys = this.level ?? this.y(this.floorD);
    const travel = ys - this.y0;
    this.pings = this.pings.filter((p) => now - p.t0 < 900);
    for (const p of this.pings) {
      const t = (now - p.t0) / 900;
      for (let i = 0; i < 3; i++) {
        const ti = t - i * 0.06;
        if (ti <= 0) continue;
        let y, op;
        if (ti < 0.5) { y = this.y0 + travel * (ti / 0.5); op = 0.75 - ti; }
        else { if (!p.ok) continue; y = ys - travel * ((ti - 0.5) / 0.5); op = (1 - ti) * 0.6; }
        if (!p.ok && ti > 0.35) op *= Math.max(0, 1 - (ti - 0.35) * 6);
        const w = (y - this.y0) * 0.16 + 9;
        layer.append(svg("path", {
          d: `M${this.cx - w},${y - 3} Q${this.cx},${y + 4} ${this.cx + w},${y - 3}`,
          fill: "none", stroke: p.ok ? C.accent : C.warning, "stroke-width": 1.6, "stroke-linecap": "round", opacity: Math.max(0, op),
        }));
      }
    }
  }

  animateDrips(now, dt, live) {
    if (!this.dripLayer) return;
    const rate = live ? Math.max(0, this.state.rate || 0) : 0;
    if (!reducedMotion && rate > 0.05) {
      this.dripCarry += dt * Math.min(7, 0.6 + rate * 1.6);
      while (this.dripCarry >= 1) { this.dripCarry -= 1; this.drips.push({ t0: now }); }
    }
    const fall = this.beaker.y + this.beaker.h - 8 - this.spout.y;
    this.drips = this.drips.filter((d) => now - d.t0 < 520);
    this.dripLayer.replaceChildren(...this.drips.map((d) => {
      const t = (now - d.t0) / 520;
      return svg("ellipse", {
        cx: this.spout.x, cy: this.spout.y + fall * t * t, rx: 2.6, ry: 3.4,
        fill: this.state.alert ? C.critical : C.accent, opacity: t > 0.85 ? (1 - t) / 0.15 : 1,
      });
    }));
  }

  destroy() { cancelAnimationFrame(this.raf); }
}
