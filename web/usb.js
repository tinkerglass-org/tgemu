// SPDX-License-Identifier: AGPL-3.0-or-later
// navigator.usb for the platform's web app: one pair of goggles, those behind this page, and never one on a real USB port.
(() => {
  const who = Math.random().toString(36).slice(2);
  const gone = (text) => new DOMException(text, "NetworkError");
  const ask = (path, body) => fetch(`/usb/${path}`, body === undefined ? { cache: "no-store" } : { method: "POST", body });

  const link = (number) => {
    const bulk = (endpointNumber, direction) => ({ endpointNumber, direction, type: "bulk", packetSize: 512 });
    const alternate = {
      alternateSetting: 0,
      interfaceClass: 0xff,
      interfaceSubclass: 0x54,
      interfaceProtocol: 1,
      interfaceName: "tinkerglass link",
      endpoints: [bulk(number, "out"), bulk(number, "in")],
    };
    return { interfaceNumber: number, alternate, alternates: [alternate], claimed: false };
  };
  const links = [link(9), link(10)];
  const configuration = { configurationValue: 1, configurationName: null, interfaces: links };
  const device = {
    vendorId: 11427,
    productId: 32,
    productName: "tinkerglass-rig",
    manufacturerName: "tgemu",
    serialNumber: "tgemu",
    deviceVersionMajor: 5,
    deviceVersionMinor: 4,
    deviceVersionSubminor: 2,
    usbVersionMajor: 2,
    usbVersionMinor: 0,
    usbVersionSubminor: 0,
    deviceClass: 0,
    deviceSubclass: 0,
    deviceProtocol: 0,
    opened: false,
    configuration: null,
    configurations: [configuration],
    async open() {
      if (!there) throw gone("The device was disconnected.");
      this.opened = true;
    },
    async close() {
      for (const i of links) if (i.claimed) await this.releaseInterface(i.interfaceNumber);
      this.opened = false;
    },
    async selectConfiguration() {
      this.configuration = configuration;
    },
    async claimInterface(number) {
      const answer = await ask(`${number}/${who}/claim`, "");
      if (answer.status !== 200) throw gone(answer.status === 409 ? "Unable to claim interface." : "The device was disconnected.");
      links[number - 9].claimed = true;
    },
    async releaseInterface(number) {
      links[number - 9].claimed = false;
      await ask(`${number}/${who}/release`, "");
    },
    async selectAlternateInterface() {},
    async transferOut(number, data) {
      const bytes = data.byteLength ?? 0;
      if (bytes && !(await ask(`${number}/${who}/out`, data)).ok) throw gone("The device was disconnected.");
      return { status: "ok", bytesWritten: bytes };
    },
    async transferIn(number) {
      while (links[number - 9].claimed) {
        const answer = await ask(`${number}/${who}`);
        if (answer.status === 200) return { status: "ok", data: new DataView(await answer.arrayBuffer()) };
        if (answer.status !== 204) break;
      }
      throw gone("The device was disconnected.");
    },
    async controlTransferIn() {
      return { status: "stall" };
    },
    async controlTransferOut() {
      return { status: "stall", bytesWritten: 0 };
    },
    async clearHalt() {},
    async reset() {},
    async forget() {},
  };

  let there = false;
  const usb = new EventTarget();
  usb.getDevices = async () => {
    await look();
    return there ? [device] : [];
  };
  usb.requestDevice = async () => {
    await look();
    if (there) return device;
    throw new DOMException("No device selected.", "NotFoundError");
  };
  async function look() {
    const now = await ask("state")
      .then((r) => r.json())
      .then(
        (s) => s.there,
        () => false,
      );
    if (now === there) return;
    there = now;
    if (!there) {
      device.opened = false;
      device.configuration = null;
      links.forEach((i) => {
        i.claimed = false;
      });
    }
    usb.dispatchEvent(Object.assign(new Event(there ? "connect" : "disconnect"), { device }));
  }
  setInterval(look, 700);
  Object.defineProperty(navigator, "usb", { value: usb, configurable: true });
})();
