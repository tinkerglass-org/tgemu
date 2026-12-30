// SPDX-License-Identifier: AGPL-3.0-or-later
import { color, fit } from "./canvas.js";

const METRES = 111195;

function bounds(points) {
  const xs = points.map((p) => p[0]),
    ys = points.map((p) => p[1]);
  return [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
}

function arrow(g, [x, y], yaw, fill) {
  g.save();
  g.translate(x, y);
  g.rotate(yaw);
  g.beginPath();
  g.moveTo(0, -13);
  g.lineTo(9, 10);
  g.lineTo(0, 5);
  g.lineTo(-9, 10);
  g.closePath();
  g.strokeStyle = color.raised;
  g.lineWidth = 2;
  g.fillStyle = fill;
  g.fill();
  g.stroke();
  g.restore();
}

function home(g, [x, y], stroke) {
  g.strokeStyle = stroke;
  g.lineWidth = 2;
  g.beginPath();
  g.moveTo(x - 9, y);
  g.lineTo(x, y - 8);
  g.lineTo(x + 9, y);
  g.moveTo(x - 6, y - 2);
  g.lineTo(x - 6, y + 8);
  g.lineTo(x + 6, y + 8);
  g.lineTo(x + 6, y - 2);
  g.stroke();
}

// Metres east and north of home. The view only ever grows, so it does not breathe with the flight.
let seen = [-60, 60, -60, 60];

export function drawMap(canvas, { path, runs, state: { truth } }) {
  const { g, w, h } = fit(canvas);
  if (!truth) return;
  const [lat0, lon0] = truth.home,
    east = METRES * Math.cos((lat0 * Math.PI) / 180);
  const flat = (lat, lon) => [(lon - lon0) * east, (lat - lat0) * METRES];
  const points = path.map((p) => flat(p[1], p[2])),
    other = (runs?.[1]?.path ?? []).map((p) => flat(p[1], p[2]));
  const now = bounds([...points, ...other, flat(truth.lat, truth.lon)]);
  seen = seen.map((v, i) => (i % 2 ? Math.max(v, now[i]) : Math.min(v, now[i])));
  const edge = 22,
    scale = Math.min((w - 2 * edge) / (seen[1] - seen[0]), (h - 2 * edge) / (seen[3] - seen[2]));
  const at = ([x, y]) => [w / 2 + (x - (seen[0] + seen[1]) / 2) * scale, h / 2 - (y - (seen[2] + seen[3]) / 2) * scale];
  g.lineJoin = "round";
  for (const [way, stroke] of [
    [other, color.second],
    [points, color.quiet],
  ]) {
    g.strokeStyle = stroke;
    g.lineWidth = 2.5;
    g.beginPath();
    for (const point of way) g.lineTo(...at(point));
    g.stroke();
  }
  home(g, at([0, 0]), color.text);
  scaleBar(g, w, h, scale);
  arrow(g, at(flat(truth.lat, truth.lon)), truth.yaw, color.text);
}

function scaleBar(g, w, h, scale) {
  const metres = [10, 20, 50, 100, 200, 500, 1000].find((m) => m * scale > 50) ?? 2000;
  g.fillStyle = g.strokeStyle = color.quiet;
  g.lineWidth = 2;
  g.beginPath();
  g.moveTo(w - 18 - metres * scale, h - 16);
  g.lineTo(w - 18, h - 16);
  g.stroke();
  g.font = "12px B612";
  g.textAlign = "right";
  g.fillText(`${metres} m`, w - 18, h - 23);
}
