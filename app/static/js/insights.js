// Insights: every session of one tank as a small multiple, how often the two detectors
// agree, and how fast alerts reached a screen. Read-only analytics (app/insights.py).

import { $, $$, svg } from "./core.js";
import { MiniVolume, LatencyStrip } from "./charts.js";

const P = JSON.parse($("#payload").textContent);

for (const node of $$(".mini-chart")) {
  const s = P.sessions[Number(node.dataset.index)];
  new MiniVolume(node, { capacity: P.capacity_l, height: 88 }).setData({ series: s.series, alerts: s.alerts });
}

const lat = $("#latency");
if (lat) new LatencyStrip(lat).setData(P.latency.points, P.latency);

// Two overlapping circles: Isolation Forest only, both, threshold only. The regions are
// labelled with their counts, so the figure never relies on colour alone.
function drawVenn(root, e) {
  if (!root) return;
  const cy = 84, r = 70, ax = 140, bx = 220;
  root.replaceChildren(
    svg("circle", { cx: ax, cy, r, fill: "#00939c", "fill-opacity": 0.1, stroke: "#00939c", "stroke-width": 2 }),
    svg("circle", { cx: bx, cy, r, fill: "#6250d6", "fill-opacity": 0.1, stroke: "#6250d6", "stroke-width": 2 }),
    svg("text", { class: "venn-n", x: ax - 36, y: cy + 10, "text-anchor": "middle" }, String(e.iforest)),
    svg("text", { class: "venn-n", x: (ax + bx) / 2, y: cy + 10, "text-anchor": "middle" }, String(e.both)),
    svg("text", { class: "venn-n", x: bx + 36, y: cy + 10, "text-anchor": "middle" }, String(e.threshold)),
    svg("text", { class: "venn-k", x: ax - 36, y: cy + 30, "text-anchor": "middle" }, "only"),
    svg("text", { class: "venn-k", x: (ax + bx) / 2, y: cy + 30, "text-anchor": "middle" }, "both"),
    svg("text", { class: "venn-k", x: bx + 36, y: cy + 30, "text-anchor": "middle" }, "only"),
    svg("text", { class: "venn-label", x: ax - 20, y: 178, "text-anchor": "middle" }, "Isolation Forest"),
    svg("text", { class: "venn-label", x: bx + 20, y: 178, "text-anchor": "middle" }, "Threshold baseline"),
  );
}
drawVenn($("#venn"), P.events);
