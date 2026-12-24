/* The film: one strip of recording paper, from an unknown signal to the layout.
   draw(t) paints the frame at t seconds; render.py steps it, a browser plays it.
   SPDX-License-Identifier: Apache-2.0 */
"use strict";
const W = 1920, H = 1080, LENGTH = 125;
const MAT = "#cfdcd8", MATD = "#b4c7c1", PAPER = "#fff", INK = "#0f262d", SOFT = "#4a626a", RULE = "#8fa7a0", FAINT = "#e3ebe8", GO = "#f7c81e", GOOD = "#0a6b4c";
const LEAD = { SCL: "#20282b", SDA: "#7a4a21", TX: "#c32b1f", line: "#d06a00", out: "#1c5fb8" };
const g = document.getElementById("c").getContext("2d", { alpha: false });
const I = DATA.invented, US = 60;                                   // clocks in a microsecond
const lanes = Object.fromEntries(I.lanes.map(l => [l.name, l]));

// ---------------------------------------------------------------- time --
const clamp = (x, a = 0, b = 1) => Math.min(b, Math.max(a, x));
const lin = (t, a, b) => clamp((t - a) / (b - a));
const io = x => x * x * (3 - 2 * x);
const ease = (t, a, b) => io(lin(t, a, b));
const mix = (a, b, x) => a + (b - a) * x;
const zoom = (a, b, x) => a * Math.pow(b / a, x);                   // even to the eye
const within = (t, a, b, d = 0.3) => ease(t, a, a + d) * (1 - ease(t, b - d, b));

// ---------------------------------------------------------------- pencil --
function text(s, x, y, size, o = {}) {
  const { w = 450, c = INK, a = 1, al = "left", mono = false } = o;
  if (a <= 0) return 0;
  g.globalAlpha = a; g.fillStyle = c; g.textAlign = al; g.textBaseline = "alphabetic";
  g.font = `${w} ${size}px ${mono ? "RecMono" : "Rec"}`;
  g.fillText(s, x, y);
  const m = g.measureText(s).width;
  g.globalAlpha = 1;
  return m;
}
/* Words are printed from left to right, as the pen would. */
function title(t, a, b, lines, o = {}) {
  const { x = 112, y = 150, size = 84, w = 850, lead = 1.06, c = INK, speed = 2600 } = o;
  if (t < a || t > b) return;
  const gone = ease(t, b - 0.25, b);
  lines.forEach((s, i) => {
    const from = a + i * 0.28, wide = (t - from) * speed;
    if (wide <= 0) return;
    g.save(); g.beginPath(); g.rect(x - 10, y + i * size * lead - size, wide, size * 1.4); g.clip();
    text(s, x, y + i * size * lead, size, { w, c, a: 1 - gone });
    g.restore();
  });
}
function line(x1, y1, x2, y2, c = INK, w = 2, dash) {
  g.strokeStyle = c; g.lineWidth = w; g.setLineDash(dash || []);
  g.beginPath(); g.moveTo(x1, y1); g.lineTo(x2, y2); g.stroke(); g.setLineDash([]);
}
function mat() {
  g.fillStyle = MAT; g.fillRect(0, 0, W, H);
  g.strokeStyle = "rgba(143,167,160,.22)"; g.lineWidth = 1;
  g.beginPath();
  for (let x = 48.5; x < W; x += 96) { g.moveTo(x, 0); g.lineTo(x, H); }
  for (let y = 36.5; y < H; y += 96) { g.moveTo(0, y); g.lineTo(W, y); }
  g.stroke();
}
/* The paper, moved by `feed` pixels: ruled every 80, punched along both edges. */
function paper(y, h, feed = 0, a = 1) {
  g.globalAlpha = a;
  g.fillStyle = PAPER; g.fillRect(0, y, W, h);
  g.strokeStyle = FAINT; g.lineWidth = 2; g.beginPath();
  for (let x = -((feed % 80) + 80) % 80; x < W; x += 80) { g.moveTo(x, y + 34); g.lineTo(x, y + h - 34); }
  g.stroke();
  g.fillStyle = MATD;
  for (let x = 20 - ((feed % 40) + 40) % 40; x < W + 20; x += 40)
    for (const yy of [y + 17, y + h - 17]) { g.beginPath(); g.arc(x, yy, 5.5, 0, 7); g.fill(); }
  g.fillStyle = INK; g.fillRect(0, y - 3, W, 3); g.fillRect(0, y + h, W, 3);
  g.globalAlpha = 1;
}
/* One pin: time `at` is at x = `x0`, `k` pixels per unit; drawn between `from` and `to` (pixels) up to time `until`. */
function wave(l, x0, at, k, y, amp, c, o = {}) {
  const { from = 0, to = W, until = Infinity, w = 4, a = 1 } = o;
  if (a <= 0) return;
  const X = e => x0 + (e - at) * k, end = Math.min(to, X(until));
  let lo = 0, hi = l.edges.length;
  while (lo < hi) { const m = (lo + hi) >> 1; if (X(l.edges[m]) < from) lo = m + 1; else hi = m; }
  let v = l.start ^ (lo & 1);
  const Y = v => y - (v ? amp : 0);
  if (end <= from) return;
  g.globalAlpha = a; g.strokeStyle = c; g.lineWidth = w; g.lineJoin = "miter"; g.beginPath(); g.moveTo(from, Y(v));
  for (; lo < l.edges.length; lo++) {
    const x = X(l.edges[lo]);
    if (x > end) break;
    g.lineTo(x, Y(v)); v ^= 1; g.lineTo(x, Y(v));
  }
  g.lineTo(end, Y(v)); g.stroke(); g.globalAlpha = 1;
  return Y(v);
}
function bracket(x1, x2, y, c = RULE, a = 1) {
  g.globalAlpha = a; g.strokeStyle = c; g.lineWidth = 2; g.beginPath();
  g.moveTo(x1 + 2, y - 7); g.lineTo(x1 + 2, y); g.lineTo(x2 - 2, y); g.lineTo(x2 - 2, y - 7); g.stroke(); g.globalAlpha = 1;
}
function tick(x, y, s, a = 1) {
  g.globalAlpha = a; g.strokeStyle = GOOD; g.lineWidth = s / 5; g.lineJoin = "round"; g.lineCap = "round";
  g.beginPath(); g.moveTo(x, y - s * 0.32); g.lineTo(x + s * 0.32, y); g.lineTo(x + s * 0.95, y - s * 0.78); g.stroke();
  g.lineCap = "butt"; g.globalAlpha = 1;
}
function tag(s, x, y, size, a = 1, o = {}) {                         // a line of a program, marked
  g.globalAlpha = a; g.font = `560 ${size}px RecMono`;
  const m = g.measureText(s).width;
  g.fillStyle = GO; g.fillRect(x, y - size * 1.05, m + size * 0.9, size * 1.5);
  g.globalAlpha = 1;
  text(s, x + size * 0.45, y, size, { w: 560, mono: true, a, ...o });
  return m + size * 0.9;
}

// ---------------------------------------------------------------- scenes --
const NAMES = { SCL: ["SCL", "cores 0 and 1"], SDA: ["SDA", "I²C to each other"], TX: ["UART", "core 2"], line: ["Unknown", "from outside"], out: ["Core 3", "its own pin"] };
const ROW = { SCL: 0, SDA: 1, TX: 2, line: 3, out: 4 };
const LABELS = 300, TOP = 262, TALL = 724, PITCH = 118;           // the strip with five pins on it

/* 0 to 42 s: the signal is drawn, the other cores come into view, then one frame close up. */
const A1 = 8, B1 = 21, C1 = 42;
const F = I.said[0].map(x => x / US), L = lanes.line.edges.map(x => x / US);
const frame1 = L.filter(x => x < F[1] + 5);
const PULSES = frame1.slice(0, -1).map((x, i) => ({ a: x, b: frame1[i + 1], hi: !(i & 1), n: i }));
function opening(t) {
  // how far the pen is, how big a microsecond is, and where on the screen the pen writes
  const now = t < A1 ? mix(-60, F[1] + 30, lin(t, 0.4, A1 - 0.6)) : mix(F[1] + 30, 2420, Math.pow(lin(t, A1, 18.5), 1.5));
  const big = ease(t, A1, A1 + 3.2), close = ease(t, B1 + 0.5, B1 + 2.4);
  let k = zoom(3.5, 0.575, big), pen = mix(1440, 1700, big), x0 = pen - now * k, from = mix(0, LABELS, big);
  // the close look at the first frame
  k = zoom(k, 5.0, close);
  x0 = mix(x0, 150 - (F[0] - 10) * k, close);
  if (close > 0 && close < 1) x0 = mix(pen - now * zoom(3.5, 0.575, big), 150 - (F[0] - 10) * 5.0, close);
  from = mix(from, 0, close);
  const h = mix(mix(330, TALL, big), 300, close), y = mix(mix(560, TOP, big), 250, close);
  paper(y, h, -x0, ease(t, 0, 0.4));
  const five = ease(big, 0.72, 1) * (1 - ease(t, B1, B1 + 0.6));
  const rowY = n => mix(560, TOP, big) + 128 + ROW[n] * PITCH;
  if (five > 0) for (const n of ["SCL", "SDA", "TX"]) {
    wave(lanes[n], x0, 0, k / US, rowY(n), 58, LEAD[n], { from, until: now * US, w: 2.5, a: five });
    if (n !== "SCL") for (const [a, b, s] of n === "TX" ? I.uart : I.i2c) {
      const xa = x0 + a / US * k, xb = x0 + b / US * k;
      if (!(n === "TX" ? s.length === 1 && b - a > 1200 : /^[0-9A-F]{2}$/.test(s)) || xa < from || b / US > now) continue;
      text(s === " " ? "␣" : s, (xa + xb) / 2, rowY(n) + 28, 21, { al: "center", mono: true, c: SOFT, a: five * lin(big, 0.75, 1) });
    }
  }
  if (five > 0) wave(lanes.out, x0, 0, k / US, rowY("out"), 58, LEAD.out, { from, until: now * US, w: 4, a: five });
  const ly = mix(mix(y + 235, rowY("line"), big), y + 205, close), amp = mix(mix(140, 58, big), 110, close);
  const yp = wave(lanes.line, x0, 0, k / US, ly, amp, LEAD.line, { from, until: now * US, w: mix(mix(6, 4, big), 6, close) });
  if (close === 0) { g.fillStyle = LEAD.line; g.beginPath(); g.arc(Math.min(pen, x0 + now * k), yp, mix(13, 8, big), 0, 7); g.fill(); }
  // core 3 notes the time of every edge
  if (t > A1 + 3 && close < 1) {
    g.globalAlpha = five; g.fillStyle = INK;
    for (const e of L) { const x = x0 + e * k; if (e < now && x > from) { g.beginPath(); g.moveTo(x, ly + 9); g.lineTo(x - 4, ly + 20); g.lineTo(x + 4, ly + 20); g.fill(); } }
    g.globalAlpha = 1;
  }
  if (five > 0) {
    g.globalAlpha = five; g.fillStyle = PAPER; g.fillRect(0, y + 34, LABELS - 6, h - 68); line(LABELS - 6, y + 34, LABELS - 6, y + h - 34, MATD, 2); g.globalAlpha = 1;
    for (const n in NAMES) {
      const yy = rowY(n);
      g.globalAlpha = five; g.fillStyle = LEAD[n]; g.fillRect(40, yy - 52, 13, 36); g.globalAlpha = 1;
      text(NAMES[n][0], 68, yy - 28, 30, { w: 720, a: five }); text(NAMES[n][1], 68, yy + 2, 22, { c: SOFT, a: five });
    }
  }
  title(t, 0.9, A1 - 0.1, ["Nobody has ever used", "this protocol."], { y: 215, size: 112 });
  title(t, 4.2, A1 - 0.1, ["A random number generator has just made it up."], { y: 470, size: 46, w: 480 });
  title(t, A1 + 1, A1 + 6.4, ["Polyglot is a chip with four small processors.", "Three of them are busy talking I²C and UART."], { y: 130, size: 62 });
  title(t, A1 + 6.5, B1 + 0.2, ["The fourth listens to the unknown signal", "and writes down when each edge comes."], { y: 130, size: 62 });
  title(t, A1 + 3.4, B1 - 0.2, ["Everything on this paper was recorded from the chip’s Verilog, clock by clock."], { y: 1042, size: 30, w: 450 });
  title(t, B1 + 1.4, B1 + 8.9, ["From the edges alone the host works out the code."], { y: 160, size: 62 });
  title(t, B1 + 9, C1 - 0.1, ["Then it writes a program for core 3."], { y: 160, size: 62 });
  if (t > B1 + 2.4) {
    // times over the pulses, then what they mean
    const X = u => x0 + u * k, sweep = mix(0, F[1] + 40, lin(t, B1 + 2.5, B1 + 4.6)), mean = mix(0, F[1] + 40, lin(t, B1 + 5.2, B1 + 7.4));
    for (const p of PULSES) {
      if (p.a < sweep && p.hi) text((p.b - p.a).toFixed(1), (X(p.a) + X(p.b)) / 2, ly - amp - 16, 22, { al: "center", mono: true, c: SOFT });
      if (p.a < mean && p.n % 2 === 0) {
        const q = PULSES[p.n + 1], end = q ? q.b : p.b + 8;
        bracket(X(p.a), X(end), ly + 26, RULE);
        text(p.n === 0 ? "header" : p.b - p.a > 15 ? "1" : "0", (X(p.a) + X(end)) / 2, ly + 58, p.n === 0 ? 24 : 32, { al: "center", w: 700, mono: p.n > 0 });
      }
    }
    // the facts
    const facts = [["header", "61 µs high, 18.5 µs low"], ["a 1", "22.5 µs high"], ["a 0", "7.9 µs high"], ["then", "7.9 µs low"], ["frame", "10 bits"]];
    facts.forEach(([a, b], i) => {
      const v = ease(t, B1 + 6 + i * 0.45, B1 + 6.4 + i * 0.45), yy = 672 + i * 62;
      text(a, 120, yy, 34, { c: SOFT, a: v }); text(b, 262, yy, 34, { w: 620, a: v });
    });
    listing(t, B1 + 9.4, 744, 648);
  }
}
const CODE = I.src.split("\n").filter(s => s.trim() && !s.startsWith(";"));
function listing(t, from, x, y) {
  const n = Math.ceil(CODE.length / 3), wide = [506, 324, 300], pitch = Math.min(27.5, (1062 - y) / (n - 1));
  let shown = Math.max(0, (t - from) * 95);                          // characters typed so far
  CODE.forEach((s, i) => {
    if (shown <= 0) return;
    const part = s.trim().slice(0, Math.ceil(shown)); shown -= s.trim().length;
    const col = Math.floor(i / n), xx = x + wide.slice(0, col).reduce((a, b) => a + b, 0), yy = y + (i % n) * pitch;
    const indent = /^\s/.test(s) ? 22 : 0;
    if (s.startsWith(".timing")) { g.fillStyle = GO; g.font = "520 21px RecMono"; g.fillRect(xx - 6, yy - 20, g.measureText(part).width + 12, 27); }
    text(part, xx + indent, yy, 21, { mono: true, w: s.startsWith(".timing") ? 560 : s.trim().endsWith(":") ? 700 : 420 });
  });
}

/* 42 to 65 s: one contract, and what stands behind it. */
const D1 = 65;
const spokenOne = (() => {                                           // a long pulse of core 3's own frame: a 1
  const e = lanes.out.edges;
  for (let i = 3; i < e.length; i++) if ((lanes.out.start ^ (i & 1)) === 0 && e[i + 1] - e[i] > 1200 && e[i + 1] - e[i] < 1500) return [e[i], e[i + 1]];
})();
const CONTRACT = CODE.find(s => s.startsWith(".timing after bit space1"));
const STEPS = CODE.slice(CODE.findIndex(s => s.startsWith("bit:")), CODE.findIndex(s => s.startsWith("space1:")))   // the way of a 1 through the program
  .filter(s => !s.trim().endsWith(":")).map(s => [s.trim().replace(/ side \d/, "").replace(/^(?!nop)(.*) \[\d+\]$/, "$1"), 1 + +(s.match(/\[(\d+)\]/) || [0, 0])[1]]);
const TICKS = STEPS.reduce((a, s) => a + s[1], 0);
const VERILOG = ["if (go && !stall) begin", "  dly <= idly;", "end else if (tick &&", "    !exec_valid &&", "    dly != 5'd0) begin", "  dly <= dly - 5'd1;", "end"];
function contract(t) {
  const up = ease(t, C1 + 8.4, C1 + 9.6);
  const y = mix(330, 210, up), h = mix(300, 230, up), k = 50 / US, x0 = 400, dy = y + h - 74;
  paper(y, h, 130);
  const pw = (spokenOne[1] - spokenOne[0]) * k;
  wave(lanes.out, x0, spokenOne[0], k, dy, mix(120, 86, up), LEAD.out, { w: 6 });
  title(t, C1 + 0.2, C1 + 8.3, ["Each program states its own timing."], { y: 160, size: 66 });
  const v = ease(t, C1 + 1.4, C1 + 1.8);
  if (up < 1) {
    const off = 1 - ease(t, C1 + 8.1, C1 + 8.4), m = tag(CONTRACT, 116, 262, 40, v * off);
    text(`a 1 is high for exactly ${TICKS} ticks`, 116 + m + 36, 262, 40, { a: ease(t, C1 + 2.2, C1 + 2.7) * off });
  }
  // the path through the program, tick for tick under the pulse
  let x = x0;
  STEPS.forEach(([s, n], i) => {
    const w = pw * n / TICKS, a = ease(t, C1 + 3.4 + i * 0.42, C1 + 3.7 + i * 0.42), yy = y + h + 24;
    g.globalAlpha = a; g.fillStyle = i % 2 ? "#dbe7f5" : "#c4d8ef"; g.fillRect(x, yy, w, 50); g.strokeStyle = LEAD.out; g.lineWidth = 2; g.strokeRect(x, yy, w, 50); g.globalAlpha = 1;
    if (w > 120) { text(s, x + w / 2, yy + 33, 25, { mono: true, al: "center", a }); text(`${n}`, x + w / 2, yy + 84, 27, { al: "center", w: 700, a: a * (1 - up) }); }
    else {
      const lx = i ? x + w / 2 : x + w / 2 - 30;
      text(s, i ? lx - 4 : lx - 70, yy + (i ? 128 : 92), 23, { mono: true, a: a * (1 - up) }); text(`${n}`, i ? lx - 34 : lx - 104, yy + (i ? 128 : 92), 27, { w: 700, a: a * (1 - up) });
      g.globalAlpha = a * (1 - up); line(x + w / 2, yy + 52, x + w / 2, yy + (i ? 104 : 70), RULE, 2); g.globalAlpha = 1;
    }
    x += w;
  });
  title(t, C1 + 6.1, C1 + 8.4, [`${STEPS.map(s => s[1]).join(" + ")} = ${TICKS}`], { x: x0, y: 900, size: 58, w: 780 });
  title(t, C1 + 6.5, C1 + 8.4, ["The assembler checks every path through the program."], { x: x0, y: 958, size: 36, w: 450 });
  title(t, C1 + 9, D1 - 0.1, ["That it keeps this timing is proved, down to the layout."], { y: 140, size: 62 });
  // the four levels, each with a piece of itself
  const top = 640, ph = 262, w = 392, gap = 44;
  const cards = [["the program", "every path is checked"], ["the chip’s Verilog", "every step, in every state"], ["the netlist", "equal at 7,627 of 7,627 points"], ["the layout", "closes at 76.6 MHz, 60 needed"]];
  cards.forEach(([a, b], i) => {
    const from = C1 + 9.6 + i * 2.6, q = ease(t, from, from + 0.5), xx = 112 + i * (w + gap);
    if (q <= 0) return;
    g.save(); g.globalAlpha = q; g.beginPath(); g.rect(xx, top, w * q, ph); g.clip();
    g.fillStyle = PAPER; g.fillRect(xx, top, w, ph); g.restore();
    g.save(); g.beginPath(); g.rect(xx, top, w * q, ph); g.clip();
    if (i === 0) CODE.slice(CODE.findIndex(s => s.startsWith("bit:")), CODE.findIndex(s => s.startsWith("bit:")) + 8).forEach((s, j) => text(s, xx + 22, top + 44 + j * 28, 21, { mono: true, w: s.trim().endsWith(":") ? 700 : 420 }));
    if (i === 1) VERILOG.forEach((s, j) => text(s, xx + 22, top + 42 + j * 32, 22, { mono: true }));
    if (i === 2 && window.NETLIST) NETLIST.slice(0, 11).forEach((s, j) => text(s, xx + 18, top + 30 + j * 22, 15.5, { mono: true, c: SOFT }));
    if (i === 3 && pictures.crop) g.drawImage(pictures.crop, 0, 0, w * 2, ph * 2, xx, top, w, ph);
    g.restore();
    g.globalAlpha = q; g.strokeStyle = INK; g.lineWidth = 3; g.strokeRect(xx, top, w * q, ph); g.globalAlpha = 1;
    const r = ease(t, from + 0.7, from + 1.1);
    text(a, xx, top + ph + 48, 33, { w: 760, a: r }); text(b, xx, top + ph + 84, 23.5, { c: SOFT, a: r });
    tick(xx + w - 44, top + ph + 48, 40, r);
  });
}

/* 65 to 80 s: the program goes into core 3, which speaks. */
const R1 = 80;
function speaking(t) {
  const now = mix(2230, 3840, lin(t, D1 + 0.2, D1 + 8)), k = 0.86, pen = 1780, x0 = pen - 3840 * k;
  const y = TOP, h = TALL, from = LABELS, X = u => x0 + u * k;
  paper(y, h, -x0);
  const rowY = n => y + 128 + ROW[n] * PITCH;
  for (const n of ["SCL", "SDA", "TX", "line", "out"]) wave(lanes[n], x0, 0, k / US, rowY(n), 58, LEAD[n], { from, until: now * US, w: n === "line" || n === "out" ? 4.5 : 2.5 });
  for (const [a, b, s] of I.uart) if (s.length === 1 && b - a > 1200 && b / US < now && X(a / US) > from) text(s === " " ? "␣" : s, X((a + b) / 2 / US), rowY("TX") + 28, 21, { al: "center", mono: true, c: SOFT });
  for (const [a, b, s] of I.i2c) if (/^[0-9A-F]{2}$/.test(s) && b / US < now && X(a / US) > from) text(s, X((a + b) / 2 / US), rowY("SDA") + 28, 21, { al: "center", mono: true, c: SOFT });
  I.events.forEach(([s, c], i) => {
    const x = X(c / US);
    if (c / US > now) return;
    line(x, y - 34, x, y + h - 34, INK, 2.5, [9, 7]);
    text(i ? "the program is in core 3" : "four frames heard", x + (i ? 12 : -12), y - 16, 25, { w: 620, al: i ? "left" : "right" });
  });
  I.spoke.forEach(([a, b], i) => {
    if (b / US > now) return;
    const v = ease(now, b / US, b / US + 25);
    bracket(X(a / US), X(b / US), rowY("out") + 22, RULE, v);
    const s = I.heard[i].join("");
    text(s, X((a + b) / 2 / US) - 12, rowY("out") + 54, 27, { al: "center", mono: true, w: 620, a: v }); tick(X((a + b) / 2 / US) + 82, rowY("out") + 53, 24, v);
  });
  g.fillStyle = PAPER; g.fillRect(0, y + 34, LABELS - 6, h - 68); line(LABELS - 6, y + 34, LABELS - 6, y + h - 34, MATD, 2);
  for (const n in NAMES) {
    const yy = rowY(n);
    g.fillStyle = LEAD[n]; g.fillRect(40, yy - 52, 13, 36);
    text(NAMES[n][0], 68, yy - 28, 30, { w: 720 }); text(NAMES[n][1], 68, yy + 2, 22, { c: SOFT });
  }
  title(t, D1 + 0.2, D1 + 4.9, ["The program goes into core 3", "while the other cores keep talking."], { y: 110, size: 62 });
  title(t, D1 + 5, D1 + 9.9, ["It sends data that it has never heard,", "and the inventor’s own receiver reads it."], { y: 110, size: 62 });
  title(t, D1 + 10, R1 - 0.1, ["200 protocols drawn at random:", "200 learned, proved, spoken and read."], { y: 110, size: 62 });
  title(t, D1 + 8.6, R1 - 0.1, [`On the pins of cores 0, 1 and 2 not one of ${I.clocks.toLocaleString("en-US")} clocks is different from a run without core 3.`], { y: 1032, size: 32, w: 450 });
}

/* 80 to 90 s: real remote controls. */
const E1 = 90;
function remotes(t) {
  const y0 = 262, h = 726, x0 = 480, x1 = 1850, row = 54.5;
  paper(y0, h, 0, ease(t, R1, R1 + 0.3));
  DATA.remotes.forEach((r, i) => {
    const y = y0 + 66 + i * row, a = R1 + 0.35 + i * 0.2, k = (x1 - x0) / r.span, v = ease(t, a, a + 0.3);
    text(r.name.replace("Maerklin", "Märklin"), 60, y + 19, 29, { w: 640, a: v });
    wave(r.lanes[0], x0, 0, k, y + 13, 15, LEAD.line, { from: x0, to: x0 + (x1 - x0) * lin(t, a, a + 1.5), w: 2.4, a: v });
    wave(r.lanes[1], x0, 0, k, y + 34, 15, LEAD.out, { from: x0, to: x0 + (x1 - x0) * lin(t, a + 2.1, a + 3.6), w: 2.4, a: ease(t, a + 2.05, a + 2.15) });
  });
  title(t, R1 + 0.2, R1 + 4.7, ["Then we gave it real remote controls:", "one press of one button."], { y: 110, size: 62 });
  title(t, R1 + 4.8, E1 - 0.1, REAL, { y: 110, size: 62 });
  const v = within(t, R1 + 0.6, E1 + 1, 0.3);
  g.globalAlpha = v; g.fillStyle = LEAD.line; g.fillRect(112, 1014, 26, 8); g.fillStyle = LEAD.out; g.fillRect(560, 1014, 26, 8); g.globalAlpha = 1;
  text("what the receiver showed", 150, 1028, 30, { c: SOFT, a: v }); text("what the chip says", 598, 1028, 30, { c: SOFT, a: v });
}
const REAL = ["8,106 recordings from 739 remotes:", "99 % learned, proved and said back."];

/* 90 to 103 s: the library. */
const F1 = 103;
const WALL = DATA.library.map((r, i) => ({ ...r, i, rnd: Math.abs(Math.sin(i * 127.1 + 3.7) * 43758.5453) % 1 }));
function wall(t) {
  const cols = 9, cw = 190, ch = 58.5, x0 = 112, y0 = 232, pick = ease(t, E1 + 5.4, E1 + 6.2);
  for (const r of WALL) {
    const x = x0 + (r.i % cols) * cw, y = y0 + Math.floor(r.i / cols) * ch;
    const a = E1 + 0.4 + (r.i % cols) * 0.11 + Math.floor(r.i / cols) * 0.09 + r.rnd * 0.3, q = ease(t, a, a + 1.1);
    if (q <= 0) continue;
    const drawn = r.round === 3;
    if (drawn && pick > 0) { g.globalAlpha = pick; g.fillStyle = GO; g.fillRect(x - 7, y - 21, cw - 6, ch - 4); g.globalAlpha = 1; }
    const dim = drawn ? 1 : 1 - 0.5 * pick;
    text(r.name.replace(/_/g, " "), x, y - 3, 17.5, { w: 600, a: dim * lin(q, 0, 0.3) });
    r.lanes.slice(0, 1).forEach(l => wave(l, x, 0, (cw - 22) / r.span, y + 24, 16, Object.values(LEAD)[r.i % 5], { from: x, to: x + (cw - 22) * q, w: 1.7, a: dim }));
  }
  title(t, E1 + 0.2, E1 + 5.3, ["126 programs so far, from Morse code", "to USB, CAN FD and 10BASE-T."], { y: 100, size: 62 });
  title(t, E1 + 5.4, F1 - 0.1, ["18 of them were drawn by lot and programmed by AI agents", "that had only the manual. All 18 worked on the first run."], { y: 100, size: 55 });
}

/* 103 to 113 s: the board. */
const G1 = 113;
function bench(t) {
  title(t, F1 + 0.2, G1 - 0.1, ["The same programs on an FPGA board"], { y: 140, size: 70 });
  title(t, F1 + 1.2, G1 - 0.1, ["Basys 3 at 60 MHz, read by a logic analyser and by sigrok, 16 and 17 December 2026"], { y: 200, size: 34, w: 450 });
  const X0 = 330, X1 = 1840, hs = [136, 164, 246, 136];
  let y = 252;
  DATA.board.forEach((b, i) => {
    const h = hs[i], q = lin(t, F1 + 0.9 + i * 0.9, F1 + 3.1 + i * 0.9), k = (X1 - X0) / b.span;
    paper(y, h, 0, ease(t, F1 + 0.3 + i * 0.25, F1 + 0.7 + i * 0.25));
    const v = ease(t, F1 + 0.6 + i * 0.25, F1 + 1 + i * 0.25), n = b.lanes.length, room = h - 68 - 30;
    text(b.name, 60, y + h / 2 - 2, 40, { w: 800, a: v }); text(b.what, 60, y + h / 2 + 32, 24, { c: SOFT, a: v });
    b.lanes.forEach((l, j) => {
      const yy = y + 34 + room * (j + 1) / n - 4;
      if (n > 1) text(l.name, X0 - 16, yy - 4, 19, { al: "right", c: SOFT, a: v });
      wave(l, X0, 0, k, yy, room / n - 12, ["#d06a00", "#1c5fb8", "#7a4a21", "#1e8040"][n > 1 ? j : i % 4], { from: X0, to: X1, until: b.span * q, w: 3 });
    });
    for (const [p, r, s] of b.anns) if (r < b.span * q) { bracket(X0 + p * k, X0 + r * k, y + h - 47); text(s, X0 + (p + r) / 2 * k, y + h - 52 + 22, 21, { al: "center", mono: true, w: 600 }); }
    y += h + 24;
  });
}

/* 113 to 125 s: the layout. */
const pictures = {};
function layout(t) {
  const L = pictures.layers;
  g.fillStyle = "#0b1a1e"; g.fillRect(0, 0, W, H);
  if (L) {
    const z = zoom(2.9, 1.0, ease(t, G1, G1 + 7.5)), w = 1696 * z, h = w * L[0].height / L[0].width;
    const cx = mix(0.70, 0.5, ease(t, G1, G1 + 7.5)), cy = mix(0.62, 0.5, ease(t, G1, G1 + 7.5));
    const px = W / 2 - w * cx, py = mix(H / 2, 440, ease(t, G1 + 3, G1 + 7.5)) - h * cy;
    L.forEach((p, i) => { const a = i === 0 ? 1 : ease(t, G1 + 0.3 + i * 0.62, G1 + 0.9 + i * 0.62); if (a > 0) { g.globalAlpha = a; g.drawImage(p, px, py, w, h); } });
    g.globalAlpha = 1;
  }
  const v = ease(t, G1 + 7, G1 + 7.8);
  title(t, G1 + 7, LENGTH + 9, ["Polyglot"], { y: 912, size: 92, c: "#fff" });
  text("34,417 cells and four SRAMs on 8x4 Tiny Tapeout tiles, IHP 130 nm", 112, 966, 32, { c: "#cfdcd8", a: v });
  g.font = "760 42px Rec";
  const url = "as5161.github.io/tt-polyglot", uw = g.measureText(url).width;
  g.globalAlpha = v; g.fillStyle = GO; g.fillRect(1808 - uw - 48, 838, uw + 48, 84); g.globalAlpha = 1;
  text(url, 1808 - uw - 24, 894, 42, { w: 760, a: v });
  text("run the chip in your browser", 1808, 966, 32, { c: "#cfdcd8", a: v, al: "right" });
  // which layer is being laid down
  const at = Math.min(5, Math.max(0, Math.floor((t - G1 - 0.6) / 0.62))), cap = within(t, G1 + 0.2, G1 + 5.4);
  if (cap > 0) {
    g.globalAlpha = cap; g.fillStyle = "#0b1a1e"; g.fillRect(112, 900, 800, 108); g.globalAlpha = 1;
    text("The layout that goes to the fab", 140, 948, 34, { w: 760, c: "#fff", a: cap });
    text(["transistors", "gates", "metal 1", "metal 2", "metal 3", "metal 4, with the power straps"][at], 140, 988, 28, { c: "#cfdcd8", a: cap });
  }
  const end = ease(t, LENGTH - 0.6, LENGTH); if (end > 0) { g.globalAlpha = end; g.fillStyle = "#0b1a1e"; g.fillRect(0, 0, W, H); g.globalAlpha = 1; }
}

const SCENES = [[0, C1, opening], [C1, D1, contract], [D1, R1, speaking], [R1, E1, remotes], [E1, F1, wall], [F1, G1, bench], [G1, LENGTH + 1, layout]];
function draw(t) {
  g.globalAlpha = 1; mat();
  for (const [a, b, f] of SCENES) if (t >= a && t < b) f(t);
}
window.CUTS = SCENES.map(([a, b]) => [a, Math.min(b, LENGTH)]);

const image = src => new Promise(r => { const i = new Image(); i.onload = () => r(i); i.onerror = () => r(null); i.src = src; });
window.ready = (async () => {
  await Promise.all(["850 80px Rec", "450 30px Rec", "420 20px RecMono", "700 20px RecMono"].map(f => document.fonts.load(f)));
  const layers = await Promise.all([0, 1, 2, 3, 4, 5].map(i => image(`layer${i}.png`)));
  pictures.layers = layers.every(Boolean) ? layers : null;
  pictures.crop = await image("crop.jpg");
  draw(0);
})();
if (!navigator.webdriver) ready.then(() => { const s = performance.now(); (function go() { draw(((performance.now() - s) / 1000) % LENGTH); requestAnimationFrame(go); })(); });

/* What happens when, for sound.py: [seconds, what, how high or how long]. */
function cues() {
  const out = [], put = (t, what, v = 0) => out.push([+t.toFixed(4), what, v]);
  const first = t => 0.4 + (A1 - 1) * (t + 60) / (F[1] + 90);
  frame1.forEach((e, i) => put(first(e), "edge", i % 2));
  L.filter(e => e > F[1] + 30 && e < 2420).forEach((e, i) => put(A1 + 10.5 * Math.pow((e - F[1] - 30) / (2390 - F[1]), 1 / 1.5), "far", i % 2));
  PULSES.filter(p => p.hi).forEach(p => { put(B1 + 2.5 + 2.1 * p.a / (F[1] + 40), "edge", 1); put(B1 + 5.2 + 2.2 * p.a / (F[1] + 40), p.b - p.a > 15 ? "one" : "zero"); });
  put(B1 + 9.4, "typing", CODE.reduce((n, s) => n + s.trim().length, 0) / 95);
  STEPS.forEach((s, i) => put(C1 + 3.4 + i * 0.42, "step", i));
  put(C1 + 6.1, "good", 0);
  [0, 1, 2, 3].forEach(i => put(C1 + 10.3 + i * 2.6, "good", i));
  const said = e => D1 + 0.2 + 7.8 * (e / US - 2230) / 1610;
  lanes.out.edges.filter(e => said(e) > D1 + 0.3 && said(e) < D1 + 8).forEach((e, i) => put(said(e), "edge", i % 2));
  I.spoke.forEach(([, b], i) => put(said(b) + 0.15, "good", i));
  put(D1 + 10, "chord", 1);
  WALL.forEach(r => put(E1 + 0.4 + (r.i % 9) * 0.11 + Math.floor(r.i / 9) * 0.09 + r.rnd * 0.3, "far", r.i % 2));
  put(E1 + 5.4, "chord", 2);
  DATA.remotes.forEach((r, i) => [0, 1].forEach(j => r.lanes[j].edges.filter((_, n) => n % 3 === 0).forEach((e, n) => put(R1 + 0.35 + i * 0.2 + j * 2.1 + 1.5 * e / r.span, "far", n % 2))));
  put(R1 + 4.8, "chord", 0);
  DATA.board.forEach((b, i) => b.lanes[0].edges.filter((_, j) => j % 2 === 0).forEach((e, j) => put(F1 + 0.9 + i * 0.9 + 2.2 * e / b.span, "far", j % 2)));
  [0, 1, 2, 3, 4, 5].forEach(i => put(G1 + 0.3 + i * 0.62, "layer", i));
  put(G1 + 7, "chord", 3);
  return out.sort((a, b) => a[0] - b[0]);
}
