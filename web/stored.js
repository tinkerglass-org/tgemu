// SPDX-License-Identifier: AGPL-3.0-or-later
import { clock } from "./timeline.js";

// A stored run: all of it is here at once, and a clock of its own says which moment the page shows
const KEEP = 25,
  PATH = 90;
const asked = new URLSearchParams(location.search);
export const names = [asked.get("run"), asked.get("with")].filter(Boolean);
export const play = { t: 0, on: false, speed: 1, seconds: 0 };
const $ = (selector) => document.querySelector(selector);

async function fetched(name) {
  const answer = await fetch(`/stored?run=${encodeURIComponent(name)}`);
  if (!answer.ok) throw new Error(`${name} is not there`);
  return answer.json();
}

const armed = (run) => run.marks.find((m) => m[1] === "armed")?.[0] ?? 0;

export async function load() {
  const runs = await Promise.all(names.map(fetched));
  // Beside each other from the moment they are armed
  for (const run of runs) run.shift = armed(runs[0]) - armed(run);
  play.seconds = runs[0].seconds;
  play.t = Math.min(play.seconds, Number(asked.get("t")) || armed(runs[0]));
  return runs;
}

// The first item later than t, in a list sorted by time
export function after(list, t) {
  let low = 0,
    high = list.length;
  while (low < high) {
    const mid = (low + high) >> 1;
    if (list[mid][0] > t) high = mid;
    else low = mid + 1;
  }
  return low;
}
export const between = (list, from, to) => list.slice(after(list, from), after(list, to));

// What a live page would have at this moment
export function moment(run, t) {
  return {
    frames: between(run.frames, t - KEEP, t),
    path: between(run.path, t - PATH, t),
    state: run.states[Math.max(0, Math.min(run.states.length - 1, Math.floor(t / run.look)))],
  };
}

export function tick(seconds) {
  if (!play.on) return;
  play.t += seconds * play.speed;
  if (play.t < play.seconds) return;
  play.t = play.seconds;
  toggle(false);
}

export function toggle(on = !play.on) {
  if (on && play.t >= play.seconds) play.t = 0;
  play.on = on;
  const button = $("#play");
  button.innerHTML = `<svg aria-hidden="true"><use href="icons.svg#${on ? "pause" : "play"}"/></svg>`;
  button.setAttribute("aria-label", on ? "Pause" : "Play");
}

export function go(t) {
  play.t = Math.max(0, Math.min(play.seconds, t));
  address();
}

// The address names the moment, so that it can be sent on
let writing = 0;
function address() {
  clearTimeout(writing);
  writing = setTimeout(() => {
    asked.set("t", play.t.toFixed(1));
    history.replaceState(null, "", `?${asked}`);
  }, 300);
}

export function speed(value) {
  play.speed = value;
  for (const b of document.querySelectorAll("#speed button")) b.setAttribute("aria-pressed", Number(b.dataset.speed) === value);
}

function step(marks, way) {
  const next = way > 0 ? marks.find((m) => m[0] > play.t + 0.05) : marks.findLast((m) => m[0] < play.t - 0.05);
  if (next) go(next[0]);
}

const KEYS = {
  " ": () => toggle(),
  ArrowLeft: (e) => go(play.t - (e.shiftKey ? 0.04 : 1)),
  ArrowRight: (e) => go(play.t + (e.shiftKey ? 0.04 : 1)),
  Home: () => go(0),
  End: () => go(play.seconds),
  PageUp: (_, marks) => step(marks, -1),
  PageDown: (_, marks) => step(marks, 1),
};

// One button for each kind of moment; pressed again it goes to the next of its kind
function moments(marks) {
  const kinds = new Map();
  for (const [t, what, words] of marks) {
    const key = what === "cut" ? words : what;
    if (!kinds.has(key)) kinds.set(key, { what, words, times: [] });
    kinds.get(key).times.push(t);
  }
  const box = $("#moments");
  for (const { what, words, times } of kinds.values()) {
    const button = box.appendChild(document.createElement("button"));
    button.className = what;
    button.innerHTML = `${words} <small>${times.length > 1 ? `${times.length} times` : clock(times[0])}</small>`;
    button.onclick = () => go(times.find((t) => t > play.t + 0.05) ?? times[0]);
  }
}

export function build(marks) {
  const strip = $("#strip");
  toggle(false);
  speed(1);
  moments(marks);
  $("#play").onclick = () => toggle();
  for (const b of document.querySelectorAll("#speed button")) b.onclick = () => speed(Number(b.dataset.speed));
  strip.tabIndex = 0;
  strip.setAttribute("role", "slider");
  strip.setAttribute("aria-label", "Time in the flight");
  strip.setAttribute("aria-valuemin", 0);
  strip.setAttribute("aria-valuemax", Math.round(play.seconds));
  const drag = (e) => go(((e.clientX - strip.getBoundingClientRect().left) / strip.clientWidth) * Math.max(play.seconds, 20));
  strip.onpointerdown = (e) => {
    strip.setPointerCapture(e.pointerId);
    drag(e);
  };
  strip.onpointermove = (e) => strip.hasPointerCapture(e.pointerId) && drag(e);
  document.addEventListener("keydown", (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey || document.querySelector("#runs:popover-open")) return;
    if (e.key === " " && e.target.closest("button, a")) return;
    if (!KEYS[e.key]) return;
    e.preventDefault();
    KEYS[e.key](e, marks);
  });
}

export function show() {
  $("#strip").setAttribute("aria-valuenow", Math.round(play.t));
  $("#strip").setAttribute("aria-valuetext", clock(play.t));
}
