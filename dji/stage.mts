// SPDX-License-Identifier: AGPL-3.0-or-later
// What the platform's installer would upload to the goggles, into a folder: node --import tsx stage.mts PLATFORM BUNDLE FIRMWARE OUT
import { chmodSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";

const [platform, zip, firmware, out] = process.argv.slice(2);
const core = (name: string) => import(join(platform, "host/core/src", name));
const { readBundle } = await core("bundle.ts");
const { makePlan } = await core("plan.ts");
const bundle = await readBundle(new Uint8Array(readFileSync(zip)), "local");
const mods = bundle.meta.mods.map((m: { manifest: { id: string } }) => m.manifest.id).filter((id: string) => !id.startsWith("core.") && !["crashtest", "template"].includes(id)); // for developers
const plan = await makePlan(bundle, { mods, bootStart: false }, firmware);
for (const file of plan.files) {
  const to = join(out, "files", file.path);
  mkdirSync(dirname(to), { recursive: true });
  writeFileSync(to, file.data);
  chmodSync(to, parseInt(file.entry.mode, 8));
}
writeFileSync(join(out, "index"), plan.index);
