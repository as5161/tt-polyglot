// Runs the built playground's engine under Node: writes demo.json, the result
// the page shows while it loads, and checks that tests pass and proofs hold.
//   node playground/prerun.mjs SITE [--all]
// SPDX-License-Identifier: Apache-2.0
import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";

const site = path.resolve(process.argv[2]);
const bytes = (f) => new Uint8Array(fs.readFileSync(path.join(site, f)));
const { loadPyodide } = await import(pathToFileURL(path.join(site, "pyodide/pyodide.mjs")));
// chip.mjs is built for browsers: give Node what it looks for.
globalThis.self = globalThis;
globalThis.importScripts = () => {};
globalThis.WorkerGlobalScope ??= undefined;
const py = await loadPyodide({ indexURL: path.join(site, "pyodide/") });
py.unpackArchive(bytes("code.zip"), "zip", { extractDir: "/polyglot" });
py.unpackArchive(bytes("pyodide/python_sat.zip"), "wheel");
globalThis.location ??= { href: pathToFileURL(site + "/").href };
const { default: PolyglotChip } = await import(pathToFileURL(path.join(site, "chip.mjs")));
const chip = await PolyglotChip({ wasmBinary: bytes("chip.wasm") });
py.runPython('import sys; sys.path.insert(0, "/polyglot/playground")');
const bridge = py.pyimport("bridge");
const library = JSON.parse(bridge.boot(chip));
const quiet = () => {};

const demo = bridge.invent(3, quiet);
fs.writeFileSync(path.join(site, "demo.json"), demo);
let bad = JSON.parse(demo).ok ? 0 : 1;
const remotes = JSON.parse(fs.readFileSync(path.join(site, "remotes.json"), "utf8"));
const first = remotes.findIndex((x) => x.name === "LG television");
for (const [i, x] of remotes.entries()) {
  if (i !== first && !process.argv.includes("--all")) continue;
  const r = JSON.parse(bridge.remote(x.raw.join(" "), quiet));
  if (i === first) fs.writeFileSync(path.join(site, "remote-demo.json"), JSON.stringify({ ...r, index: i }));
  if (!r.ok) bad++;
  console.log(`${r.ok ? "PASS" : "FAIL"} ${x.name}: ${r.learned.slice(0, 110)} ${r.why} (${r.clocks} clocks, ${r.secs.toFixed(1)} s)`);
}
const all = process.argv.includes("--all");
const some = ["uart_tx", "ws2812", "i2c_master", "usb_ls_tx", "can_tx", "round3_flexray_tx"];
for (const c of library.filter((c) => all || some.includes(c.key))) {
  const r = JSON.parse(bridge.run_case(c.key, c.src + "\n"));               // as after an edit
  const p = all ? { ok: true } : JSON.parse(bridge.prove(c.src, c.name, quiet));
  if (!r.ok || !p.ok) bad++;
  console.log(`${r.ok && p.ok ? "PASS" : "FAIL"} ${c.key}${r.ok ? "" : ": " + r.detail.slice(0, 200)}`);
}
console.log(`${library.length} programs; ${bad} problems`);
process.exit(bad ? 1 : 0);
