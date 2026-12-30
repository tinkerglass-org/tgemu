// SPDX-License-Identifier: AGPL-3.0-or-later
import { fit } from "./canvas.js";
import { after } from "./stored.js";

const seen = { picture: null, head: null, at: 0 };

async function take(head, blobs) {
  if (head.none) return;
  const picture = await createImageBitmap(new Blob([blobs[0]], { type: "image/jpeg" }));
  seen.picture?.close();
  Object.assign(seen, { picture, head, at: performance.now() });
}

async function* messages(reader) {
  let have = new Uint8Array(0);
  const need = async (n) => {
    const parts = [have];
    let size = have.length;
    while (size < n) {
      const { value, done } = await reader.read();
      if (done) return false;
      parts.push(value);
      size += value.length;
    }
    if (parts.length > 1) {
      have = new Uint8Array(size);
      let at = 0;
      for (const p of parts) {
        have.set(p, at);
        at += p.length;
      }
    }
    return true;
  };
  const cut = (n) => {
    const part = have.slice(0, n);
    have = have.subarray(n);
    return part;
  };
  while (await need(4)) {
    const n = new DataView(cut(4).buffer).getUint32(0, true);
    if (!(await need(n))) return;
    const head = JSON.parse(new TextDecoder().decode(cut(n)));
    if (!(await need(head.sizes.reduce((a, b) => a + b, 0)))) return;
    yield [head, head.sizes.map(cut)];
  }
}

let from = "/picture",
  stop = null;

// Another link: "/analog", what the Analog mod decodes, or "/picture"
export function watch(url) {
  if (url === from) return;
  from = url;
  Object.assign(seen, { picture: null, head: null, at: 0 });
  stop?.abort();
}

export async function follow() {
  for (;;) {
    stop = new AbortController();
    try {
      const answer = await fetch(from, { signal: stop.signal });
      for await (const [head, blobs] of messages(answer.body.getReader())) await take(head, blobs);
    } catch {
      /* the run ended, or starts again, or the other link is wanted */
    }
    if (stop.signal.aborted) continue;
    await new Promise((later) => setTimeout(later, 1000));
  }
}

export function drawPicture(canvas) {
  const { g, w, h } = fit(canvas);
  if (!seen.picture) return;
  g.imageSmoothingQuality = "high";
  g.drawImage(seen.picture, 0, 0, w, h);
  if (performance.now() - seen.at < 1500) return;
  g.fillStyle = "rgb(21 33 45 / .75)";
  g.fillRect(0, 0, w, h);
}

export const latest = () => (seen.picture && performance.now() - seen.at < 1500 ? seen.head : null);

// ---- Stored runs: the server draws the picture again from where the drone was
const drawn = new Map();
let going = 0;

function draws(run, number) {
  if (drawn.has(number) || going > 3) return;
  going++;
  drawn.set(number, null);
  fetch(`/again?run=${run.name}&n=${number}`)
    .then((a) => (a.ok ? a.blob() : Promise.reject()))
    .then(createImageBitmap)
    .then(
      (picture) => drawn.set(number, picture),
      () => drawn.delete(number),
    )
    .finally(() => {
      going--;
    });
  if (drawn.size < 160) return;
  const [oldest, picture] = drawn.entries().next().value;
  if (picture !== seen.picture) picture?.close();
  drawn.delete(oldest);
}

export function stored(run, t, ahead) {
  if (!run.drawn) return;
  const list = run.pictures,
    last = after(list, t) - 1;
  let at = Math.max(0, last);
  for (let i = at; i <= Math.min(list.length - 1, at + ahead); i++) draws(run, list[i][1]);
  while (at > 0 && !drawn.get(list[at][1]) && last - at < 25) at--;
  const number = list[at]?.[1],
    picture = drawn.get(number);
  if (!picture) return;
  drawn.delete(number); // to the end: the oldest in use goes first
  drawn.set(number, picture);
  Object.assign(seen, { picture, head: {}, at: performance.now() });
}
