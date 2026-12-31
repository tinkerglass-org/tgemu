// SPDX-License-Identifier: AGPL-3.0-or-later
// The goggles' page: buttons to init's socket (goggles/init.py), state and log from goggles/page.py.
const $ = (what) => document.querySelector(what);
const tell = (ask) => fetch("/do", { method: "POST", body: JSON.stringify(ask) });
const MOOD = {
  off: "Off",
  stock: "On, without mods",
  installing: "Installing the mods",
  starting: "The mods are starting",
  running: "The mods run",
  healthy: "The mods run",
};
let state = {},
  lines = [];

// Presses go out in the order they were made, however long each request takes
let last = Promise.resolve();
const held = new Set();
function key(name, down) {
  if (down === held.has(name)) return;
  down ? held.add(name) : held.delete(name);
  document.querySelectorAll(`[data-key=${name}]`).forEach((b) => b.classList.toggle("down", down));
  last = last.then(() => tell({ key: name, down })).catch(() => {});
}
for (const b of document.querySelectorAll("[data-key]")) {
  b.addEventListener("pointerdown", (e) => {
    b.setPointerCapture(e.pointerId);
    key(b.dataset.key, true);
  });
  b.addEventListener("mousedown", (e) => e.preventDefault()); // the focus stays where Enter is OK
  b.addEventListener("click", (e) => {
    if (!e.detail) {
      key(b.dataset.key, true);
      setTimeout(() => key(b.dataset.key, false), 150);
    }
  });
  for (const end of ["pointerup", "pointercancel", "lostpointercapture"]) b.addEventListener(end, () => key(b.dataset.key, false));
}
const KEYS = { ArrowUp: "UP", ArrowDown: "DOWN", ArrowLeft: "LEFT", ArrowRight: "RIGHT", Enter: "OK", Escape: "BACK", Backspace: "BACK" };
addEventListener("keydown", (e) => {
  if (e.target.matches("input, a") || (e.key === "Enter" && e.target.matches("button")) || !KEYS[e.key]) return;
  e.preventDefault();
  key(KEYS[e.key], true);
});
addEventListener("keyup", (e) => KEYS[e.key] && key(KEYS[e.key], false));
addEventListener("blur", () => held.forEach((name) => key(name, false)));

$("#tap").onclick = () => tell({ key: "TAP" });
$("#on").onclick = () => tell({ power: state.mood === "off" ? "on" : "off" });
$("#cut").onclick = () => tell({ power: "cut" });
$("#boot").onchange = (e) => tell({ boot: e.target.checked });
for (const b of document.querySelectorAll("[data-tg]")) b.onclick = () => tell({ tg: b.dataset.tg });
const head = [...document.querySelectorAll("[data-head]")];
for (const h of head)
  h.oninput = () => {
    h.nextElementSibling.value = `${h.value}°`;
    tell({ head: head.map((x) => +x.value) });
  };
const flight = () => tell({ flight: `${+$("#drone").checked}${+$("#armed").checked}` });
$("#drone").onchange = flight;
$("#armed").onchange = (e) => {
  if (e.target.checked) $("#drone").checked = true;
  flight();
};
$("#worn").onchange = (e) => tell({ wear: e.target.checked });

function row(line) {
  const m = /^\S+T([\d:]+)\.\d+Z (\w) (\S+?)\[\d+\] (.*)$/.exec(line);
  const li = document.createElement("li");
  const [time, who, what] = m ? [m[1], m[3], m[4]] : ["", "", line];
  if (m) li.className = m[2];
  for (const [tag, text] of [
    ["time", time],
    ["b", who],
    ["span", what],
  ])
    li.append(Object.assign(document.createElement(tag), { textContent: text }));
  return li;
}
function log(fresh) {
  const list = $("#log ol"),
    wanted = $("#find").value.toLowerCase(),
    low = list.scrollTop + list.clientHeight > list.scrollHeight - 30;
  list.append(...fresh.filter((l) => l.toLowerCase().includes(wanted)).map(row));
  while (list.children.length > 600) list.firstChild.remove();
  if (low) list.scrollTop = list.scrollHeight;
}
$("#find").oninput = () => {
  $("#log ol").replaceChildren();
  log(lines);
};

let flown = "";
function show(s) {
  state = s;
  const off = s.mood === "off",
    busy = !!s.doing;
  document.querySelectorAll("[data-can]").forEach((e) => {
    e.hidden = !s.can.includes(e.dataset.can);
  });
  if (s.flight && s.flight !== flown) {
    flown = s.flight;
    $("#drone").checked = s.flight[0] === "1";
    $("#armed").checked = s.flight[1] === "1";
  }
  $("#mood").textContent = MOOD[s.mood];
  $("#mood").className = s.said ? "bad" : s.mood;
  $("#about").textContent =
    s.said || (busy ? `tg ${s.doing}` : off || !s.usb ? "" : s.usb.startsWith("tinkerglass") ? "USB: tinkerglass mode" : `USB: ${s.usb}`);
  $("#dark").hidden = !off;
  $("#on").textContent = off ? "Power on" : "Power off";
  $("#cut").disabled = off;
  document.querySelectorAll("[data-key], #tap").forEach((b) => {
    b.disabled = off;
  });
  document.querySelectorAll("[data-tg]").forEach((b) => {
    b.disabled = off || busy || !s.version || (b.dataset.tg === "rollback" && s.versions.length < 2);
  });
  $("#version").textContent = s.version ? `tinkerglass ${s.version}` : "No mods installed";
  $("#boot").checked = s.armed;
  $("#boot").disabled = off || busy || !s.version;
  const h = Object.fromEntries([...s.health.matchAll(/(\w+)=(-?\d+)/g)].map((m) => [m[1], m[2]]));
  const loaded = h.pid && !["off", "stock"].includes(s.mood) ? `${h.loaded} of ${h.expected} modules` : "";
  $("#health").textContent = [
    loaded,
    s.mood === "healthy" ? "health check passed" : s.mood === "running" ? "health check at 35 s" : "",
    s.versions.length > 1 ? `${s.versions.length} versions on it` : "",
  ]
    .filter(Boolean)
    .join(", ");
  $("#trouble").hidden = !s.crash;
  $("#trouble").textContent = s.crash;
  $("#mods").replaceChildren(
    ...s.mods.map(([id, version]) => {
      const li = Object.assign(document.createElement("li"), { textContent: id });
      li.append(Object.assign(document.createElement("small"), { textContent: version }));
      return li;
    }),
  );
}
function listen() {
  const events = new EventSource("/state");
  events.onmessage = (e) => {
    const s = JSON.parse(e.data);
    show(s);
    lines = lines.concat(s.log).slice(-600);
    log(s.log);
  };
  events.onerror = () => {
    $("#mood").textContent = "The run has ended";
    $("#mood").className = "off";
  };
}
$("#screen").src = "/screen";
listen();
