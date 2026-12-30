// SPDX-License-Identifier: AGPL-3.0-or-later
import { drawLanes, span } from "./lanes.js";
import { drawMap } from "./map.js";
import { drawPicture, follow, latest, stored as storedPicture, watch } from "./picture.js";
import * as runs from "./runs.js";
import * as stored from "./stored.js";
import { clock, drawTimeline } from "./timeline.js";
import { tap } from "./touch.js";

const DEVICES = { drone: ["drone", "receiver", "flight", "camera"], radio: ["radio", "module", "board"], goggles: ["goggles"] };
const LINKS = { uart: "Serial", air: "ELRS", bay: "Module bay", usb: "USB", wifi: "Wi-Fi" };
const KINDS = { real: "real software", recorded: "recorded" };
const KEEP = 25,
  PATH = 90;
const view = { config: null, state: null, frames: [], path: [], story: [], offset: 0, runs: null };
const $ = (selector) => document.querySelector(selector);
const icon = (name) => `<svg aria-hidden="true"><use href="icons.svg#${name}"/></svg>`;
const now = () => (view.runs ? stored.play.t : performance.now() / 1000 - view.offset);

async function control(line) {
  const answer = await fetch("/control", { method: "POST", body: JSON.stringify(line) });
  if (answer.status === 410) ended();
}

function ended() {
  document.body.classList.add("stored");
  verdict("The run has ended", "cut");
}

function verdict(text, state = "") {
  const h1 = $("#verdict");
  if (h1.textContent !== text) h1.textContent = text;
  h1.className = state;
}

const names = () => Object.fromEntries(Object.entries(view.config.parts).map(([place, part]) => [place, part.name]));

function partBox(place) {
  const { name, kind } = view.config.parts[place];
  return `<li data-part="${place}"><button title="Power" aria-label="${name}: power" aria-pressed="true">${icon("power")}</button><b>${name}</b><span>${KINDS[kind] ?? kind}</span></li>`;
}

function build() {
  const { parts, hops } = view.config,
    stopped = Boolean(view.runs);
  document.title = `tgemu ${view.config.scenario}`;
  $("#about").textContent = view.config.about;
  document.body.classList.toggle("stored", stopped);
  const screens = {
    drone: Boolean(parts.camera),
    radio: parts.radio.word === "edgetx" && !stopped,
    goggles: parts.goggles.word === "platform" && !stopped,
  };
  for (const [device, places] of Object.entries(DEVICES)) {
    const box = $(`[data-device=${device}]`);
    box.classList.toggle("blank", !screens[device]);
    box.querySelector(".parts").innerHTML = places
      .filter((place) => place in parts)
      .map(partBox)
      .join("");
    const img = box.querySelector("img");
    if (img && screens[device] && !img.getAttribute("src")) img.src = `/${device}`;
  }
  $("#links").innerHTML = hops
    .map(
      (hop) =>
        `<li data-link="${hop}"><b>${LINKS[hop]}</b><span class="rate"></span><button title="Cut" aria-label="Cut ${LINKS[hop]}" aria-pressed="false">${icon("cut")}</button></li>`,
    )
    .join("");
  $("#gaps").innerHTML = hops.map(() => "<li></li>").join("");
  for (const box of document.querySelectorAll("[data-part]")) {
    const button = box.querySelector("button");
    button.disabled = stopped;
    button.onclick = () => control({ part: box.dataset.part, on: box.dataset.state === "off" });
  }
  if (!stopped)
    for (const box of document.querySelectorAll("[data-link]"))
      box.querySelector("button").onclick = () => control({ hop: box.dataset.link, on: !view.state.wires[box.dataset.link].on });
  buildControls();
  const analog = parts.camera?.word === "analog" && !stopped;
  $("#which").hidden = !analog;
  if (analog && !following) choose("/analog");
  $("#which").onclick = (e) => e.target.dataset.from && choose(e.target.dataset.from);
  if (parts.camera && !following && !stopped) following = follow();
}

function choose(from) {
  watch(from);
  for (const b of document.querySelectorAll("#which button")) b.setAttribute("aria-pressed", b.dataset.from === from);
}
let following = null;

// Distances grow by steps of the same factor
const metres = (step) => Math.round(5 * 10 ** (step / 40));
const CONTROLS = {
  armed: { text: "Armed" },
  fix: { text: "GPS fix" },
  ratio: { text: "Telem Ratio", options: ["1:32", "1:16", "1:8", "1:4", "1:2"] },
  distance: { text: "Distance", max: 120, to: metres, from: (m) => Math.round(40 * Math.log10(m / 5)), unit: " m" },
  obstacle: { text: "In the way", max: 60, unit: " dB" },
  vtx: { text: "Video power", options: ["25 mW", "200 mW", "800 mW"] },
  vtx_on: { text: "Video on" },
  antennas: { text: "Antennas", options: ["Best one", "Two", "All four"] },
  weak_recovery: { text: "Weak recovery" },
};

function controlBox(name) {
  const c = CONTROLS[name];
  if (c.options)
    return `<fieldset data-set="${name}"><legend>${c.text}</legend><div class="choice">${c.options.map((o) => `<button>${o}</button>`).join("")}</div></fieldset>`;
  if (c.max) return `<label data-set="${name}"><span>${c.text}</span><input type="range" min="0" max="${c.max}"><output></output></label>`;
  return `<label data-set="${name}"><span>${c.text}</span><input type="checkbox" role="switch"></label>`;
}

function buildControls() {
  const names = Object.values(view.config.parts)
    .flatMap((part) => part.controls)
    .filter((name) => name in CONTROLS);
  $("#controls").innerHTML =
    names.map(controlBox).join("") +
    `<label data-hop="wifi"><span>Wi-Fi loss</span><input type="range" min="0" max="90" step="5"><output></output></label>`;
  for (const box of document.querySelectorAll("[data-set]")) {
    const name = box.dataset.set,
      c = CONTROLS[name];
    const send = (value) => control({ set: { [name]: value } });
    if (c.options) box.onclick = (e) => e.target.matches("button") && send(e.target.textContent);
    else if (c.max) box.querySelector("input").oninput = (e) => later(name, () => send((c.to ?? Number)(+e.target.value)));
    else box.querySelector("input").onchange = (e) => send(e.target.checked);
  }
  $("[data-hop=wifi] input").oninput = (e) => later("wifi", () => control({ hop: "wifi", loss: e.target.value / 100 }));
}

// A dragged slider sends ten times a second, and is not moved by the answer meanwhile
const waiting = {},
  touched = {};
function later(name, send) {
  touched[name] = performance.now();
  waiting[name] ??= setTimeout(() => {
    delete waiting[name];
    send();
  }, 100);
}

function showSlider(name, box, step, words) {
  const input = box.querySelector("input");
  if (performance.now() - (touched[name] ?? -1e9) > 1000) input.value = step;
  box.querySelector("output").textContent = words;
}

function showControls({ set, wires }) {
  for (const box of document.querySelectorAll("[data-set]")) {
    const name = box.dataset.set,
      c = CONTROLS[name],
      value = set[name];
    if (c.options) for (const b of box.querySelectorAll("button")) b.setAttribute("aria-pressed", b.textContent === value);
    else if (c.max) showSlider(name, box, (c.from ?? Number)(value), value + c.unit);
    else box.querySelector("input").checked = value;
  }
  showSlider("wifi", $("[data-hop=wifi]"), wires.wifi.loss * 100, `${Math.round(wires.wifi.loss * 100)} %`);
}

function showLink(box, w, state) {
  box.dataset.state = w.state;
  const air = w.rate === null;
  box.querySelector(".rate").textContent =
    w.state === "cut"
      ? "cut"
      : air
        ? state.link
          ? `${state.link.down} % heard`
          : ""
        : w.state === "idle"
          ? "nothing"
          : `${w.rate.toFixed(0)} /s`;
  const button = box.querySelector("button");
  if (button.getAttribute("aria-pressed") === String(!w.on)) return;
  button.setAttribute("aria-pressed", !w.on);
  button.innerHTML = icon(w.on ? "cut" : "mend");
  button.title = w.on ? "Cut" : "Mend";
}

// The page's title: what does not work, else what the drone does
function say({ wires, parts, trouble, truth }) {
  const called = names();
  for (const [place, p] of Object.entries(parts)) {
    if (p.state === "dead") return [`${called[place]} has crashed`, "cut"];
    if (p.state === "silent") return [`${called[place]} passes nothing on`, "cut"];
  }
  for (const [hop, w] of Object.entries(wires)) if (w.state === "cut") return [`${LINKS[hop]} is cut`, "cut"];
  const off = Object.keys(parts).filter((place) => parts[place].state === "off");
  if (off.length) return [`${off.map((place) => called[place]).join(" and ")} off`, "late"];
  if (trouble) return [trouble, "late"];
  if (!truth) return ["Starting", ""];
  const height = view.story.at(-1)?.[1] ?? 0,
    [lat, lon] = truth.home;
  const away = 111195 * Math.hypot(truth.lat - lat, (truth.lon - lon) * Math.cos((lat * Math.PI) / 180));
  if (truth.on_ground) return ["The drone is on the ground", ""];
  return [`The drone is ${Math.round(away)} m away, ${Math.round(height)} m up`, ""];
}

function showState() {
  const { state } = view;
  verdict(...say(state));
  for (const box of document.querySelectorAll("[data-part]")) {
    box.dataset.state = state.parts[box.dataset.part].state;
    box.querySelector("button").setAttribute("aria-pressed", box.dataset.state !== "off");
  }
  for (const box of document.querySelectorAll("[data-link]")) showLink(box, state.wires[box.dataset.link], state);
  showControls(state);
  const empty = $(".camera p");
  empty.hidden = Boolean(latest());
  if (view.runs) empty.textContent = view.runs[0].drawn ? "Drawing" : "This run kept no picture";
  $("#lanes h2").textContent = `Telemetry, last ${span()} s`;
  $("#clock").textContent = clock(now());
  if (view.runs) stored.show();
}

function took(news) {
  if (news.config) {
    Object.assign(view, { config: news.config, frames: [], path: [], story: [] });
    build();
  }
  view.offset = performance.now() / 1000 - news.now;
  for (const [name, keep] of [
    ["frames", KEEP],
    ["path", PATH],
    ["story", 1e9],
  ]) {
    view[name].push(...news[name]);
    while (view[name][0]?.[0] < news.now - keep) view[name].shift();
  }
  view.state = news.state;
}

// A stored run, at the moment its own clock says
let before = 0,
  showed = null;
function replay(at) {
  stored.tick(Math.min(0.2, (at - before) / 1000));
  before = at;
  if (stored.play.t !== showed) {
    if (showed !== null && Math.abs(stored.play.t - showed) > 0.3) shown = 0;
    const story = stored.between(view.runs[0].story, -1, stored.play.t);
    Object.assign(view, stored.moment(view.runs[0], stored.play.t), { story });
    showed = stored.play.t;
  }
  storedPicture(view.runs[0], stored.play.t, stored.play.on ? 8 : 0);
}

let shown = 0;
function draw(at) {
  requestAnimationFrame(draw);
  if (view.runs) replay(at);
  if (!view.state) return;
  if (at - shown > 250) {
    shown = at;
    showState();
    drawMap($("#map canvas"), view);
  }
  if (view.config.parts.camera) drawPicture($(".camera canvas"));
  const signal = latest()?.signal;
  $("#which output").textContent = signal ? `${signal.metres} m, ${Math.round(signal.cn)} dB over the noise` : "";
  drawLanes($("#lanes canvas"), $("#gaps"), view, now());
  drawTimeline(
    $("#strip canvas"),
    view.runs
      ? { runs: view.runs, marks: view.runs[0].marks, seconds: stored.play.seconds, at: stored.play.t }
      : { runs: [{ story: view.story, shift: 0 }], marks: [], seconds: now(), at: null },
  );
}

// What is not the same in two runs
function differs(run, other) {
  const own = run.config.set,
    set = Object.fromEntries(
      Object.keys({ ...own, ...other.config.set })
        .filter((k) => own[k] !== other.config.set[k])
        .map((k) => [k, own[k] ?? "as usual"]),
    );
  return runs.settings(set) || "the same settings";
}

function buildStored(loaded) {
  Object.assign(view, { runs: loaded, config: loaded[0].config }, stored.moment(loaded[0], stored.play.t));
  build();
  stored.build(loaded[0].marks);
  const [a, b] = loaded;
  $("#about").textContent = `${a.config.scenario}, ${runs.day(a.config.at)}`;
  if (!b) return;
  document.body.classList.add("two");
  $("#pair").hidden = false;
  $("#pair .a").textContent = `A ${differs(a, b)}`;
  $("#pair .b").textContent = `B ${differs(b, a)}`;
  $("#about").textContent += ` and ${runs.day(b.config.at)}`;
}

function live() {
  const events = new EventSource("/events");
  events.onmessage = (e) => took(JSON.parse(e.data));
  events.onerror = () => {
    if (view.config) ended();
  };
}

for (const b of document.querySelectorAll("[data-radio]")) tap(b, (down) => control({ set: { radio: ["key", +b.dataset.radio, +down] } }));
for (const b of document.querySelectorAll("[data-turn]")) b.onclick = () => control({ set: { radio: ["turn", +b.dataset.turn] } });
for (const b of document.querySelectorAll("[data-goggles]")) tap(b, (down) => control({ key: b.dataset.goggles, down }));
const lcd = $(".lcd img");
tap(lcd, (down, e) => {
  const at = lcd.getBoundingClientRect();
  const [x, y] = [((e.clientX - at.left) / at.width) * 480, ((e.clientY - at.top) / at.height) * 320].map(Math.round);
  control({ set: { radio: ["touch", x, y, +down] } });
});

runs.build();
if (stored.names.length) stored.load().then(buildStored, (error) => verdict(error.message, "cut"));
else live();
requestAnimationFrame(draw);
