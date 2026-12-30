// SPDX-License-Identifier: AGPL-3.0-or-later
import { names } from "./stored.js";

// The last runs: open one, or lay it beside the one that is shown
const $ = (selector) => document.querySelector(selector);
const icon = (name) => `<svg aria-hidden="true"><use href="icons.svg#${name}"/></svg>`;
const text = (value) => {
  const box = document.createElement("i");
  box.textContent = value;
  return box.innerHTML;
};

export const day = (at) =>
  new Date(at * 1000).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const HIDDEN = new Set(["seed", "start", "arm_after", "yaw0_deg"]);
export const settings = (set) =>
  Object.entries(set)
    .filter(([k]) => !HIDDEN.has(k))
    .map(([k, v]) => `${k.replaceAll("_", " ")} ${v}`)
    .join(", ");

function row(run, shown) {
  const link = `?run=${encodeURIComponent(run.name)}`,
    own = names.includes(run.name);
  const beside =
    shown && !own
      ? `<a class="beside" href="?run=${encodeURIComponent(shown)}&with=${encodeURIComponent(run.name)}" title="Beside the one shown" aria-label="Beside the one shown: ${text(run.name)}">${icon("beside")}</a>`
      : "";
  return `<li${own ? ' aria-current="true"' : ""}><a href="${link}"><b>${text(run.scenario)}</b><time>${day(run.at)}</time><span>${text(settings(run.set))}</span>
    <em>${run.highest ? `${Math.round(run.highest)} m` : ""}</em><small>${run.seconds} s</small></a>${beside}</li>`;
}

export function build() {
  const list = $("#runs");
  list.addEventListener("toggle", async (e) => {
    if (e.newState !== "open") return;
    list.innerHTML = "<p>Reading the runs</p>";
    try {
      const { live, runs } = await (await fetch("/runs")).json();
      list.innerHTML = `<ul>${live && names.length ? '<li><a href="/"><b>Live</b></a></li>' : ""}${runs.map((run) => row(run, names[0])).join("")}</ul>${runs.length ? "" : "<p>No stored run yet</p>"}`;
    } catch {
      list.innerHTML = "<p>The page's program has ended</p>";
    }
  });
}
