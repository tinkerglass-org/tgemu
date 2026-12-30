// SPDX-License-Identifier: AGPL-3.0-or-later
// A headless Chromium on the Screen Cast viewer page, over the DevTools protocol (no browser
// library): prints samples and a summary JSON; takes a screenshot. Real page, real MSE/WebCodecs.
//   node viewer.mjs <chromium> <url> [--shot=path] [--size=WxH] [--seconds=N]
//        [--after=SEC_AFTER_LIVE] [--interval=MS] [--heap] [--out=path] [--nosandbox]
import { spawn } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";

const sleep = (ms) => new Promise((ok) => setTimeout(ok, ms));
const args = process.argv.slice(2);
const chromium = args[0],
  url = args[1];
const opt = (name, dflt) => {
  const a = args.find((x) => x.startsWith(`--${name}=`));
  return a ? a.slice(name.length + 3) : dflt;
};
const flag = (name) => args.includes(`--${name}`);
const shot = opt("shot", "");
const out = opt("out", "");
const timeoutS = Number(opt("seconds", 45));
const afterS = Number(opt("after", 0));
const intervalMs = Number(opt("interval", 250));
const heap = flag("heap");
const [w, h] = opt("size", "800x450").split("x").map(Number);

class Cdp {
  constructor(ws) {
    this.id = 0;
    this.waiting = new Map();
    this.events = [];
    this.ws = ws;
    ws.addEventListener("message", (m) => {
      const msg = JSON.parse(String(m.data));
      if (msg.id) this.waiting.get(msg.id)?.(msg);
      else this.events.push(msg);
    });
  }
  static async open(socketUrl) {
    const ws = new WebSocket(socketUrl);
    await new Promise((ok, fail) => {
      ws.addEventListener("open", () => ok());
      ws.addEventListener("error", () => fail(new Error("CDP socket")));
    });
    return new Cdp(ws);
  }
  send(method, params = {}) {
    const id = ++this.id;
    this.ws.send(JSON.stringify({ id, method, params }));
    return new Promise((ok) => this.waiting.set(id, ok));
  }
  close() {
    this.ws.close();
  }
}

const profile = mkdtempSync(join(tmpdir(), "apps-chromium-"));
const proc = spawn(
  chromium,
  [
    "--headless=new",
    "--no-sandbox",
    "--disable-gpu",
    "--mute-audio",
    "--no-first-run",
    "--autoplay-policy=no-user-gesture-required",
    "--remote-debugging-port=0",
    `--user-data-dir=${profile}`,
    `--window-size=${w},${h}`,
    "about:blank",
  ],
  { stdio: "ignore" },
);
let cdp = null;
const result = { ok: false, url, samples: [], log: [] };
const started = Date.now();
let stopped = false;
process.on("SIGTERM", () => {
  stopped = true;
});
try {
  let wsUrl = "";
  for (let i = 0; i < 150 && !wsUrl; i++) {
    await sleep(100);
    try {
      const port = readFileSync(join(profile, "DevToolsActivePort"), "utf8").split("\n")[0];
      const list = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
      wsUrl = list.find((t) => t.type === "page")?.webSocketDebuggerUrl ?? "";
    } catch {
      /* not up */
    }
  }
  if (!wsUrl) throw new Error("no DevTools port");
  cdp = await Cdp.open(wsUrl);
  await cdp.send("Runtime.enable");
  await cdp.send("Page.enable");
  await cdp.send("HeapProfiler.enable");
  await cdp.send("Memory.enable");
  await cdp.send("Page.addScriptToEvaluateOnNewDocument", {
    source: `window.__events = [];
    new MutationObserver(function () { var c = document.getElementById("chip"); if (c) window.__events.push(Math.round(performance.now()) + " " + c.textContent); })
      .observe(document, { childList: true, characterData: true, subtree: true });
    ["playing","waiting","stalled","error","emptied","seeking","loadedmetadata","resize"].forEach(function (n) {
      document.addEventListener(n, function (e) { window.__events.push(Math.round(performance.now()) + " ev:" + n); }, true); });`,
  });
  await cdp.send("Page.navigate", { url });
  const probe = `JSON.stringify((function(){ var v=document.getElementById("video"), b=[], n=0;
    for (var i=0;i<v.buffered.length;i++){ b.push(v.buffered.start(i).toFixed(2)+"-"+v.buffered.end(i).toFixed(2)); n+=v.buffered.end(i)-v.buffered.start(i); }
    var c=document.getElementById("chip"), s=document.getElementById("stat");
    return { t: v.currentTime, buffered: n, ranges: b.join(","), chip: c?c.textContent:"", chipState: c?c.dataset.state:"",
      stat: s?s.textContent:"", size: v.videoWidth+"x"+v.videoHeight, readyState: v.readyState, paused: v.paused,
      rate: v.playbackRate, err: v.error && v.error.message, player: document.documentElement.dataset.player,
      canvas: document.getElementById("canvas") ? document.getElementById("canvas").width : 0,
      canvasSize: document.getElementById("canvas") ? document.getElementById("canvas").width + "x" + document.getElementById("canvas").height : "0x0",
      card: document.getElementById("card") ? document.getElementById("card").textContent : "",
      events: window.__events.join(" | ") }; })())`;
  let last = null,
    liveAt = null;
  const end = Date.now() + timeoutS * 1000;
  let nextSample = Date.now();
  while (Date.now() < end) {
    await sleep(Math.min(intervalMs, 150));
    if (stopped) break;
    const r = await cdp.send("Runtime.evaluate", { expression: probe });
    const val = r.result?.result?.value;
    if (typeof val !== "string") continue;
    last = JSON.parse(val);
    const isLive = last.chipState === "live" && last.chip === "live";
    if (isLive && liveAt === null) liveAt = Date.now();
    if (Date.now() >= nextSample) {
      nextSample = Date.now() + intervalMs;
      const sample = {
        ms: Date.now() - started,
        t: +Number(last.t).toFixed(3),
        buffered: +Number(last.buffered).toFixed(2),
        ranges: last.ranges,
        chip: last.chip,
        chipState: last.chipState,
        stat: last.stat,
        size: last.size,
        ready: last.readyState,
        paused: last.paused,
        player: last.player,
        canvas: last.canvas,
        canvasSize: last.canvasSize,
        card: last.card,
        err: last.err,
      };
      if (heap) {
        await cdp.send("HeapProfiler.collectGarbage");
        const hu = (await cdp.send("Runtime.getHeapUsage")).result;
        const dom = (await cdp.send("Memory.getDOMCounters")).result;
        sample.heapMb = +((hu?.usedSize ?? 0) / 1e6).toFixed(2);
        sample.nodes = dom?.nodes ?? -1;
        sample.listeners = dom?.jsEventListeners ?? -1;
      }
      result.samples.push(sample);
      if (out) {
        mkdirSync(dirname(out), { recursive: true });
        writeFileSync(out, result.samples.map((x) => `${JSON.stringify(x)}\n`).join(""));
      }
    }
    if (stopped) break;
    if (isLive && afterS > 0 && Date.now() - liveAt >= afterS * 1000) break;
    if (isLive && afterS === 0 && liveAt !== null) break;
  }
  result.ok = !!last && last.chip === "live";
  result.last = last;
  result.live_ms = liveAt ? liveAt - started : null;
  result.total_ms = Date.now() - started;
  if (heap) {
    await cdp.send("HeapProfiler.collectGarbage");
    const hu = (await cdp.send("Runtime.getHeapUsage")).result;
    result.finalHeapMb = +((hu?.usedSize ?? 0) / 1e6).toFixed(2);
  }
  for (const e of cdp.events) {
    if (e.method === "Runtime.exceptionThrown") result.log.push(`exception: ${JSON.stringify(e.params).slice(0, 250)}`);
    if (e.method === "Runtime.consoleAPICalled") result.log.push(`console: ${JSON.stringify(e.params).slice(0, 200)}`);
  }
  if (shot) {
    const s = await cdp.send("Page.captureScreenshot", { format: "png" });
    if (s.result?.data) writeFileSync(shot, Buffer.from(s.result.data, "base64"));
  }
} catch (e) {
  result.error = String(e?.message ?? e);
} finally {
  cdp?.close();
  proc.kill("SIGTERM");
  await sleep(300);
  if (proc.exitCode === null) proc.kill("SIGKILL");
  try {
    rmSync(profile, { recursive: true, force: true });
  } catch {}
  console.log(JSON.stringify(result));
  process.exit(result.ok ? 0 : 1);
}
