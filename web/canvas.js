// SPDX-License-Identifier: AGPL-3.0-or-later
// A canvas as sharp as the screen, sized as the page lays it out. Returns its context and size in CSS pixels.
export function fit(canvas) {
  const { clientWidth: w, clientHeight: h } = canvas,
    scale = devicePixelRatio;
  if (canvas.width !== Math.round(w * scale) || canvas.height !== Math.round(h * scale))
    [canvas.width, canvas.height] = [Math.round(w * scale), Math.round(h * scale)];
  const g = canvas.getContext("2d");
  g.setTransform(scale, 0, 0, scale, 0, 0);
  g.clearRect(0, 0, w, h);
  return { g, w, h };
}

const style = getComputedStyle(document.documentElement);
export const color = Object.fromEntries(
  ["raised", "rail", "text", "quiet", "attitude", "position", "other", "cut", "late", "sure", "doubt", "second"].map((n) => [
    n,
    style.getPropertyValue(`--${n}`),
  ]),
);
