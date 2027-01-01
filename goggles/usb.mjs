// SPDX-License-Identifier: AGPL-3.0-or-later
// For `tg`: the npm package "usb" with one pair of goggles in it, those of the run, and never one on a real USB port. Node loads this first
// (--import, goggles/tg.py) and hands it out under that name. TGEMU_USB names the folder with the ends of core.link's endpoints, which are
// pipes (init.py). As on the goggles, the device stays when the mods end: only nobody answers on the interface any more.
import { closeSync, constants, existsSync, openSync, readFileSync, readSync, writeSync } from "node:fs";
import { registerHooks } from "node:module";

const FIRST = 9, MODE = "/dev/props/sys.usb.state", root = process.env.TGEMU_USB;
const wait = (ms) => new Promise((done) => setTimeout(done, ms));
const gone = (text) => new DOMException(text, "NetworkError");

registerHooks({
  resolve: (name, context, next) => (name === "usb" ? { url: import.meta.url, shortCircuit: true } : next(name, context)),
});

function there() {
  try {
    return readFileSync(`${root}${MODE}`, "utf8").startsWith("tinkerglass") && existsSync(`${root}/dev/usb-ffs/tgc0/ep2`);
  } catch {
    return false; // no power
  }
}

/** One interface: both pipes, opened when somebody is at the other end. */
class Link {
  constructor(number) {
    const bulk = (direction) => ({ endpointNumber: number, direction, type: "bulk", packetSize: 512 });
    this.interfaceNumber = number;
    this.alternate = {
      alternateSetting: 0,
      interfaceClass: 0xff,
      interfaceSubclass: 0x54,
      interfaceProtocol: 1,
      interfaceName: "tinkerglass link",
      endpoints: [bulk("out"), bulk("in")],
    };
    this.alternates = [this.alternate];
    this.claimed = false;
    this.ends = {};
  }

  /** The end of a pipe. It waits as long as a transfer to an interface would that nobody serves: until this side gives up. */
  async end(name, flags) {
    while (this.claimed) {
      if (!there()) throw gone("The device was disconnected.");
      try {
        return (this.ends[name] ??= openSync(`${root}/dev/usb-ffs/tgc${this.interfaceNumber - FIRST}/${name}`, flags | constants.O_NONBLOCK));
      } catch (error) {
        if (error.code !== "ENXIO") throw gone(error.message);
        await wait(20);
      }
    }
    throw gone("The transfer was cancelled.");
  }

  async out(data) {
    const bytes = new Uint8Array(data.buffer ?? data, data.byteOffset ?? 0, data.byteLength);
    await this.end("ep2", constants.O_RDONLY); // core.link opens both
    for (let at = 0; at < bytes.length; ) {
      try {
        at += writeSync(await this.end("ep1", constants.O_WRONLY), bytes, at);
      } catch (error) {
        if (error.code === "EPIPE") {
          closeSync(this.ends.ep1); // nobody reads any more: wait for the next one
          delete this.ends.ep1;
        } else if (error.code !== "EAGAIN") throw error;
        await wait(1);
      }
    }
    return { status: "ok", bytesWritten: bytes.length };
  }

  /** When the mods end it stays pending, and so does a write. Measured is only that the device stays and the link drops; whether a real
   * transfer fails at once is not known, and waiting is the harder case for `tg`. */
  async in(size) {
    const data = new Uint8Array(size);
    while (this.claimed) {
      const from = await this.end("ep2", constants.O_RDONLY);
      try {
        const n = readSync(from, data, 0, size, null);
        if (n) return { status: "ok", data: new DataView(data.buffer, 0, n) };
      } catch (error) {
        if (error.code !== "EAGAIN") throw error;
      }
      await wait(2);
    }
    throw gone("The transfer was cancelled.");
  }

  release() {
    for (const end of Object.values(this.ends)) closeSync(end);
    this.ends = {};
    this.claimed = false;
  }
}

const links = [new Link(FIRST), new Link(FIRST + 1)];
const link = (number) => links[number - FIRST];
const device = {
  vendorId: 11427,
  productId: 32,
  productName: "tinkerglass-rig",
  serialNumber: "tgemu",
  opened: false,
  configuration: null,
  configurations: [{ configurationValue: 1, interfaces: links }],
  async open() {
    if (!there()) throw gone("The device was disconnected.");
    this.opened = true;
  },
  async close() {
    for (const one of links) one.release();
    this.opened = false;
  },
  async selectConfiguration() {
    this.configuration = this.configurations[0];
  },
  async claimInterface(number) {
    link(number).claimed = true;
  },
  async releaseInterface(number) {
    link(number).release();
  },
  transferOut: (number, data) => link(number).out(data),
  transferIn: (number, size) => link(number).in(size),
};

export class WebUSB {
  async getDevices() {
    return there() ? [device] : [];
  }
}
