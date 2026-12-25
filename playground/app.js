// The playground's page.  Everything that computes is in worker.js.
// SPDX-License-Identifier: Apache-2.0
const $ = (s) => document.querySelector(s);
const el = (tag, props = {}, ...kids) => {
  const e = Object.assign(document.createElement(tag), props);
  e.append(...kids.filter((k) => k != null));
  return e;
};
const thousands = (n) => Math.round(n).toLocaleString("en-US");
// The leads of a logic analyser, in the resistor colour code, dark enough for white paper.
const LEADS = ["#20282b", "#7a4a21", "#c32b1f", "#d06a00", "#a58200", "#1e8040", "#1c5fb8", "#7a3db8"];

// ---------------------------------------------------------------- engine --
const worker = new Worker("worker.js", { type: "module" });
const waiting = new Map();
let calls = 0;
let engine = false;

function call(fn, args = [], onlog = () => {}) {
  return new Promise((resolve, reject) => {
    const id = ++calls;
    waiting.set(id, { resolve, reject, onlog });
    worker.postMessage({ id, fn, args });
  });
}

worker.onmessage = ({ data }) => {
  if (data.stage) return status(data.stage);
  if (data.failed) return status(`The engine did not start: ${data.failed}`, "off");
  if (data.library) return start(data.library);
  const w = waiting.get(data.id);
  if (!w) return;
  if (data.log !== undefined) return w.onlog(data.log);
  waiting.delete(data.id);
  if (data.error !== undefined) w.reject(new Error(data.error));
  else w.resolve(data.result);
};
worker.onerror = (e) => status(`The engine did not start: ${e.message || "this browser cannot run module workers"}`, "off");

function status(text, kind = "") {
  $("#status").className = `status ${kind}`;
  $("#status .say").textContent = text;
}

// A button that waits for its work.
async function busy(button, work) {
  button.disabled = true;
  button.classList.add("busy", "spin");
  try { return await work(); } finally {
    button.classList.remove("busy", "spin");
    button.disabled = !engine;
  }
}

// ------------------------------------------------------------ recordings --
const LANE = 36, GLOSS = 23, AXIS = 22, HEAD = 20;

class Wave {
  // lanes: [{chan: index, who}] or [{row: {title, anns}}]
  constructor(box, rec, lanes, { events = [], caption, view } = {}) {
    this.rec = rec;
    this.lanes = lanes;
    this.events = events;
    this.end = rec.end;
    this.view = view || [0, rec.end];
    this.edges = rec.chans.map((_, i) => {
      const at = [], lv = [];
      let last = -1;
      for (let k = 0; k < rec.t.length; k++) {
        const v = (rec.v[k] >> i) & 1;
        if (v !== last) { at.push(rec.t[k]); lv.push(v); last = v; }
      }
      return { at, lv };
    });
    this.top = events.length ? HEAD : 6;
    const height = this.top + lanes.reduce((h, l) => h + (l.row ? GLOSS : LANE), 0) + AXIS;
    const labels = el("div", { className: "labels" });
    labels.style.paddingTop = `${this.top}px`;
    for (const l of lanes) {
      const d = l.row ? el("div", { className: "gloss" }, l.row.title)
        : el("div", {}, el("span", { className: "clip" }), el("span", {}, el("b", {}, rec.chans[l.chan].name),
          el("br"), el("span", { className: "who" }, l.who ?? rec.chans[l.chan].pin)));
      d.style.height = `${l.row ? GLOSS : LANE}px`;
      if (!l.row) d.firstChild.style.background = LEADS[l.chan % 8];
      labels.append(d);
    }
    this.canvas = el("canvas", { tabIndex: 0 });
    this.canvas.setAttribute("role", "img");
    this.canvas.setAttribute("aria-label", `Recording of ${rec.chans.map((c) => c.name).join(", ")}. Arrow keys move, plus and minus zoom.`);
    this.canvas.style.height = `${height}px`;
    this.height = height;
    this.at = el("span", { className: "at" });
    const tool = (text, fn) => el("button", { onclick: fn }, text);
    this.box = el("div", {},
      caption ? el("div", { className: "cap" }, caption) : null,
      el("div", { className: "lanes" }, labels, this.canvas),
      el("div", { className: "tools" }, tool("Whole recording", () => this.show(0, this.end)), tool("Zoom in", () => this.zoom(0.5)),
        tool("Zoom out", () => this.zoom(2)), el("span", {}, "Drag to move. Click the recording, then scroll to zoom."), this.at));
    box.replaceChildren(this.box);
    this.listen();
    new ResizeObserver(() => this.draw()).observe(this.canvas);
    document.fonts?.ready.then(() => this.draw());
  }

  show(a, b) {
    const least = 24;
    if (b - a < least) { const m = (a + b) / 2; a = m - least / 2; b = m + least / 2; }
    const w = Math.min(b - a, this.end);
    a = Math.max(0, Math.min(a, this.end - w));
    this.view = [a, a + w];
    this.draw();
  }

  zoom(k, x = 0.5) {
    const [a, b] = this.view, m = a + (b - a) * x;
    this.show(m - (m - a) * k, m + (b - m) * k);
  }

  listen() {
    const c = this.canvas, touches = new Map();
    const place = (e) => (e.clientX - c.getBoundingClientRect().left) / c.clientWidth;
    c.addEventListener("pointerdown", (e) => { c.setPointerCapture(e.pointerId); touches.set(e.pointerId, place(e)); });
    c.addEventListener("pointermove", (e) => {
      const x = place(e), [a, b] = this.view;
      this.at.textContent = this.time(a + (b - a) * x, b - a);
      this.cursor = x;
      const from = touches.get(e.pointerId);
      if (from === undefined) return this.draw();
      if (touches.size === 2) {
        const other = [...touches.entries()].find(([k]) => k !== e.pointerId)[1];
        this.zoom(Math.abs(from - other) / Math.max(0.02, Math.abs(x - other)), other);
      } else this.show(a - (x - from) * (b - a), b - (x - from) * (b - a));
      touches.set(e.pointerId, x);
    });
    const up = (e) => touches.delete(e.pointerId);
    c.addEventListener("pointerup", up);
    c.addEventListener("pointercancel", up);
    c.addEventListener("pointerleave", () => { this.cursor = undefined; this.at.textContent = ""; this.draw(); });
    c.addEventListener("dblclick", (e) => this.zoom(0.25, place(e)));
    c.addEventListener("wheel", (e) => {
      if (document.activeElement !== c && !e.ctrlKey && !e.metaKey) return;
      e.preventDefault();
      if (Math.abs(e.deltaX) > Math.abs(e.deltaY)) {
        const [a, b] = this.view, d = (e.deltaX / c.clientWidth) * (b - a);
        this.show(a + d, b + d);
      } else this.zoom(Math.exp(e.deltaY * 0.0022), place(e));
    }, { passive: false });
    c.addEventListener("keydown", (e) => {
      const [a, b] = this.view, d = (b - a) / 6;
      const act = { ArrowLeft: () => this.show(a - d, b - d), ArrowRight: () => this.show(a + d, b + d), "+": () => this.zoom(0.6), "=": () => this.zoom(0.6),
        "-": () => this.zoom(1.7), Home: () => this.show(0, this.end) }[e.key];
      if (act) { e.preventDefault(); act(); }
    });
  }

  time(s, span) {
    const us = (s / this.rec.rate) * 1e6, w = (span / this.rec.rate) * 1e6;
    if (w > 5e5) return `${(us / 1e6).toFixed(3)} s`;
    if (w > 2000) return `${(us / 1000).toFixed(w > 2e4 ? 1 : 2)} ms`;
    return `${us.toFixed(w > 200 ? 0 : w > 20 ? 1 : 2)} µs`;
  }

  draw() {
    const c = this.canvas, W = c.clientWidth, H = this.height, r = window.devicePixelRatio || 1;
    if (!W) return;
    if (c.width !== Math.round(W * r) || c.height !== Math.round(H * r)) { c.width = Math.round(W * r); c.height = Math.round(H * r); }
    const g = c.getContext("2d");
    g.setTransform(r, 0, 0, r, 0, 0);
    g.clearRect(0, 0, W, H);
    const [a, b] = this.view, k = W / (b - a), X = (s) => (s - a) * k;
    this.axis(g, W, H, a, b, X);
    let y = this.top;
    for (const l of this.lanes) {
      if (l.row) { this.gloss(g, l.row.anns, y, W, a, b, X); y += GLOSS; } else { this.line(g, this.edges[l.chan], LEADS[l.chan % 8], y, W, a, b, X); y += LANE; }
    }
    g.font = "600 12px Recursive, sans-serif";
    this.events.forEach(([s, text], i) => {
      const x = X(s);
      if (x < 0 || x > W) return;
      g.strokeStyle = "#0f262d"; g.setLineDash([3, 3]); g.lineWidth = 1;
      g.beginPath(); g.moveTo(x, 0); g.lineTo(x, H - AXIS); g.stroke(); g.setLineDash([]);
      // Between two lines close together there is no room: the first label goes to the left of its line.
      const w = g.measureText(text).width, next = this.events[i + 1], tight = next && X(next[0]) - x < w + 14;
      const left = (tight || x + 6 + w > W) && x - 6 - w > 0;
      if (left || !tight) { g.fillStyle = "#0f262d"; g.textAlign = left ? "right" : "left"; g.fillText(text, left ? x - 6 : x + 6, 13); }
    });
    if (this.cursor !== undefined) {
      g.strokeStyle = "rgba(15,38,45,.45)"; g.lineWidth = 1;
      g.beginPath(); g.moveTo(this.cursor * W, this.top); g.lineTo(this.cursor * W, H - AXIS); g.stroke();
    }
  }

  axis(g, W, H, a, b, X) {
    const per = this.rec.rate / 1e6, span = (b - a) / per;             // microseconds
    let step = 10 ** Math.floor(Math.log10(span / Math.max(2, W / 130)));
    while (span / step > W / 90) step *= step.toExponential()[0] === "2" ? 2.5 : 2;
    g.font = "11px Recursive, sans-serif"; g.textAlign = "center"; g.lineWidth = 1;
    for (let t = Math.ceil(a / per / step) * step; t <= b / per; t += step) {
      const x = X(t * per);
      g.strokeStyle = "#e3ebe8"; g.beginPath(); g.moveTo(x, this.top); g.lineTo(x, H - AXIS + 3); g.stroke();
      if (x < 16 || x > W - 24) continue;
      g.fillStyle = "#4a626a";
      g.fillText(step >= 1000 ? `${+(t / 1000).toFixed(3)} ms` : `${+t.toFixed(3)} µs`, x, H - 7);
    }
  }

  line(g, { at, lv }, colour, y, W, a, b, X) {
    const hi = y + 7, lo = y + LANE - 9;
    let i = upper(at, a) - 1;
    const n = upper(at, b) - i;
    g.strokeStyle = colour; g.fillStyle = colour; g.lineWidth = 1.6; g.lineJoin = "miter";
    if (n <= W * 1.2) {
      let v = lv[Math.max(0, i)];
      g.beginPath();
      g.moveTo(0, v ? hi : lo);
      for (i = Math.max(0, i) + 1; i < at.length && at[i] <= b; i++) {
        const x = X(at[i]);
        g.lineTo(x, v ? hi : lo);
        v = lv[i];
        g.lineTo(x, v ? hi : lo);
      }
      g.lineTo(Math.min(W, X(this.end)), v ? hi : lo);
      g.stroke();
      return;
    }
    // More edges than pixels: one column at a time.
    for (let x = 0; x < W; x++) {
      const s = a + ((b - a) * x) / W, e = a + ((b - a) * (x + 1)) / W;
      const j = upper(at, s), m = upper(at, e) - j;
      if (m > 0) { g.globalAlpha = m > 2 ? 0.75 : 1; g.fillRect(x, hi - 0.8, 1, lo - hi + 1.6); g.globalAlpha = 1; } else g.fillRect(x, (lv[j - 1] ? hi : lo) - 0.8, 1, 1.6);
    }
  }

  // What the wire says, under the wire, as a linguist sets a gloss under a sentence.
  gloss(g, anns, y, W, a, b, X) {
    g.font = "12.5px Recursive, sans-serif"; g.textAlign = "center"; g.lineWidth = 1;
    let last = -9;
    for (const n of anns) {
      if (n[1] < a || n[0] > b) continue;
      const x0 = X(n[0]), x1 = Math.max(X(n[1]), x0 + 1), w = x1 - x0;
      if (w < 2.5) {                                                    // too small to read
        if (x0 - last < 1) continue;
        last = x0; g.fillStyle = "#9db3ac"; g.fillRect(x0, y + 4, 1, 4);
        continue;
      }
      g.strokeStyle = "#8fa7a0";
      g.beginPath(); g.moveTo(x0 + 0.8, y + 7); g.lineTo(x0 + 0.8, y + 3.5); g.lineTo(x1 - 0.8, y + 3.5); g.lineTo(x1 - 0.8, y + 7); g.stroke();
      const from = Math.max(x0, 0), to = Math.min(x1, W), room = to - from - 3;
      const text = n.slice(3).find((t) => t.length * 6.1 < room || g.measureText(t).width <= room);
      if (!text) continue;
      const mid = (from + to) / 2;
      g.fillStyle = "#0f262d"; g.fillText(text, mid, y + 18);
      if (/^#[0-9a-f]{6}$/i.test(text)) {                               // an LED's colour, shown as one
        const t = g.measureText(text).width / 2;
        if (2 * t + 34 < room) { g.fillStyle = text; g.fillRect(mid - t - 17, y + 8.5, 11, 11); g.strokeStyle = "#0f262d"; g.strokeRect(mid - t - 17, y + 8.5, 11, 11); }
      }
    }
  }
}

const upper = (a, x) => {                                               // first index with a[i] > x
  let lo = 0, hi = a.length;
  while (lo < hi) { const m = (lo + hi) >> 1; if (a[m] > x) hi = m; else lo = m + 1; }
  return lo;
};

// ------------------------------------------------------- unknown signals --
const facts = (rows) => {
  const d = el("dl", { className: "facts" });
  for (const [k, v] of rows) if (v != null) d.append(el("dt", {}, k), el("dd", {}, v));
  return d;
};

function showInvention(r) {
  const row = (t) => ({ row: r.rec.rows.find((x) => x.title === t) || { title: t, anns: [] } });
  const lanes = [{ chan: 0, who: "core 0 and core 1, I²C" }, { chan: 1, who: "uio4, uio5" }, { row: { ...row("Address/Data").row, title: "sigrok" } },
    { chan: 2, who: "core 2, UART" }, { row: { ...row("RX").row, title: "sigrok" } },
    { chan: 3, who: "from outside, on ui3" }, { row: { title: "", anns: r.frames.filter((f) => f[3] === 3).map((f) => f.slice(0, 3).concat(f[4])) } },
    { chan: 4, who: "core 3, on uo2" }, { row: { title: "", anns: r.frames.filter((f) => f[3] === 4).map((f) => f.slice(0, 3).concat(f[4])) } }];
  r.rec.chans.forEach((c, i) => { c.name = ["SCL", "SDA", "TX", "Unknown", "Core 3"][i]; });
  new Wave($("#invent-wave"), r.rec, lanes, { events: r.events });
  const bits = (d) => d.join("");
  const said = r.heard ? r.sent.map((d, i) => `${bits(d)} ${bits(r.heard[i] || []) === bits(d) ? "" : "(all inverted: which level is called 1 cannot be seen from outside)"}`.trim()) : [];
  const seed = el("a", { href: `#invent/${r.seed}` }, String(r.seed));
  const [coding, times, ...rest] = r.protocol.replace(/ us\b/g, " µs").split(", ");
  const find = (w) => rest.find((x) => x.includes(w))?.replace(w, "").trim();
  $("#invent-result").replaceChildren(
    el("div", {}, el("h3", {}, "What was invented"), facts([["Draw", seed], ["Coding", coding + (rest.includes("constant period") ? ", constant period" : "")], ["Times", times.replace("/", " and ")],
      ["Header", find("header")?.replace("+", " + ") || "none"], ["Length", rest.find((x) => x.endsWith(" bits"))], ["Rests", find("idle")]]),
      el("h3", { style: "margin-top:1rem" }, "What the host worked out"), facts(readLearned(r.learned))),
    el("div", {}, el("h3", {}, r.ok ? "The chip speaks it" : "Not this time"),
      r.ok ? facts([["New data", said.length ? said.map((s, i) => el("div", {}, s)).reduce((a, x) => (a.append(x), a), el("div")) : null],
        ["Read back", el("span", { className: "yes" }, `${said.length} of ${said.length} frames by the inventor's own receiver`)],
        ["Contracts", el("span", { className: "yes" }, `${r.contracts.length} proved on the chip's logic`)],
        ["Other cores", el("span", { className: r.differ ? "no" : "yes" }, `${r.differ} of ${thousands(r.same)} clocks differ from a run without core 3`)],
        ["Simulated", `${thousands(r.clocks)} clocks in ${r.secs.toFixed(1)} s`]]) : el("p", { className: "no" }, r.why)),
    el("div", {}, el("h3", {}, r.src ? `The program it wrote, ${r.words} words` : "No program"), r.src ? el("pre", { innerHTML: r.src.split("\n").map(paintLine).join("\n") }) : null));
}

function readLearned(text) {
  if (!text) return [];
  const m = text.match(/^(\w+), idle (\w+), header (\[.*?\](?: or \[.*?\])*), (.*), end \[(.*?)\] us$/);
  if (!m) return [["Coding", text]];
  const run = (x) => `${x[0] === "+" ? "high" : "low"} ${(+x.slice(1)).toFixed(+x.slice(1) < 200 ? 1 : 0)}`;
  const us = (s) => (s ? s.split(" ").map(run).join(", ") + " µs" : "none");
  const codes = [...m[4].matchAll(/(\w+) = \[(.*?)\]/g)].map(([, name, s]) => [name, s]);
  const step = m[1] === "steps" && codes[0][1].match(/^(\S+) (\S+) and n times (\S+)$/);
  const kind = { pairs: "a pulse and a space for each bit", biphase: "an edge in the middle of each bit", runs: "one run for each bit", nrz: "a level for each bit",
    symbols: codes.length > 1 ? `pulses and spaces of ${codes.length} kinds` : "pulses that are all alike", steps: "a space that grows with a number" }[m[1]] || m[1];
  const heads = m[3].slice(1, -1).split("] or [");
  return [["Coding", kind], ["Rests", m[2]], ...heads.map((h, i) => [i ? (us(h) === "none" ? "or" : "or a header") : "Header", us(h)]),
    ...(step ? [["Number n", `${run(step[1])}, ${run(step[2])} + ${(+step[3]).toFixed(1)} n µs`]] : codes.map(([n, s]) => [n, us(s)])), ["End", us(m[5])]];
}

// ------------------------------------------------------ remote controls --
let remotes = [];
const hex = (b) => (b.length ? `${b.length} bits ${BigInt("0b" + b).toString(16).toUpperCase().padStart(Math.ceil(b.length / 4), "0")}` : "a repeat code");

function showRemote(r, name) {
  if (!r.rec) return $("#remote-result").replaceChildren(el("p", { className: "no" }, r.why));
  const lanes = [{ chan: 0, who: "as the receiver sees it, on ui3" }];
  if (r.rec.chans.length > 1) lanes.push({ chan: 1, who: "core 3, on uo2" }, { row: { title: "data", anns: r.marks } });
  new Wave($("#remote-wave"), r.rec, lanes, { caption: name });
  const said = r.frames.filter((f) => f), near = Object.entries(r.dev).filter(([k]) => +k <= 10).reduce((n, [, v]) => n + v, 0);
  $("#remote-result").replaceChildren(
    el("div", {}, el("h3", {}, "What the host worked out"), r.learned.startsWith("none") ? el("p", {}, "No coding fits this signal, so the program sends the times that core 3 measured, one after the other.") : facts(readLearned(r.learned))),
    el("div", {}, el("h3", {}, r.ok ? "The chip repeats it" : "Not this time"),
      r.ok ? facts([["Message", !said.length ? null : said.map((f) => el("div", {}, hex(f.bits))).reduce((a, x) => (a.append(x), a), el("div"))],
        ["Left out", said.length < r.frames.length ? `${r.frames.length - said.length} of ${r.frames.length} frames that follow no rule` : null],
        ["Times", el("span", { className: r.far ? "no" : "yes" }, `${near} of ${r.runs} within 10 % of the recording, the farthest ${Math.round(r.worst)} µs off`)],
        ["Contracts", el("span", { className: "yes" }, `${r.contracts.length} proved on the chip's logic`)],
        ["Simulated", `${thousands(r.clocks)} clocks in ${r.secs.toFixed(1)} s`]]) : el("p", { className: "no" }, r.why)),
    el("div", {}, el("h3", {}, r.src ? `The program it wrote, ${r.words} words` : "No program"), r.src ? el("pre", { innerHTML: r.src.split("\n").map(paintLine).join("\n") }) : null));
}

async function remote() {
  const x = remotes[$("#remote-pick").value], text = x ? x.raw.join(" ") : $("#remote-text").value;
  await busy($("#go-remote"), async () => {
    const note = $("#remote-note");
    note.textContent = "Listening";
    try {
      const r = await call("remote", [text], (s) => { note.textContent = { listening: "Listening", learning: "Working out the coding", proving: "Proving the program", speaking: "Speaking", "reading the chip": "Reading the chip's logic" }[s] || s; });
      showRemote(r, x ? `${x.name}, button ${x.button}` : "Your recording");
      note.textContent = "";
    } catch (e) { note.textContent = `That run stopped: ${e.message}`; }
  });
}

fetch("remotes.json").then((r) => r.json()).then((list) => {
  remotes = list;
  $("#remote-pick").replaceChildren(...list.map((x, i) => el("option", { value: i }, `${x.name}: ${x.button.replaceAll("_", " ")}`)), el("option", { value: "own" }, "Your own recording"));
  $("#remote-pick").onchange = () => { $("#remote-own").hidden = $("#remote-pick").value !== "own"; };
  return fetch("remote-demo.json").then((r) => r.json()).then((r) => { if (!$("#remote-wave").childElementCount) { $("#remote-pick").value = r.index; showRemote(r, `${list[r.index].name}, button ${list[r.index].button}`); } });
}).catch(() => {});

async function invent(seed = 1 + Math.floor(Math.random() * 999999)) {
  await busy($("#go-invent"), async () => {
    const note = $("#invent-note");
    note.textContent = "Four frames on the wire";
    try {
      const r = await call("invent", [seed], (s) => { note.textContent = { learning: "Working out the coding", proving: "Proving the program", speaking: "Speaking", "comparing the other cores": "Checking that the other cores noticed nothing", "reading the chip": "Reading the chip's logic" }[s] || s; });
      showInvention(r);
      note.textContent = "";
    } catch (e) { note.textContent = `That run stopped: ${e.message}`; }
  });
}

// ------------------------------------------------------------- workbench --
let library = [];
let now = null;
const texts = new Map();                                                // key -> edited text
let checked = null;
let newLines = new Set();

const esc = (s) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;");
function paintLine(line) {
  const at = line.indexOf(";");
  const code = at < 0 ? line : line.slice(0, at), com = at < 0 ? "" : `<span class="c-com">${esc(line.slice(at))}</span>`;
  const tint = (s) => esc(s).replace(/\[\d+\]|\b0x[0-9a-fA-F]+\b|\b\d+\b/g, (m) => `<span class="${m[0] === "[" ? "c-dly" : "c-num"}">${m}</span>`);
  let m;
  if ((m = code.match(/^(\s*)(\.\w+)(.*)$/))) return `${m[1]}<span class="c-dir">${m[2]}</span>${tint(m[3])}${com}`;
  if ((m = code.match(/^(\s*)(\w+:)(.*)$/))) return `${m[1]}<span class="c-lab">${m[2]}</span>${tint(m[3])}${com}`;
  if ((m = code.match(/^(\s*)([a-z]+)(.*)$/))) return `${m[1]}<span class="c-op">${m[2]}</span>${tint(m[3])}${com}`;
  return esc(code) + com;
}

function paint() {
  const text = $("#text").value, lines = text.split("\n");
  const bad = checked && !checked.ok ? checked.line : 0;
  let k = 0;
  const gut = [], out = [];
  lines.forEach((l, i) => {
    let mark = "";
    if (/^\s*\.timing\b/.test(l)) {
      const c = checked && checked.ok ? checked.contracts[k++] : null;
      if (c) mark = c.status === "PASS" ? '<i class="yes">✓</i> ' : '<i class="no">✗</i> ';
    }
    gut.push(`${mark}${i + 1}`);
    const cls = i + 1 === bad || (mark && mark.includes("no")) ? "l-bad" : newLines.has(i) ? "l-new" : "";
    const p = paintLine(l) || " ";
    out.push(cls ? `<span class="${cls}">${p}</span>` : p);
  });
  $("#paint").innerHTML = out.join("\n") + "\n";
  $("#gutter").innerHTML = gut.join("\n");
}

const plain = (d) => d.replace(/^\[(.*?)\] ticks = \[(.*?)\] clk/, (_, t, c) => `${t} ticks, ${c} clocks`).replace(/^\[(.*?)\] ticks/, "$1 ticks")
  .replace(/; (\d+) path\(s\) end in a blocking instruction \(not measured\)/, (_, n) => (n === "1" ? ". One other path stops to wait." : `. ${n} other paths stop to wait.`));
function showContracts() {
  const box = $("#contracts");
  if (!checked) return box.replaceChildren();
  if (!checked.ok) return box.replaceChildren(el("p", { className: "no" }, checked.line ? `Line ${checked.line}: ${checked.error}` : checked.error));
  $("#prog-words").textContent = `${checked.words} of 128 words`;
  if (!checked.contracts.length) return box.replaceChildren(el("p", { className: "note" }, "This program states no timing. Add a line such as “.timing period bit 8”."));
  box.replaceChildren(...checked.contracts.map((c) => el("div", { className: "claim" }, el("code", {}, c.spec),
    el("span", { className: c.status === "PASS" ? "yes" : "no" }, c.status === "PASS" ? "Holds on every path. " : c.status === "FAIL" ? "Broken. " : "Cannot be shown. "),
    el("span", { className: "why" }, plain(c.detail)))));
}

let timer;
async function recheck() {
  const text = $("#text").value, key = now.key;
  const r = await call("check", [text, now.name]);
  if (now.key !== key || $("#text").value !== text) return;
  checked = r;
  paint();
  showContracts();
  $("#prove").disabled = !engine || !r.ok || !r.contracts.length;
  $("#test").disabled = !engine || !r.ok;
}

function edit() {
  const text = $("#text").value;
  if (text === now.src) texts.delete(now.key); else texts.set(now.key, text);
  $("#undo").hidden = text === now.src;
  $("#proof").replaceChildren();
  checked = null;
  paint();
  clearTimeout(timer);
  timer = setTimeout(recheck, 160);
}

function open(key) {
  now = library.find((c) => c.key === key || c.name === key) || library[0];
  for (const b of document.querySelectorAll("#list button")) b.toggleAttribute("aria-current", false);
  const item = document.querySelector(`#list button[data-key="${now.key}"]`);
  item?.setAttribute("aria-current", "true");
  if (item) { const l = $("#list"), top = item.offsetTop - l.offsetTop; if (top < l.scrollTop + 30 || top > l.scrollTop + l.clientHeight - 50) l.scrollTop = top - l.clientHeight / 3; }
  newLines = new Set();
  $("#text").value = texts.get(now.key) ?? now.src;
  $("#prog-name").textContent = now.name;
  $("#prog-words").textContent = "";
  $("#undo").hidden = !texts.has(now.key);
  $("#proof").replaceChildren();
  $("#test-result").replaceChildren(testNote());
  $("#test-waves").replaceChildren();
  $(".editor").scrollTop = 0;
  $("#break").disabled = !engine;
  checked = null;
  paint();
  recheck();
}

const testNote = () => {
  const who = now.checker.includes("sigrok") ? "sigrok reads the wire." : now.checker ? "A model of the other end reads the wire." : "Drawn from a public pool by drand, written from a one-page sheet by an author without access to the tests, and shown here as it was scored.";
  return el("span", { className: "note" }, `${now.what}. ${who}`);
};

function list() {
  const want = $("#find").value.trim().toLowerCase(), box = $("#list"), groups = new Map();
  for (const c of library) {
    if (want && !`${c.name} ${c.what} ${c.group}`.toLowerCase().includes(want)) continue;
    if (!groups.has(c.group)) groups.set(c.group, []);
    groups.get(c.group).push(c);
  }
  box.replaceChildren(...[...groups].flatMap(([g, items]) => [el("h3", {}, g), ...items.map((c) => {
    const b = el("button", { onclick: () => { history.replaceState(null, "", `#p/${c.name}`); open(c.key); } }, el("b", {}, c.name), el("span", {}, c.what));
    b.dataset.key = c.key;
    if (now && c.key === now.key) b.setAttribute("aria-current", "true");
    return b;
  })]));
  if (!groups.size) box.append(el("p", { className: "note", style: "padding:.8rem" }, "No program of that name. The chip can still speak it: write one in the editor."));
}

async function prove() {
  const box = $("#proof"), text = $("#text").value;
  await busy($("#prove"), async () => {
    try {
      const r = await call("prove", [text, now.name], (s) => box.replaceChildren(el("span", { className: "note" }, s)));
      const held = r.contracts.every((c) => c.status === "PASS");
      box.replaceChildren(el("div", { className: "cores" }, ...r.cores.map((b, i) => el("div", { className: b.length || !held ? "bad" : "", title: b.join("\n") }, `core ${i}`))),
        r.ok ? el("p", {}, el("b", { className: "yes" }, "Proved. "), `Each of the ${r.instructions} instructions does on the chip's ${thousands(r.registers)} registers and ${thousands(r.gates)} gates what the contracts assume, with every pin, the host and the other cores left free. ${r.secs.toFixed(1)} s.`)
          : el("p", {}, el("b", { className: "no" }, "Not proved. "), held ? r.cores.flat().slice(0, 2).join("; ") : "A contract does not hold on the program's own paths, so there is nothing to carry over to the chip."));
    } catch (e) { box.replaceChildren(el("p", { className: "no" }, e.message)); }
  });
}

async function test() {
  const box = $("#test-result"), waves = $("#test-waves"), key = now.key;
  await busy($("#test"), async () => {
    box.replaceChildren(el("span", { className: "note" }, "Running on the chip"));
    try {
      const r = await call("run_case", [now.key, $("#text").value]);
      if (now.key !== key) return;
      box.replaceChildren(el("b", { className: r.ok ? "yes" : "no" }, r.ok ? "Passed. " : "Failed. "), `${r.detail} `,
        el("span", { className: "note" }, `${thousands(r.clocks)} clocks of the chip in ${r.secs.toFixed(1)} s.`));
      waves.replaceChildren(...r.recs.slice(0, 6).map((rec, i) => {
        const w = el("div", { className: "wave" });
        const cap = `Recording ${i + 1} of ${r.recs.length}: ` + rec.loaded.map((l) => `${l.name} in core ${l.core}`).join(", ") + (rec.cut ? ". Cut to its first part." : "");
        queueMicrotask(() => new Wave(w, rec, [...rec.chans.map((_, k) => ({ chan: k })), ...rec.rows.map((row) => ({ row: { title: row.title, anns: row.anns } }))],
          { caption: cap, view: busyPart(rec) }));
        return w;
      }));
      if (r.recs.length) requestAnimationFrame(() => waves.scrollIntoView({ block: "nearest" }));
      else waves.replaceChildren(el("p", { className: "note", style: "padding:0 var(--side)" }, "This test looks at the host side, so there is no recording to show."));
    } catch (e) { box.replaceChildren(el("span", { className: "no" }, e.message)); }
  });
}

// Open a recording where something happens.
function busyPart(rec) {
  const t = rec.t;
  if (t.length < 4) return [0, rec.end];
  const last = t[Math.min(t.length - 1, 120)], m = (last - t[1]) * 0.04 + 8;
  return [Math.max(0, t[1] - m), Math.min(rec.end, last + m)];
}

async function breakOne() {
  const r = await call("break_one", [$("#text").value]);
  if (!r) return;
  const before = $("#text").value.split("\n");
  $("#text").value = r.src;
  newLines = new Set(r.src.split("\n").map((l, i) => (l !== before[i] ? i : -1)).filter((i) => i >= 0));
  edit();
  const at = [...newLines][0] ?? 0;
  $(".editor").scrollTop = Math.max(0, at * parseFloat(getComputedStyle($("#text")).lineHeight) - 160);
  $("#test-result").replaceChildren(el("span", {}, `Line ${at + 1}: ${r.what}. `), el("span", { className: "note" }, "Do the contracts notice? Does the test?"));
}

// ----------------------------------------------------------------- start --
function start(lib) {
  library = lib;
  engine = true;
  status(`The chip is up: ${thousands(2410)} registers, four cores, ${lib.length} programs`, "on");
  $("#go-invent").disabled = $("#go-remote").disabled = false;
  list();
  route();
  if (!now) open("ws2812");
}

function route() {
  const [what, arg] = location.hash.slice(1).split("/");
  if (what === "p" && arg && engine) { open(decodeURIComponent(arg)); $("#bench").scrollIntoView(); }
  if (what === "invent" && arg && engine) invent(+arg);
  if (what === "remote" && arg && engine && remotes[+arg]) { $("#remote-pick").value = +arg; remote(); }
}

$("#go-invent").onclick = () => invent();
$("#go-remote").onclick = remote;
$("#find").oninput = list;
$("#text").oninput = () => { newLines = new Set(); edit(); };
$("#text").onkeydown = (e) => {
  if (e.key === "Tab" && !e.shiftKey && !e.ctrlKey) { e.preventDefault(); document.execCommand("insertText", false, "    "); }
};
$("#undo").onclick = () => { $("#text").value = now.src; newLines = new Set(); edit(); $("#test-result").replaceChildren(testNote()); };
$("#break").onclick = breakOne;
$("#prove").onclick = prove;
$("#test").onclick = test;
addEventListener("hashchange", route);

fetch("demo.json").then((r) => r.json()).then((r) => { if (!$("#invent-wave").childElementCount) showInvention(r); }).catch(() => {});
