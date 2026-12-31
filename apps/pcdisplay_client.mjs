// SPDX-License-Identifier: AGPL-3.0-or-later
// PC Display's PC side for the host bridge: the project's own panel codec
// (mods/pcdisplay/web/wire.ts, protocol version 4) over TCP instead of the USB link stream.
// Modes:
//   stream: Info, Configure H264, paced real H.264 access units, pings, optional head tracking,
//           optional 1 s silence pause; prints one JSON line of rates, delays and counts.
//           --limit=N: no more than N pictures on their way, as the mod's own sender for Wi-Fi does it; a
//           picture that cannot go is replaced by the next. --trace=FILE: every picture and pose, for apps/pcdisplay.py.
//           --lock=MS: takes its pictures so that they are ready MS before the panel wants them, from the bridge's
//           reports; for a bridge that times them to the refresh. --late=SHARE,MS: so many of 100 pictures are sent MS
//           after they were taken, as by a slow encoder or a program between the game and the sender.
//   probe:  Info then close (a connecting PC).
//   old:    a client of protocol 1 ("EP" header), which the bridge has to refuse.
//   node pcdisplay_client.mjs --mode=stream --port=N --clip=FILE --fps=45 --seconds=5 ...

import { readFileSync, writeFileSync } from "node:fs";
import { connect } from "node:net";

const wire = await import(`${process.env.TGEMU_PLATFORM}/mods/pcdisplay/web/wire.ts`);

const args = process.argv.slice(2);
const opt = (name, dflt) => {
  const a = args.find((x) => x.startsWith(`--${name}=`));
  return a ? a.slice(name.length + 3) : dflt;
};
const flag = (name) => args.includes(`--${name}`);
const mode = opt("mode", "stream");
const port = Number(opt("port", 0));
const clip = opt("clip", "");
const fps = Number(opt("fps", 45));
const seconds = Number(opt("seconds", 5));
const pauseAt = Number(opt("pause-at", -1));
const pauseSeconds = Number(opt("pause-seconds", 1));
const headtrackAt = Number(opt("headtrack-at", -1));
const headtrackOffAt = Number(opt("headtrack-off-at", -1));
const limit = Number(opt("limit", 0));
const traceFile = opt("trace", "");
const lock = Number(opt("lock", 0)) * 1000;
const [lateShare, lateMs] = opt("late", "0,0").split(",").map(Number);
let early = null; // us that the last picture was ready before its refresh
const REPORT_LOST_US = 200_000; // without any report for so long one more picture goes: the reports may be what is missing
const quit = flag("quit");
const unplug = flag("unplug");

const hfr = () => Number(process.hrtime.bigint() / 1000n); // CLOCK_MONOTONIC us on Linux
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function parseAnnexB(buf) {
  const nals = [];
  let i = 0;
  while (i + 3 < buf.length) {
    let sc = 0;
    if (buf[i] === 0 && buf[i + 1] === 0 && buf[i + 2] === 1) sc = 3;
    else if (buf[i] === 0 && buf[i + 1] === 0 && buf[i + 2] === 0 && buf[i + 3] === 1) sc = 4;
    if (!sc) {
      i++;
      continue;
    }
    let e = i + sc;
    while (e + 3 < buf.length && !(buf[e] === 0 && buf[e + 1] === 0 && (buf[e + 2] === 1 || (buf[e + 2] === 0 && buf[e + 3] === 1)))) e++;
    if (e + 3 >= buf.length) e = buf.length;
    nals.push({ start: i, body: i + sc + 1, type: buf[i + sc] & 31 });
    i = e;
  }
  // A picture can have several slices, and a filler unit (12) behind them: it ends where the next one begins.
  const aus = [];
  let s = 0,
    key = false,
    sliced = false;
  for (const n of nals) {
    const slice = n.type === 1 || n.type === 5;
    const first = slice && buf[n.body] & 0x80; // first_mb_in_slice is 0
    if (sliced && (first || (n.type >= 6 && n.type <= 9))) {
      aus.push({ data: buf.subarray(s, n.start), key });
      s = n.start;
      key = sliced = false;
    }
    if (n.type === 5) key = true;
    if (slice) sliced = true;
  }
  if (sliced) aus.push({ data: buf.subarray(s), key });
  return aus;
}

/** What newer bridges say about a picture and the platform's codec does not know yet: fields 8 to 10 of a Frame. */
function moreOfFrame(record) {
  let at = 0;
  const varint = () => {
    let v = 0,
      by = 1,
      byte;
    do {
      byte = record[at++];
      v += (byte & 127) * by;
      by *= 128;
    } while (byte & 128);
    return v;
  };
  const found = {};
  while (at < record.length) {
    const key = varint();
    if (key === 58 * 8 + 2) {
      varint(); // into the Frame, which is all varints
      continue;
    }
    if (key % 8 === 2) {
      const size = varint();
      at += size;
      continue;
    }
    if (key % 8 !== 0) break;
    found[key >> 3] = varint();
  }
  return { decodedUs: found[8] ?? 0, repeated: found[9] ?? 0, unseen: found[10] ?? 0 };
}

const result = { mode, ok: true, logs: [], poses: [], errors: [] };
const sock = connect({ host: "127.0.0.1", port });
const tConnect = hfr();
let connected = false,
  closed = false,
  raw = Buffer.alloc(0);
const reader = new wire.RecordReader();
const pending = new Map();
const sentAt = new Map();
const pingSentAt = new Map();
const pings = [],
  rtts = [],
  skews = [];
const trace = []; // [picture of the clip, taken, sent, shown, reported], us on this computer's clock; 0: never
const traced = new Map();
const inFlight = [];
let movedAt = 0;
let frames = [],
  info = null,
  configAck = null;
let frameReports = 0,
  framesBytes = 0,
  lastFrame = null;
let infoAt = null,
  firstFrameAt = null;

function send(buf) {
  if (!closed && sock.writable) sock.write(Buffer.from(buf));
}
function onMessage(m) {
  if (m.type === "info") {
    info = m.info;
    infoAt = (hfr() - tConnect) / 1000;
    pending.get("info")?.(m);
  } else if (m.type === "configure_ack") {
    configAck = m;
    pending.get("ack")?.(m);
  } else if (m.type === "frame") {
    if (firstFrameAt === null) firstFrameAt = (hfr() - tConnect) / 1000;
    frameReports++;
    const now = hfr();
    const f = m.frame;
    lastFrame = f;
    // they are shown in order: an older one without a report was replaced
    while (inFlight.length && inFlight[0] <= f.ptsUs) inFlight.shift();
    movedAt = now;
    if (f.decodedUs) early = f.shownUs - f.decodedUs;
    const row = traced.get(f.ptsUs);
    if (row) {
      row[3] = f.shownUs;
      row[4] = now;
    }
    const sent = sentAt.get(f.ptsUs);
    if (sent !== undefined)
      frames.push({
        pts: f.ptsUs,
        endToEnd: (now - sent) / 1000,
        internal: (f.shownUs - f.receivedUs) / 1000,
        queue: f.queueDepth,
        dropped: f.dropped,
      });
    sentAt.delete(f.ptsUs);
    pending.get("frame")?.(m);
  } else if (m.type === "pong") {
    const now = hfr();
    const sentPc = m.pcUs;
    const rtt = now - sentPc;
    pings.push({ rtt });
    rtts.push(rtt);
    if (m.deviceUs) skews.push({ skew: m.deviceUs - (sentPc + rtt / 2), rtt });
  } else if (m.type === "pose") {
    result.poses.push({
      t: (hfr() - tConnect) / 1000,
      yaw: m.pose.yaw,
      pitch: m.pose.pitch,
      roll: m.pose.roll,
      active: m.pose.active,
      source: m.pose.source,
      devUs: m.pose.deviceUs,
      atUs: hfr(),
    });
    pending.get("pose")?.({ value: m.pose.yaw });
  } else if (m.type === "log") result.logs.push(m.line);
  else if (m.type === "unknown") result.logs.push(`unknown message tag ${m.tag}`);
}
sock.on("data", (d) => {
  raw = Buffer.concat([raw, d]);
  try {
    for (const rec of reader.push(new Uint8Array(d.buffer, d.byteOffset, d.length))) {
      const m = wire.decode(rec);
      if (m.type === "frame") Object.assign(m.frame, moreOfFrame(rec));
      onMessage(m);
    }
  } catch (e) {
    result.errors.push(String(e.message || e));
  }
});
sock.on("error", (e) => {
  result.errors.push(`socket: ${e.message}`);
});
sock.on("close", () => {
  closed = true;
});
sock.on("connect", () => {
  connected = true;
  result.connectMs = (hfr() - tConnect) / 1000;
});

async function waitFor(key, ms) {
  if (key === "info" && info) return true;
  return await new Promise((ok) => {
    const t = setTimeout(() => {
      pending.delete(key);
      ok(false);
    }, ms);
    pending.set(key, (v) => {
      clearTimeout(t);
      pending.delete(key);
      ok(v ?? true);
    });
  });
}

try {
  if (mode === "old") {
    // eyepiece-pc 0.3: EP_STREAM (type 0x04), header 'E','P',type,flags,u32le len + stream_payload
    await waitFor("any", 300);
    await sleep(300);
    result.raw = raw.subarray(0, 40).toString("hex");
    const payload = Buffer.alloc(8);
    payload.writeUInt16LE(1920, 0);
    payload.writeUInt16LE(1080, 2);
    payload[4] = 0;
    payload[5] = 30;
    payload[6] = 0;
    const hdr = Buffer.alloc(8);
    hdr[0] = 0x45;
    hdr[1] = 0x50;
    hdr[2] = 0x04;
    hdr[3] = 0x00;
    hdr.writeUInt32LE(8, 4);
    send(Buffer.concat([hdr, payload]));
    await sleep(500);
    result.closedAfterOld = closed;
    result.rawAfter = raw.subarray(0, 80).toString("hex");
    console.log(JSON.stringify(result));
    sock.destroy();
    process.exit(0);
  }
  const gotInfo = await waitFor("info", 5000);
  result.info = info;
  result.infoMs = infoAt;
  result.firstRaw = raw.subarray(0, 16).toString("hex");
  if (!gotInfo) {
    result.ok = false;
    console.log(JSON.stringify(result));
    sock.destroy();
    process.exit(1);
  }
  if (mode === "probe") {
    result.closed = closed;
    console.log(JSON.stringify(result));
    sock.destroy();
    process.exit(0);
  }
  if (mode === "headtrack") {
    const t0 = hfr();
    let sentOn = false,
      sentOff = false,
      beforeOff = 0,
      afterOff = null;
    const hping = setInterval(() => {
      if (!closed) send(wire.encode.ping(hfr()));
    }, 200);
    while ((hfr() - t0) / 1e6 < seconds && !closed) {
      const el = (hfr() - t0) / 1e6;
      if (!sentOn && el >= 0.2) {
        send(wire.encode.control(wire.CONTROL.HEADTRACK, true));
        sentOn = true;
        result.headtrackOnAtS = el;
      }
      if (flag("headtrack-off") && !sentOff && el >= seconds - 0.8) {
        send(wire.encode.control(wire.CONTROL.HEADTRACK, false));
        sentOff = true;
        beforeOff = result.poses.length;
        await sleep(400);
        afterOff = result.poses.length - beforeOff;
        result.headtrackPosesAfterOff = afterOff;
      }
      await sleep(20);
    }
    clearInterval(hping);
    result.posesCount = result.poses.length;
    result.poseRate = result.poses.length / ((hfr() - t0) / 1e6);
    result.poseFirstMs = result.poses.length ? result.poses[0].t : null;
    result.poseLastMs = result.poses.length ? result.poses[result.poses.length - 1].t : null;
    result.poseActiveRate =
      result.poses.length > 1 ? result.poses.length / ((result.poses[result.poses.length - 1].t - result.poses[0].t) / 1000) : null;
    result.yaw = result.poses.length
      ? {
          min: Math.min(...result.poses.map((p) => p.yaw)),
          max: Math.max(...result.poses.map((p) => p.yaw)),
          last: result.poses[result.poses.length - 1].yaw,
        }
      : null;
    result.rollLast = result.poses.length ? result.poses[result.poses.length - 1].roll : null;
    result.sources = [...new Set(result.poses.map((p) => p.source))];
    result.poses = result.poses.slice(-3);
    result.logTail = result.logs.slice(-5);
    result.closed = closed;
    if (unplug) sock.destroy();
    await sleep(100);
    console.log(JSON.stringify(result));
    sock.destroy();
    process.exit(0);
  }
  // stream mode
  const tCfg = hfr();
  send(wire.encode.configure("1", wire.CODEC.H264));
  const ack = await waitFor("ack", 5000);
  result.configure = { ok: !!ack, status: configAck?.status, ms: (hfr() - tCfg) / 1000 };
  let framesDuringPause = null,
    framesBeforePause = null,
    pauseDurationMs = null;

  let paused = false;
  const pinger = setInterval(() => {
    if (paused || closed) return;
    const t = hfr();
    pingSentAt.set(t, t);
    send(wire.encode.ping(t));
  }, 200);
  let pauseInfo = null,
    pauseDone = false;
  const aus = parseAnnexB(readFileSync(clip));
  const frameMs = 1000 / fps;
  const videoStart = hfr();
  let sentFrames = 0;
  let nextSend = videoStart;
  let waiting = null, // when the picture was taken that has not gone yet
    dueAt = 0,
    taken = 0,
    leftOut = 0;
  const room = () => !limit || inFlight.length < limit || hfr() - movedAt > REPORT_LOST_US;
  let htState = 0,
    posesBeforeOff = 0,
    posesAfterOff = null;
  for (;;) {
    const elapsed = (hfr() - videoStart) / 1e6;
    if (elapsed >= seconds) break;
    if (pauseAt >= 0 && !pauseDone && elapsed >= pauseAt) {
      paused = true;
      pauseDone = true;
      const before = frameReports;
      const sleepStart = hfr();
      await sleep(pauseSeconds * 1000);
      framesBeforePause = before;
      framesDuringPause = frameReports - before;
      pauseDurationMs = (hfr() - sleepStart) / 1000;
      const newPoses = result.poses.length;
      pauseInfo = {
        from_s: pauseAt,
        requestedMs: pauseSeconds * 1000,
        actualMs: pauseDurationMs,
        closedDuringPause: closed,
        errorsDuring: result.errors.slice(),
        openAfter: !closed,
        framesBefore: before,
        framesDuring: framesDuringPause,
        poseCountAtEnd: newPoses,
      };
      paused = false;
      nextSend = hfr();
    }
    if (headtrackAt >= 0 && htState === 0 && elapsed >= headtrackAt) {
      send(wire.encode.control(wire.CONTROL.HEADTRACK, true));
      htState = 1;
      result.headtrackOnAtS = elapsed;
    }
    const offDue = headtrackOffAt >= 0 ? elapsed >= headtrackOffAt : elapsed >= seconds - 0.6;
    if (headtrackAt >= 0 && htState === 1 && offDue) {
      send(wire.encode.control(wire.CONTROL.HEADTRACK, false));
      htState = 2;
      result.headtrackOffAtS = elapsed;
      posesBeforeOff = result.poses.length;
    }
    const now = hfr();
    if (now >= nextSend) {
      if (waiting !== null) leftOut++;
      waiting = now;
      // every so many, not by chance: a run can be repeated
      dueAt =
        lateShare && Math.floor((++taken * lateShare) / 100) > Math.floor(((taken - 1) * lateShare) / 100) ? now + lateMs * 1000 : now;
      nextSend = Math.max(nextSend + frameMs * 1000, now + 100); // catch up without bursting
      if (lock && early !== null) {
        // the shorter way round the refresh, a little at a time: the way there is not always as long
        const off = ((((early - lock) % 10000) + 15000) % 10000) - 5000;
        nextSend += Math.max(-300, Math.min(300, off * 0.05));
        early = null;
      }
    }
    if (waiting !== null && now >= dueAt && room()) {
      const n = sentFrames % aus.length;
      const pts = waiting - videoStart;
      sentAt.set(pts, waiting);
      const row = [n, waiting, hfr(), 0, 0];
      trace.push(row);
      traced.set(pts, row);
      inFlight.push(pts);
      movedAt = row[2];
      send(wire.encode.video(pts, wire.CODEC.H264, aus[n].key, new Uint8Array(aus[n].data)));
      framesBytes += aus[n].data.length;
      sentFrames++;
      waiting = null;
    } else if (waiting !== null) {
      await new Promise(setImmediate);
    } else {
      const waitMs = (nextSend - hfr()) / 1000;
      if (waitMs > 1.5) await sleep(waitMs - 1.0);
      while (hfr() < nextSend && !closed) {
        /* spin the last millisecond for exact pacing */
      }
    }
    if (closed) break;
  }
  const videoEnd = hfr();
  clearInterval(pinger);
  await sleep(250);
  if (htState >= 2) {
    posesAfterOff = result.poses.length - posesBeforeOff;
    result.headtrackPosesAfterOff = posesAfterOff;
  }
  result.sentFrames = sentFrames;
  result.leftOut = leftOut;
  result.unseen = lastFrame?.unseen ?? 0;
  result.repeated = lastFrame?.repeated ?? 0;
  if (traceFile)
    writeFileSync(traceFile, JSON.stringify({ start: videoStart, pictures: trace, poses: result.poses.map((p) => [p.devUs, p.atUs]) }));
  result.sentBytes = framesBytes;
  result.actualFps = sentFrames / ((videoEnd - videoStart) / 1e6);
  result.actualSeconds = (videoEnd - videoStart) / 1e6;
  result.frameReports = frameReports;
  result.firstFrameMs = firstFrameAt;
  result.framesInPause = framesDuringPause;
  result.framesBeforePause = framesBeforePause;
  result.pauseActualMs = pauseDurationMs;
  result.pause = pauseInfo;
  result.headtrack = {
    poses: result.poses.length,
    firstPoseMs: result.poses.length ? result.poses[0].t : null,
    lastPoseMs: result.poses.length ? result.poses[result.poses.length - 1].t : null,
    activeRateHz:
      result.poses.length > 1 ? result.poses.length / ((result.poses[result.poses.length - 1].t - result.poses[0].t) / 1000) : null,
    yawMin: result.poses.length ? Math.min(...result.poses.map((p) => p.yaw)) : null,
    yawMax: result.poses.length ? Math.max(...result.poses.map((p) => p.yaw)) : null,
    yawLast: result.poses.length ? result.poses[result.poses.length - 1].yaw : null,
    sources: [...new Set(result.poses.map((p) => p.source))],
    rollLast: result.poses.length ? result.poses[result.poses.length - 1].roll : null,
    afterOff: posesAfterOff,
  };
  const sorted = (a) => [...a].sort((x, y) => x - y);
  const q = (a, p) => (a.length ? a[Math.min(a.length - 1, Math.floor(p * (a.length - 1)))] : null);
  const e2e = sorted(frames.map((f) => f.endToEnd));
  const internal = sorted(frames.map((f) => f.internal));
  result.delay = {
    samples: frames.length,
    endToEndMs: { median: q(e2e, 0.5), p95: q(e2e, 0.95), max: e2e.length ? e2e[e2e.length - 1] : null },
    bridgeInternalMs: { median: q(internal, 0.5), p95: q(internal, 0.95), max: internal.length ? internal[internal.length - 1] : null },
    maxQueue: frames.length ? Math.max(...frames.map((f) => f.queue)) : null,
    dropped: lastFrame ? lastFrame.dropped : null,
  };
  const r = sorted(rtts);
  result.ping = { count: rtts.length, rttMinMs: r.length ? r[0] / 1000 : null, rttMedianMs: r.length ? q(r, 0.5) / 1000 : null };
  result.closed = closed;
  result.poses = result.poses.slice(-3);
  result.logTail = result.logs.slice(-5);
  if (quit) send(wire.encode.control(wire.CONTROL.QUIT));
  else if (unplug) sock.destroy();
  await sleep(100);
  console.log(JSON.stringify(result));
  sock.destroy();
  process.exit(result.ok && !result.errors.length ? 0 : 1);
} catch (e) {
  result.ok = false;
  result.fatal = String(e.message || e);
  console.log(JSON.stringify(result));
  sock.destroy();
  process.exit(1);
}
