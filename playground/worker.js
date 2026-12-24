// The engine room: Python (Pyodide), the chip (Verilator, WebAssembly) and the
// repository's own code, away from the page's thread.
// SPDX-License-Identifier: Apache-2.0
import { loadPyodide } from "./pyodide/pyodide.mjs";
import PolyglotChip from "./chip.mjs";

let bridge;
const fetched = async (url) => {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${url}: ${r.status}`);
  return new Uint8Array(await r.arrayBuffer());
};

async function boot() {
  const files = Promise.all([fetched("code.zip"), fetched("pyodide/python_sat.zip")]);
  postMessage({ stage: "Starting Python" });
  const py = await loadPyodide({ indexURL: new URL("pyodide/", location.href).href, stdout() {}, stderr: (s) => console.debug(s) });
  const [code, sat] = await files;
  postMessage({ stage: "Unpacking the repository" });
  py.unpackArchive(code, "zip", { extractDir: "/polyglot" });
  py.unpackArchive(sat, "wheel");
  postMessage({ stage: "Powering up the chip" });
  const chip = await PolyglotChip();
  py.runPython('import sys; sys.path.insert(0, "/polyglot/playground")');
  bridge = py.pyimport("bridge");
  return JSON.parse(bridge.boot(chip));
}

const ready = boot().then(
  (library) => postMessage({ library }),
  (e) => { postMessage({ failed: String(e.message || e).slice(0, 400) }); throw e; });

onmessage = async ({ data: { id, fn, args } }) => {
  try {
    await ready;
    const log = (s) => postMessage({ id, log: s });
    postMessage({ id, result: JSON.parse(bridge[fn](...args, log)) });
  } catch (e) {
    postMessage({ id, error: String(e.message || e).trim().split("\n").pop().slice(0, 400) });
  }
};
