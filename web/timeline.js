// SPDX-License-Identifier: AGPL-3.0-or-later
import { color, fit } from "./canvas.js";

// The whole flight in one lane: the drone's height
const FOOT = 17;
export const clock = (t) => `${Math.floor(t / 60)}:${String(Math.floor(Math.max(0, t)) % 60).padStart(2, "0")}`;

function line(g, story, shift, xOf, base, scale, stroke) {
  g.strokeStyle = stroke;
  g.lineWidth = 1.8;
  g.beginPath();
  for (const [t, height] of story) g.lineTo(xOf(t + shift + 0.25), base - Math.max(0, height) * scale);
  g.stroke();
}

// `runs` are one or two { story, shift }, `marks` the moments, `seconds` the whole length, `at` the cursor or null
export function drawTimeline(canvas, { runs, marks, seconds, at }) {
  const { g, w, h } = fit(canvas),
    base = h - FOOT - 2;
  const xOf = (t) => (t / Math.max(seconds, 20)) * w;
  const most = Math.max(10, ...runs.flatMap((r) => r.story.map((b) => b[1]))),
    scale = (base - 10) / most;
  g.font = "12px B612";
  g.textAlign = "left";
  const rung = [5, 10, 20, 50, 100, 200, 500].find((m) => most / m < 3) ?? 1000;
  for (let height = rung; height <= most; height += rung) {
    g.globalAlpha = 0.5;
    g.fillStyle = color.rail;
    g.fillRect(0, base - height * scale, w, 1);
    g.globalAlpha = 1;
    g.fillStyle = color.quiet;
    g.fillText(`${height} m`, 6, base - height * scale + 13);
  }
  runs.forEach(({ story, shift }, i) => line(g, story, shift, xOf, base, scale, [color.text, color.second][i]));
  const step = [5, 10, 20, 30, 60, 120, 300].find((s) => xOf(s) > 70) ?? 600;
  g.textAlign = "center";
  g.fillStyle = color.quiet;
  for (let t = step; t < Math.max(seconds, 20) && xOf(t) < w - 16; t += step) g.fillText(clock(t), xOf(t), h - 4);
  for (const [t, what] of marks) {
    g.fillStyle = what === "cut" ? color.cut : color.text;
    g.beginPath();
    g.moveTo(xOf(t) - 4, 0);
    g.lineTo(xOf(t) + 4, 0);
    g.lineTo(xOf(t), 7);
    g.fill();
  }
  if (at === null) return;
  g.fillStyle = color.text;
  g.fillRect(Math.min(w - 2, Math.max(0, xOf(at) - 1)), 0, 2, h - FOOT);
}
