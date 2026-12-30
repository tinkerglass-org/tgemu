// SPDX-License-Identifier: AGPL-3.0-or-later
// The project's own PC viewer (`tg screencast`) over a TCP bridge: the real host/cli screencast()
// with its stdout sink, so a decoder can read what it receives. Log lines go to stderr.
//   node tg_cast.mjs HOST:PORT
const { screencast } = await import(`${process.env.TGEMU_PLATFORM}/host/cli/src/screencast.ts`);
const host = process.argv[2];
if (!host) {
  console.error("usage: node tg_cast.mjs HOST:PORT");
  process.exit(2);
}
const say = (s) => console.error(`${Date.now()} ${s}`);
try {
  say("START");
  const why = await screencast({ want: { format: "h264" }, sink: "stdout", host, log: say });
  say(`ENDED ${why}`);
  process.exit(0);
} catch (e) {
  say(`FAILED ${e.message}`);
  process.exit(1);
}
