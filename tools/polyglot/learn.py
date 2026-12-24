"""Polyglot protocol learner: infer timing from edge_capture and synthesize .pga replay.

Takes (pin_state, 16-bit TIME) records captured by programs/edge_capture.pga,
unwraps timestamps, infers a base clock divider (timing quantum), and emits a
valid Polyglot assembly (.pga) program that replays the observed waveform.

SPDX-License-Identifier: Apache-2.0
"""
import math


def unwrap_records(recs):
    """Convert [(state, ts16), ...] into [(state, abs_cycle), ...]."""
    if not recs:
        return []
    out = [(recs[0][0], recs[0][1])]
    acc = recs[0][1]
    prev = recs[0][1]
    for state, ts in recs[1:]:
        dt = (ts - prev) & 0xFFFF
        acc += dt
        out.append((state, acc))
        prev = ts
    return out


def extract_segments(recs):
    """Return [(state, duration_cycles), ...] for all active segments after initial idle."""
    unwrapped = unwrap_records(recs)
    if len(unwrapped) < 2:
        return []
    # Skip initial startup idle record (index 0) and compute duration of each subsequent state
    segs = []
    for i in range(1, len(unwrapped) - 1):
        st = unwrapped[i][0]
        dt = unwrapped[i + 1][1] - unwrapped[i][1]
        if dt > 0:
            segs.append((st, dt))
    # Final state (held at end of capture)
    segs.append((unwrapped[-1][0], 0))
    return segs


def infer_quantum(durations, tol=4):
    """Infer the largest base tick quantum Q such that every duration is within
    +/- tol cycles of an integer multiple of Q."""
    durs = [d for d in durations if d > 0]
    if not durs:
        return 1
    d_min = min(durs)
    best_q = 1
    # Search candidate quanta from d_min down to 1
    for q in range(max(1, d_min + tol), 0, -1):
        ok = True
        for d in durs:
            k = max(1, round(d / q))
            if abs(d - k * q) > tol:
                ok = False
                break
        if ok:
            best_q = q
            break
    return best_q


def synthesize_replay(recs, name="learned_replay", out_base="uo0", n_pins=4, tol=4):
    """Synthesize a .pga program that replays the captured (state, ts16) waveform.

    Returns (pga_source_str, clkdiv, segments_in_ticks).
    """
    segs = extract_segments(recs)
    if not segs:
        raise ValueError("Not enough edge records to synthesize a replay program")

    durs = [dt for _, dt in segs[:-1]]
    clkdiv = infer_quantum(durs, tol=tol)
    tick_segs = [(st, max(1, round(dt / clkdiv))) for st, dt in segs[:-1]]
    final_state = segs[-1][0]

    lines = [
        f"; Auto-synthesized by polyglot.learn ({len(tick_segs)} active segments, clkdiv={clkdiv})",
        f".program {name}",
        f".clkdiv {clkdiv}",
        f".set    {out_base} {n_pins}",
        "    flag clr 0",
    ]
    for st, ticks in tick_segs:
        rem = ticks
        first = True
        while rem > 0:
            chunk = min(32, rem)
            dly = f" [{chunk - 1}]" if chunk > 1 else ""
            if first:
                lines.append(f"    set pins, {st}{dly}")
                first = False
            else:
                lines.append(f"    nop{dly}")
            rem -= chunk
    lines.append(f"    set pins, {final_state}")
    lines.append("    flag set 0")
    lines.append("done:")
    lines.append("    jmp done")
    return "\n".join(lines) + "\n", clkdiv, tick_segs + [(final_state, 0)]


# --- learning the protocol, not the recording ----------------------------------
# From a few captured frames, find out how bits are coded on the line and write a
# program that sends *any* data that way: the bits come from the host.  The codings
# tried, in this order:
#   biphase   every run is one or two half bits long, with an edge in every bit
#             (Manchester: RC5, DALI, ...)
#   pairs     a bit is a high and a low of which one or both depend on the bit
#             (pulse distance, pulse width: NEC, SIRC, PT2262, WS2812, ...)
#   runs      a bit is one run, long or short, of alternating level (J1850 VPW)
#   nrz       every run is a whole number of bits (UART, S.BUS, ...)
# A frame may begin with a header and end with a mark that carries no data.
F_CLK = 60_000_000
CAPTURE_DIV = 15


def capture_runs(words, clkdiv=CAPTURE_DIV):
    """Words of run_capture.pga -> [(level, clocks or None for idle)].  The first
    word is dropped: that run began before the capture did."""
    out = []
    for w in words[1:]:
        n = 0x7FFF - (w >> 1 & 0x7FFF)
        out.append((w & 1, None if n == 0x7FFF else (2 * n + 8) * clkdiv))
    return out


def frames_of(runs, gap=None):
    """Split at idle runs; a frame starts and ends with the active level.  `gap`:
    an idle run at least this long (clocks) separates frames; by default four
    times the longest active run.  The line idles at the level of the longest run."""
    idle = max(runs, key=lambda r: math.inf if r[1] is None else r[1])[0]
    act = [d for lv, d in runs if lv != idle and d is not None]
    gap = gap or 4 * max(act)
    out, cur = [], []
    for lv, d in runs:
        if lv == idle and (d is None or d >= gap):
            if cur:
                out.append(cur)
            cur = []
        elif cur or lv != idle:
            cur.append((lv, d))
    if cur and cur[-1][0] != idle:
        out.append(cur)
    return idle, [f for f in out if len(f) >= 3]


def _cluster(ds, tol=0.17, floor=60):
    """Groups of similar durations: [(mean, [members])], shortest first."""
    out = []
    for d in sorted(ds):
        if out and d - sum(out[-1]) / len(out[-1]) <= max(floor, tol * d):
            out[-1].append(d)
        else:
            out.append([d])
    return [(sum(g) / len(g), g) for g in out]


class Learned:
    """A protocol found in captured frames.  `kind` is the coding; the times are in clocks."""

    def __init__(self, kind, idle, header, zero, one, trailer, gap, skip=0):
        self.kind, self.idle, self.header, self.skip = kind, idle, header, skip
        self.zero, self.one, self.trailer, self.gap = zero, one, trailer, gap

    def __repr__(self):
        us = lambda r: " ".join(f"{'+' if lv else '-'}{d / 60:.4g}" for lv, d in r)  # noqa: E731
        return (f"{self.kind}, idle {'high' if self.idle else 'low'}, header [{us(self.header)}], 0 = [{us(self.zero)}], "
                f"1 = [{us(self.one)}], end [{us(self.trailer)}] us")

    def runs(self, bits):
        """The waveform of a frame with these data bits: [(level, clocks)], equal levels joined."""
        out = list(self.header)
        lv = 1 - self.idle
        if self.kind == "runs" and self.header:
            lv = 1 - self.header[-1][0]
        for b in bits:
            s = self.one if b else self.zero
            if self.kind == "runs":
                s = [(lv, s[0][1])]
                lv = 1 - lv
            out += s
        out += self.trailer
        joined = []
        for lv, d in out:
            if joined and joined[-1][0] == lv:
                joined[-1] = (lv, joined[-1][1] + d)
            else:
                joined.append((lv, d))
        while joined and joined[-1][0] == self.idle:
            joined.pop()
        while joined and joined[0][0] == self.idle:
            joined.pop(0)
        return joined

    def bits(self, frame):
        """Data bits of a captured frame, or None if it does not fit."""
        return _parse(self, frame)


def _same(a, b, tol=0.2, floor=90):
    return abs(a - b) <= max(floor, tol * b)


def _parse(p, frame):
    f = list(frame)
    n = len(p.header)
    if len(f) < n or any(lv != a or not _same(d, b) for (lv, d), (a, b) in zip(f, p.header)):
        return None
    f = f[n:]
    if p.kind == "biphase":
        h = p.zero[0][1]
        half = [p.idle] * p.skip                             # a first half at the idle level is not seen
        for lv, d in f:
            k = round(d / h)
            if k not in (1, 2) or not _same(d, k * h):
                return None
            half += [lv] * k
        half += [p.idle] * (len(half) & 1)
        out = []
        for a, b in zip(half[::2], half[1::2]):
            if a == b:
                return None
            out.append(int(a == p.one[0][0]))
        return out
    if p.kind == "nrz":
        t = p.zero[0][1]
        out = []
        for lv, d in f:
            k = round(d / t)
            if k < 1 or abs(d - k * t) > 0.3 * t:
                return None
            out += [int(lv == p.one[0][0])] * k
        return out
    if p.kind == "runs":
        out = []
        for lv, d in f[:len(f) - len(p.trailer)]:
            z, o = p.zero[0][1], p.one[0][1]
            if not (_same(d, z) or _same(d, o)):
                return None
            out.append(int(abs(d - o) < abs(d - z)))
        return out
    tail = 1 if p.trailer else 0
    if tail:
        if not f or not _same(f[-1][1], p.trailer[0][1]):
            return None
        f = f[:-1]
    f = f + [(p.idle, None)] * (len(f) & 1)               # the last space runs into the gap
    out = []
    for (_, a), (_, b) in zip(f[::2], f[1::2]):
        fit = [v for v, s in ((0, p.zero), (1, p.one)) if _same(a, s[0][1]) and (b is None or _same(b, s[1][1]))]
        if len(fit) != 1:
            return None
        out.append(fit[0])
    return out


def _pairs(idle, frames, head):
    """Pulse coding after `head` header runs, or None."""
    act = 1 - idle
    body = [f[head:] for f in frames]
    if any(len(f) < 3 or f[0][0] != act for f in body):
        return None
    full = [(f[i][1], f[i + 1][1]) for f in body for i in range(0, len(f) - 1, 2)]
    ca, cb = _cluster([a for a, _ in full]), _cluster([b for _, b in full])
    which = lambda c, d: min(range(len(c)), key=lambda i: abs(c[i][0] - d))  # noqa: E731
    kinds = {}
    for a, b in full:
        kinds.setdefault((which(ca, a), which(cb, b)), []).append((a, b))
    if len(kinds) != 2:
        return None
    sym = [tuple(sum(x[i] for x in v) / len(v) for i in (0, 1)) for v in kinds.values()]
    alike = _same(sym[0][0], sym[1][0])                      # the longer mark, or the longer space, is the 1
    sym.sort(key=lambda s: s[1] if alike else s[0])
    zero, one = ([(act, s[0]), (idle, s[1])] for s in sym)
    odd = [f[-1][1] for f in body if len(f) & 1]
    trailer = []
    if len(odd) == len(body) and _same(zero[0][1], one[0][1]):
        trailer = [(act, sum(odd) / len(odd))]             # all marks are alike: the last one ends the frame
    mean = [(f0, sum(f[i][1] for f in frames) / len(frames)) for i, (f0, _) in enumerate(frames[0][:head])]
    return Learned("pairs", idle, mean, zero, one, trailer, 0)


def learn(runs, gap=None):
    """The protocol behind captured runs [(level, clocks)]; raises ValueError if no coding fits."""
    idle, frames = frames_of(runs, gap)
    if len(frames) < 2:
        raise ValueError("need at least two frames")
    act = 1 - idle
    space = max(d for f in frames for _, d in f)
    tried = []
    mean = lambda head: [(frames[0][i][0], sum(f[i][1] for f in frames) / len(frames)) for i in range(head)]  # noqa: E731
    even = [h for h in range(0, 5) if all(len(f) > h + 2 for f in frames)
            and all(_same(f[i][1], frames[0][i][1]) for f in frames for i in range(h))]
    for head in even:                                        # biphase: one and two halves only
        ds = [d for f in frames for _, d in f[head:]]
        c = _cluster(ds)
        if len(c) == 2 and _same(c[1][0], 2 * c[0][0], 0.12) or len(c) == 1 and head == 0:
            h = sum(d / round(d / c[0][0]) for d in ds) / len(ds)
            for skip in (0, 1):
                p = Learned("biphase", idle, mean(head), [(1, h), (0, h)], [(0, h), (1, h)], [], 0, skip)
                if all(p.bits(f) is not None for f in frames):
                    tried.append(p)
            if tried:
                break
        if head >= 2:
            break
    if not tried:
        for head in even:
            if head & 1:
                continue
            p = _pairs(idle, frames, head)
            if p and all(p.bits(f) is not None for f in frames):
                tried.append(p)
                break
    if not tried:                                            # one run a bit
        for head in even[:3]:
            for tail in (0, 1):
                ds = [d for f in frames for _, d in f[head:len(f) - tail]]
                c = _cluster(ds)
                if len(c) == 2 and c[1][0] < 3 * c[0][0] and head:
                    p = Learned("runs", idle, mean(head), [(0, c[0][0])], [(0, c[1][0])], [], 0)
                    if all(p.bits(f) is not None for f in frames):
                        tried.append(p)
                        break
            if tried:
                break
    if not tried:                                            # whole bits
        ds = sorted(d for f in frames for _, d in f)
        t = ds[0]
        for _ in range(4):
            ks = [max(1, round(d / t)) for d in ds]
            t = sum(d * k for d, k in zip(ds, ks)) / sum(k * k for k in ks)
        if _same(ds[0], t, 0.12, 0) and all(abs(d - k * t) <= 0.3 * t for d, k in zip(ds, ks)):
            tried.append(Learned("nrz", idle, [], [(0, t)], [(1, t)], [], 0))
    if not tried:
        raise ValueError("no coding fits these frames")
    p = tried[0]
    p.gap = gap or 2 * space
    return p


class _Asm:
    """Program text; every instruction of a side-set program carries the level."""

    def __init__(self):
        self.lines, self.n = [], 0

    def label(self, name):
        self.lines.append(f"{name}:")

    def op(self, text, level=None, ticks=1):
        side = "" if level is None else f" side {level}"
        self.lines.append(f"    {text}{side}" + (f" [{ticks - 1}]" if ticks > 1 else ""))

    def hold(self, ticks, level=None, plain=96):
        """Let `ticks` ticks pass with the pin at `level` (None: as it is).  More
        than `plain` ticks take a loop on Y, which a contract cannot see through."""
        while ticks > plain:                                 # set y, then up to 256 passes of 32 ticks
            k = min(256, (ticks - 1) // 32)
            self.n += 1
            self.op(f"set y, {k - 1}", level)
            self.label(f"w{self.n}")
            self.op(f"jmp y-- w{self.n}", level, 32)
            ticks -= 1 + 32 * k
        while ticks > 0:
            self.op("nop", level, min(32, ticks))
            ticks -= min(32, ticks)


def tick_of(times):
    """The coarsest divider that keeps every time within 1 % and the shortest at 8 ticks or more."""
    for d in range(max(1, int(min(times) / 8)), 0, -1):
        if all(abs(round(t / d) * d - t) <= max(0.01 * t, 2) for t in times):
            return d
    return 1


def write_program(p, out="uo2", name="learned"):
    """The .pga source of a transmitter for a learned protocol, with its timing contracts.

    Host words per frame: number of bits - 1 (biphase: of half bits), then the
    bits, 16 in a word, the first one in bit 15: see host_words()."""
    times = [d for _, d in p.header + p.zero + p.one + p.trailer]
    div = tick_of(times)
    T = lambda d: max(1, round(d / div))                     # noqa: E731
    idle, act = p.idle, 1 - p.idle
    a, con, cfg = _Asm(), [], []
    if p.kind == "pairs":
        cfg = [f".side {out} 1"]
        a.lines.append(".wrap_target")
        a.op("pull", idle)
        a.op("mov x, osr", idle)
        a.op("out null, 16", idle)                           # the bits come in the words that follow ...
        a.op("pull ifempty", idle)                           # ... and the first of them has to be here before the first edge
        for lv, d in p.header:
            a.hold(T(d), lv)
        m0, s0, m1, s1 = (T(x) for x in (p.zero[0][1], p.zero[1][1], p.one[0][1], p.one[1][1]))
        a.label("bit")
        a.op("out y, 1", act, 2)
        a.op("jmp !y mark0", act)
        a.label("mark1")
        a.hold(m1 - 3, act, 256)
        a.label("space1")
        a.hold(s1 - 1, idle, 256)
        a.op("jmp x-- bit", idle)
        a.label("last1")
        a.op("jmp end", idle)
        a.label("mark0")
        a.hold(m0 - 3, act, 256)
        a.label("space0")
        a.hold(s0 - 1, idle, 256)
        a.op("jmp x-- bit", idle)
        a.label("end")
        for lv, d in p.trailer:
            a.hold(T(d), lv)
        a.hold(T(p.gap), idle)
        if m1 <= 256:
            con.append(f"after bit space1 {m1} {m1} !mark0")
        if m0 <= 256:
            con.append(f"after bit space0 {m0} {m0} !mark1")
        if s1 <= 256:
            con.append(f"exact space1 bit|last1 {s1}")
        if s0 <= 256:
            con.append(f"exact space0 bit|end {s0}")
    elif p.kind == "runs":                                   # one copy of the loop for each level
        cfg = [f".side {out} 1"]
        a.lines.append(".wrap_target")
        a.op("pull", idle)
        a.op("mov x, osr", idle)
        a.op("out null, 16", idle)
        a.op("pull ifempty", idle)
        for lv, d in p.header:
            a.hold(T(d), lv)
        z, o = T(p.zero[0][1]), T(p.one[0][1])
        first = 1 - p.header[-1][0] if p.header else act
        for lv in (first, 1 - first):
            a.label(f"bit{lv}")
            a.op("out y, 1", lv, 2)
            a.op(f"jmp !y short{lv}", lv)
            a.hold(o - 4, lv, 256)
            a.op(f"jmp x-- bit{1 - lv}", lv)
            a.label(f"last{lv}")
            a.op("jmp end", idle)
            a.label(f"short{lv}")
            a.hold(z - 4, lv, 256)
            a.op(f"jmp x-- bit{1 - lv}", lv)
            a.op("jmp end", idle)
            if o <= 256:
                con.append(f"after bit{lv} bit{1 - lv} {min(z, o)} {max(z, o)} !end")
        a.label("end")
        a.hold(T(p.gap), idle)
    else:
        t = T(p.zero[0][1])
        cfg = [f".out {out} 1", f".set {out} 1"]
        if p.kind == "biphase":
            cfg.append(f".linecode manchester {'thomas' if p.one[0][0] else 'ieee'}")
        a.op(f"set pins, {idle}")
        a.lines.append(".wrap_target")
        a.op("pull")
        a.op("mov x, osr")
        a.op("out null, 16")
        a.op("pull ifempty")
        for lv, d in p.header:
            a.op(f"set pins, {lv}")
            a.hold(T(d) - 1)
        a.label("bit")
        a.op("out pins, 1", ticks=t - 1)
        a.op("jmp x-- bit")
        a.label("end")
        a.op(f"set pins, {idle}")
        a.hold(T(p.gap) - 1)
        con.append(f"after bit bit|end {t} {t}")
    unit = "bits" if p.kind != "biphase" else "half bits"
    head = [f"; Written by polyglot.learn from captured frames: {p!r}.",
            f"; Host: number of {unit} - 1, then the bits, 16 in a word, the first in bit 15.",
            f".program {name}", f".clkdiv {div}"]
    return "\n".join(head + cfg + [".shift out left autopull 16"] + [".timing " + c for c in con] + a.lines + [".wrap"]) + "\n"


def host_words(p, bits):
    w = list(bits) + [0] * (-len(bits) % 16)
    n = len(bits) * (2 if p.kind == "biphase" else 1)
    return [n - 1] + [sum(b << (15 - i) for i, b in enumerate(w[k:k + 16])) for k in range(0, len(w), 16)]
