// SPDX-License-Identifier: AGPL-3.0-or-later
import { color, fit } from "./canvas.js";

// Seconds: a phone has room for fewer frames
export const span = () => (innerWidth < 600 ? 8 : 20);
const BOTTOM = 26;

function mark(g, x, y, half, type, drop) {
  if (drop && drop !== "nobody") {
    g.fillStyle = color.cut;
    g.fillRect(x - 1.5, y - half, 3, 2 * half);
    return;
  }
  if (type === "attitude") g.fillStyle = color.attitude;
  else if (type === "position") g.fillStyle = color.position;
  else g.fillStyle = color.other;
  if (type === "attitude") g.fillRect(x - 1.5, y - half, 3, half - 1);
  else if (type === "position") g.fillRect(x - 1.5, y + 1, 3, half - 1);
  else g.fillRect(x - 0.5, y - 3, 1, 6);
}

// What the module heard of the receiver's packets, in percent
function quality(g, frames, xOf, y, half, now) {
  g.fillStyle = color.other;
  g.globalAlpha = 0.55;
  const heard = frames.filter((f) => f[1] === "bay" && f[2] === "link" && !f[3]);
  heard.forEach((f, i) => {
    const until = Math.min(heard[i + 1]?.[0] ?? now, f[0] + 0.6),
      height = (2 * half * f[5]) / 100;
    g.fillRect(xOf(f[0]), y + half - height, xOf(until) - xOf(f[0]) + 0.5, height);
  });
  g.globalAlpha = 1;
}

function longestGap(frames, hop, now, SPAN) {
  const times = frames.filter((f) => f[1] === hop && f[2] === "attitude" && !f[3] && f[0] > now - SPAN).map((f) => f[0]);
  if (!times.length) return null;
  return Math.max(now - times.at(-1), ...times.slice(1).map((t, i) => t - times[i]));
}

let counted = 0;
export function drawLanes(canvas, gaps, view, now) {
  const SPAN = span();
  const { g, w, h } = fit(canvas),
    { hops, air_inside } = view.config;
  const left = w < 600 ? 140 : 226,
    right = w - 74,
    lane = (h - BOTTOM) / hops.length;
  const xOf = (t) => right - ((now - t) / SPAN) * (right - left);
  g.font = "12px B612";
  g.textAlign = "center";
  for (let s = 0; s <= SPAN; s += SPAN / (w < 600 ? 2 : 4)) {
    const x = xOf(now - s);
    g.fillStyle = color.rail;
    g.globalAlpha = 0.5;
    g.fillRect(x, 10, 1, h - BOTTOM - 10);
    g.globalAlpha = 1;
    g.fillStyle = color.quiet;
    g.fillText(s ? `${s} s` : "now", x, h - 9);
  }
  g.save();
  g.beginPath();
  g.rect(left, 0, right - left, h);
  g.clip();
  const half = Math.min(18, lane * 0.36),
    row = Object.fromEntries(hops.map((hop, i) => [hop, lane * (i + 0.5)]));
  if (air_inside) quality(g, view.frames, xOf, row.air, half, now);
  for (const f of view.frames) if (f[0] > now - SPAN) mark(g, xOf(f[0]), row[f[1]], half, f[2], f[3]);
  g.restore();
  if (performance.now() - counted < 500) return;
  counted = performance.now();
  hops.forEach((hop, i) => {
    const gap = longestGap(view.frames, hop, now, SPAN),
      inside = hop === "air" && air_inside;
    gaps.children[i].textContent = inside
      ? view.state.link
        ? `${view.state.link.down} %`
        : ""
      : gap === null
        ? ""
        : `${gap.toFixed(2)} s`;
    gaps.children[i].className = view.state.wires[hop].state;
  });
}
