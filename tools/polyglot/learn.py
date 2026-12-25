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
# program that sends *any* data that way: the bits come from the host.  The codings:
#   biphase   every run is one or two half bits long, with an edge in every bit
#             (Manchester: RC5, DALI, ...)
#   pairs     a bit is a high and a low of which one or both depend on the bit
#             (pulse distance, pulse width: NEC, SIRC, PT2262, WS2812, ...)
#   symbols   the same with up to eight kinds of pulses (two bits in a pulse, a
#             pause inside the frame, ...)
#   steps     a mark, and a space that grows with a number (pulse position: XMP, ...)
#   runs      a bit is one run, long or short, of alternating level (J1850 VPW)
#   nrz       every run is a whole number of bits (UART, S.BUS, RC6, ...)
# A frame may begin with a header and end with a mark that carries no data.  The
# shortest description wins: the bits it takes to write down the times of a coding,
# the data, and how far the measured times scatter around the ideal ones.
F_CLK = 60_000_000
CAPTURE_DIV = 15
TIME = 8                                                     # bits that a time costs in a description,
HEAD = 6                                                     # more than that in a header,
NRZ = 12                                                     # and a coding that says nothing about its bits
WIRE, AIR = 30, 780                                          # clocks to which an edge is known: 0.5 us in the chip,
                                                             # half a period of the carrier after an infrared receiver


def capture_runs(words, clkdiv=CAPTURE_DIV):
    """Words of run_capture.pga -> [(level, clocks or None for idle)].  The first
    word is dropped: that run began before the capture did."""
    out = []
    for w in words[1:]:
        n = 0x7FFF - (w >> 1 & 0x7FFF)
        out.append((w & 1, None if n == 0x7FFF else (2 * n + 8) * clkdiv))
    return out


def frames_of(runs, gap=None, rests=False):
    """Split at idle runs; a frame starts and ends with the active level.  `gap`:
    an idle run at least this long (clocks) separates frames; by default four
    times the longest active run.  The line idles at the level of the longest run.
    Returns (idle level, frames), with `rests` (idle level, [(frame, the rest that follows it or None)])."""
    idle = max(runs, key=lambda r: math.inf if r[1] is None else r[1])[0]
    act = [d for lv, d in runs if lv != idle and d is not None]
    gap = gap or 4 * max(act)
    out, cur = [], []
    for lv, d in runs:
        if lv == idle and (d is None or d >= gap):
            if cur:
                out.append((cur, d))
            cur = []
        elif cur or lv != idle:
            cur.append((lv, d))
    if cur and cur[-1][0] != idle:
        out.append((cur, None))
    return idle, out if rests else [f for f, _ in out if len(f) >= 3]


def _off(d, m, grain=WIRE):
    """How far a measured time is from the ideal one, in units of 1 % and the grain of the capture."""
    return math.log(d / m) / math.hypot(0.01, grain / m)


def _far(d, m):
    """Not the same time, not even for a cheap receiver in sunlight."""
    return abs(math.log(d / m)) > max(0.4, 90 / m)


def _noise(pairs, grain):
    """Bits it takes to write down how [(measured, ideal)] scatter."""
    return len(pairs) / 2 * math.log2(1 + sum(_off(d, m, grain) ** 2 for d, m in pairs) / len(pairs)) if pairs else 0


def _mean(ds, grain):
    """The mean of the times that are close to the one in the middle: a stray one does not count."""
    m = sorted(ds)[len(ds) // 2]
    ds = [d for d in ds if abs(d - m) <= max(0.03 * m, grain)]
    return sum(ds) / len(ds)


def _levels(ds, most, grain):
    """For k = 1 .. most: the k times around which the measured ones scatter least, each at least a
    quarter longer than the one before: closer ones no receiver could tell apart."""
    ds = sorted(ds)
    x = [math.log(d) for d in ds]
    acc = [(0, 0, 0)]
    for d, v in zip(ds, x):
        w, (a, b, c) = 1 / (1e-4 + (grain / d) ** 2), acc[-1]
        acc.append((a + w, b + w * v, c + w * v * v))
    cuts = sorted(range(1, len(ds)), key=lambda i: x[i - 1] - x[i])[:14]
    cuts = [0] + sorted(c for c in cuts if x[c] - x[c - 1] > 0.02) + [len(ds)]
    part = {}
    for i in cuts:
        for j in cuts:
            if i < j:
                a, b, c = (q - p for p, q in zip(acc[i], acc[j]))
                part[i, j] = c - b * b / a, math.exp(b / a)
    best, out = {0: (0, [0])}, []
    for _ in range(most):
        more = {}
        for (i, j), (c, m) in part.items():
            if i in best and m >= 1.25 * best[i][1][-1] and best[i][0] + c < more.get(j, (math.inf,))[0]:
                more[j] = best[i][0] + c, best[i][1] + [m]
        best = more
        if len(ds) in best:
            out.append(best[len(ds)][1][1:])
    return out


class Learned:
    """A protocol found in captured frames.  `kind` is the coding; the times are in clocks.  `sym`, for
    the codings made of pulses: {1 to 4 bits as a string: (mark, space)}.  `stretch`: how much longer
    than they were sent the receiver shows the marks, where that can be told.  `heads`: the header, and
    others that frames of the same coding begin with: none, or that of a repeat code."""

    def __init__(self, kind, idle, header, zero=(), one=(), trailer=(), gap=0, skip=0, sym=None, stretch=0):
        self.kind, self.idle, self.header, self.skip, self.cut = kind, idle, list(header), skip, None
        self.heads, self.select = [self.header], False       # `select`: every frame says which header it has
        self.zero, self.one, self.trailer, self.gap = list(zero), list(one), list(trailer), gap
        self.sym, self.stretch, self.even = sym, stretch, None
        if kind == "pairs":
            self.sym = {"0": (zero[0][1], zero[1][1]), "1": (one[0][1], one[1][1])}

    def __repr__(self):
        us = lambda r: " ".join(f"{'+' if lv else '-'}{d / 60:.4g}" for lv, d in r)  # noqa: E731
        head = f"{self.kind}, idle {'high' if self.idle else 'low'}, header " + " or ".join(f"[{us(h)}]" for h in self.heads) + ", "
        end = f", end [{us(self.trailer)}] us"
        pulse = lambda s: us([(1 - self.idle, s[0]), (self.idle, s[1])])  # noqa: E731
        if self.kind == "steps":
            v = list(self.sym.values())
            return head + f"n = [{pulse(v[0])} and n times {(v[-1][1] - v[0][1]) / 60 / (len(v) - 1):.4g}]" + end
        if self.kind == "symbols":
            return head + ", ".join(f"{k} = [{pulse(s)}]" for k, s in self.sym.items()) + end
        return head + f"0 = [{us(self.zero)}], 1 = [{us(self.one)}]" + end

    def codes(self, bits):
        """The pulses that these data bits stand for."""
        n, s = len(next(iter(self.sym))), "".join(map(str, bits))
        out = [s[i:i + n] for i in range(0, len(s), n)]
        if any(c not in self.sym for c in out):
            raise ValueError("no such pulse")
        return out

    def parts(self, bits, head=0):
        """A frame with these data bits as the program sends it: [(level, clocks)]."""
        out, lv = list(self.heads[head]), 1 - self.idle
        if self.sym:
            out += [r for c in self.codes(bits) for r in ((lv, self.sym[c][0]), (self.idle, self.sym[c][1]))]
        elif self.kind == "runs":
            lv = 1 - self.header[-1][0] if self.header else lv
            out += [(lv ^ i & 1, (self.one if b else self.zero)[0][1]) for i, b in enumerate(bits)]
        else:
            out += [r for b in bits for r in (self.one if b else self.zero)]
        return out + self.trailer

    def runs(self, bits, head=0):
        """The same as it looks on the line: from the first edge to the last, equal levels joined."""
        out = []
        for lv, d in self.parts(bits, head):
            if out and out[-1][0] == lv:
                out[-1] = (lv, out[-1][1] + d)
            else:
                out.append((lv, d))
        return out[out[0][0] == self.idle:len(out) - (out[-1][0] == self.idle)]

    def bits(self, frame, head=0):
        """Data bits of a captured frame, or None if it does not fit."""
        n = len(self.heads[head])
        if len(frame) <= n or any(lv != a or _far(d, b) for (lv, d), (a, b) in zip(frame, self.heads[head])):
            return None
        f = frame[n:]
        return self._pulses(f) if self.sym else self._runs(f) if self.kind == "runs" else self._units(f)

    def read(self, runs):
        """Another recording of the same transmitter: [(frame, the rest that follows it, the number of its header,
        its data bits or None)], or None if there is a message in it that this is not the protocol of."""
        out = []
        for f, rest in frames_of(runs, self.cut, rests=True)[1]:
            out.append((f, rest, *next(((i, b) for i in range(len(self.heads)) if (b := self.bits(f, i)) is not None), (0, None))))
        n = max((len(f) for f, *_ in out), default=0)
        return out if n and not any(b is None and 2 * len(f) > n for f, _, _, b in out) else None

    def _pulses(self, f):
        if len(f) % 2 == 0 or self.trailer and _far(f[-1][1], self.trailer[0][1]):
            return None
        if self.even and (f := _evened(f, self.even)) is None:
            return None
        f = [d for _, d in f] + [None]                       # the last space runs into the gap
        out = ""
        gap = lambda x, y: abs(math.log(x[0] / y[0])) + (abs(math.log(x[1] / y[1])) if x[1] else 0)  # noqa: E731
        for x in zip(f[:-2:2] if self.trailer else f[::2], f[1::2]):
            fit = sorted((gap(x, s), k) for k, s in self.sym.items() if not _far(x[0], s[0]) and not (x[1] and _far(x[1], s[1])))
            if not fit or len(fit) > 1 and fit[1][0] - fit[0][0] < 0.25 * gap(
                    (self.sym[fit[0][1]][0], x[1] and self.sym[fit[0][1]][1]), self.sym[fit[1][1]]):
                return None                                  # like none of them, or in the middle between two
            out += fit[0][1]
        return [int(c) for c in out]

    def _runs(self, f):
        t = self.zero[0][1], self.one[0][1]
        fit = [sorted((abs(_off(d, m)), v, _far(d, m)) for v, m in enumerate(t))[0] for _, d in f]
        return None if any(x[2] for x in fit) else [x[1] for x in fit]

    def _units(self, f):
        t, out = self.zero[0][1], []
        if self.kind == "biphase":
            out = [self.idle] * self.skip                    # a first half at the idle level is not seen
        for lv, d in f:
            d += self.stretch if lv == self.idle else -self.stretch
            k = round(d / t)
            if k < 1 or abs(d - k * t) > 0.36 * t or self.kind == "biphase" and k > 2:
                return None
            out += [lv] * k
        if self.kind == "nrz":
            return [int(lv == self.one[0][0]) for lv in out]
        out += [self.idle] * (len(out) & 1)
        half = list(zip(out[::2], out[1::2]))
        return None if any(a == b for a, b in half) else [int(a == self.one[0][0]) for a, _ in half]


def _evened(f, mark):
    """Pulses as a weak receiver should have shown them.  It ends a mark too early or too late, but the time from
    the start of a mark to the start of the next one stays: every mark gets the usual length, the space the rest."""
    out = [(lv, mark if i % 2 == 0 else f[i - 1][1] + d - mark) for i, (lv, d) in enumerate(f)]
    return None if any(d < mark / 3 for _, d in out) else out


def _pulse_codings(idle, frames, header, grain):
    """Descriptions of the frames as pulses, each a mark and a space, of one to eight kinds."""
    act, body = 1 - idle, [f[len(header):] for f in frames]
    if any(len(f) % 2 == 0 for f in body):
        return
    full = [(f[i][1], f[i + 1][1]) for f in body for i in range(0, len(f) - 1, 2)]
    ends = [f[-1][1] for f in body]
    near = lambda c, d: min(range(len(c)), key=lambda i: abs(math.log(d / c[i])))  # noqa: E731
    marks, spaces = _levels([a for a, _ in full], 4, grain), _levels([b for _, b in full], 8, grain)
    im, js = [[near(c, a) for a, _ in full] for c in marks], [[near(c, b) for _, b in full] for c in spaces]
    for i in im:
        for j in js:
            kinds = {}
            for key, x in zip(zip(i, j), full):
                kinds.setdefault(key, []).append(x)
            if len(kinds) > 8:
                continue
            of = {k: (_mean([a for a, _ in v], grain), _mean([b for _, b in v], grain)) for k, v in kinds.items()}
            tell = len(kinds) > 1 and len({k[0] for k in kinds}) == len(kinds)      # the mark alone tells the kind
            order = sorted(of.values(), key=lambda s: s if tell else sum(s))        # the longer one is the 1
            n = next(n for n in (1, 2, 3) if 1 << n >= len(order))
            sym = {format(c, f"0{n}b"): s for c, s in enumerate(order)}
            end = () if tell else [(act, _mean(ends, grain))]
            pairs = [p for k, v in kinds.items() for x in v for p in zip(x, of[k])]
            pairs += [(e, min((m for m, _ in order), key=lambda m: abs(math.log(e / m))) if tell else end[0][1]) for e in ends]
            cost = TIME * (max(i) + max(j) + 2 + len(end)) + len(full) * math.log2(len(order)) + _noise(pairs, grain)
            if len(order) == 2:
                zero, one = ([(act, m), (idle, s)] for m, s in order)
                yield cost, Learned("pairs", idle, header, zero, one, end)
            else:
                yield cost, Learned("symbols", idle, header, trailer=end, sym=sym)
    lo, hi = min(b for _, b in full), max(b for _, b in full)
    if hi > 1.25 * lo:                                       # steps?
        m = _mean([a for a, _ in full], grain)
        for n in range(3, 16):
            a, b = lo, (hi - lo) / n
            for _ in range(3):                               # least squares for a + k b
                k = [min(n, max(0, round((s - a) / b))) for _, s in full]
                mk, ms = sum(k) / len(k), sum(s for _, s in full) / len(k)
                b = sum((x - mk) * (s - ms) for x, (_, s) in zip(k, full)) / sum((x - mk) ** 2 for x in k)
                a = ms - b * mk
            if a > 0 and all(abs(s - a - x * b) < 0.36 * b for x, (_, s) in zip(k, full)):
                w = n.bit_length()
                end = [(act, _mean(ends, grain))]
                pairs = [(x, m) for x, _ in full] + [(s, a + x * b) for x, (_, s) in zip(k, full)] + [(e, end[0][1]) for e in ends]
                yield (4 * TIME + w * len(full) + _noise(pairs, grain),
                       Learned("steps", idle, header, trailer=end, sym={format(c, f"0{w}b"): (m, a + c * b) for c in range(1 << w)}))


def _run_codings(idle, frames, header, grain):
    """Descriptions of the frames as runs: long and short ones, whole numbers of bits, half bits."""
    h, act = len(header), 1 - idle
    body = [r for f in frames for r in f[h:]]
    ds = [d for _, d in body]
    two = (_levels(ds, 2, grain) or [[]])[-1]
    if len(two) == 2 and two[1] < 3 * two[0]:
        t = [_mean([d for d in ds if abs(math.log(d / m)) <= abs(math.log(d / o))], grain) for m, o in (two, two[::-1])]
        pairs = [(d, min(t, key=lambda m: abs(math.log(d / m)))) for d in ds]
        yield 2 * TIME + len(ds) + _noise(pairs, grain), Learned("runs", idle, header, [(0, t[0])], [(0, t[1])])
    # A receiver makes marks longer and spaces shorter, all by the same time.
    short = [_mean([d for d in g if d < 1.3 * min(g)], grain) for g in ([d for lv, d in body if lv == v] for v in (act, idle)) if g]
    sign = [1 if lv == act else -1 for lv, _ in body]
    for t0 in sorted({x / n for x in short + [sum(short) / len(short)] for n in (1, 2, 3)}, reverse=True):
        t, e = t0, 0
        for _ in range(6):
            k = [max(1, round((d - s * e) / t)) for s, d in zip(sign, ds)]
            a, b, c, x, y = sum(k), sum(sign), sum(1 / n for n in k), sum(ds), sum(s * d / n for s, d, n in zip(sign, ds, k))
            t, e = x / a, 0
            if a * c - b * b > 0.01 * a * c:
                t, e = (x * c - y * b) / (a * c - b * b), (y * a - x * b) / (a * c - b * b)
                e = max(-0.3 * t, min(0.3 * t, e))
        if any(abs(d - s * e - n * t) > 0.36 * t for s, d, n in zip(sign, ds, k)):
            continue
        noise = _noise([(d - s * e, n * t) for s, d, n in zip(sign, ds, k)], grain)
        if max(k) <= 2:
            for skip in (0,) if h else (0, 1):
                yield (TIME + sum(k) / 2 + noise,
                       Learned("biphase", idle, header, [(1, t), (0, t)], [(0, t), (1, t)], skip=skip, stretch=e))
        yield NRZ + TIME + sum(k) + noise, Learned("nrz", idle, header, [(0, t)], [(1, t)], stretch=e)


def learn(runs, gap=None, least=2):
    """The protocol behind captured runs [(level, clocks)]; raises ValueError if no coding fits."""
    idle, frames = frames_of(runs, gap)
    if len(frames) < least:
        raise ValueError("need at least two frames" if least > 1 else "no frame")
    return _shortest(idle, frames, gap)


def _shortest(idle, frames, gap=None, grain=WIRE):
    found = []
    for h in range(5):
        if any(len(f) < h + 3 and h or _far(f[i][1], frames[0][i][1]) for f in frames for i in range(h)):
            break
        cols = [[f[i][1] for f in frames] for i in range(h)]
        header = [(frames[0][i][0], _mean(c, grain)) for i, c in enumerate(cols)]
        extra = (TIME + HEAD) * h + _noise([(d, m) for c, (_, m) in zip(cols, header) for d in c], grain)
        for make in (_run_codings,) if h & 1 else (_pulse_codings, _run_codings):
            found += [(extra + cost, len(found) + i, p) for i, (cost, p) in enumerate(make(idle, frames, header, grain))]
    for _, _, p in sorted(found, key=lambda x: x[:2]):
        if all(p.bits(f) is not None for f in frames):
            p.gap = gap or 2 * max(d for f in frames for _, d in f)
            return p
    raise ValueError("no coding fits these frames")


def hear(runs, before=()):
    """The same for a recording of a real remote control, with all that comes with it: rough times, repeat
    codes, frames cut short, a glitch.  Learns from the frames of one length that carry most, of these from
    the four most alike, and then from every long frame that it cannot read yet.  `before`: what it learned
    from when other buttons of the remote were pressed (`p.frames`), to find one protocol for all of them.
    Returns (protocol, [(frame, the rest that follows it, the number of its header, its data bits or None)])."""
    def split(gap):                                          # without what has a mark too long to be counted
        return [(f, rest) for f, rest in frames_of(runs, gap, rests=True)[1] if all(d for _, d in f)]

    why, short, long = "no frame", 288_000, 600_000          # 4.8 ms of rest end a frame if that leaves the same
    idle, heard = frames_of(runs, short)[0], split(short)    # number of runs again and again, 10 ms otherwise
    again = [len(f) for f, _ in heard]
    again = len(again) > 1 and min(again[:-1]) == max(again) > 6
    for gap in (short, long) if again else (long, short):
        heard = split(gap)
        frames = [f for f, _ in heard]
        n = max({len(f) for f in frames}, key=lambda n: (min(4, sum(len(f) == n for f in frames)) * n, n), default=0)
        if n < 3:
            continue
        same = [f for f in frames if len(f) == n]
        mid = [sorted(c)[len(same) // 2] for c in zip(*([d for _, d in f] for f in same))]
        same.sort(key=lambda f: sum(abs(math.log(d / m)) for (_, d), m in zip(f, mid)))
        try:
            p = _shortest(idle, [*before, *same[:4]], gap, AIR)
        except ValueError as e:
            why = str(e)
            if not (p := _weak(idle, [*before, *same[:4]], gap)):
                continue
        p.frames = [*before, same[0]]
        unread = lambda p: [f for f in frames if 2 * len(f) > n and p.bits(f) is None]  # noqa: E731
        for f in unread(p):
            try:
                q = _shortest(idle, [*p.frames, f], gap, AIR)
            except ValueError:
                continue
            if len(unread(q)) < len(unread(p)):
                q.frames = [*p.frames, f]
                p = q
        out = [(f, rest, *_with_head(p, f)) for f, rest in heard]
        p.select = len(p.heads) > 1 or any(b == [] for *_, b in out)
        idle = lambda b, h: sum(d for _, d in p.parts(b, h)) - sum(d for _, d in p.runs(b, h))  # noqa: E731
        p.gap = min((rest - idle(b, h) for _, rest, h, b in out[:-1] if b is not None and rest), default=4 * long)
        p.cut = gap                                          # `idle`: half a bit or a space that nobody sees is a part of the rest
        return p, out
    raise ValueError(why)


def _weak(idle, frames, gap):
    """_shortest() for a recording of a weak receiver: pulses of one length, whose ends are wrong."""
    for h in (2, 0):
        body = sorted(d for f in frames for _, d in f[h::2])
        if not body or 5 * sum(_far(d, body[len(body) // 2]) for d in body) > len(body):
            continue                                         # these are pulses of different lengths
        even = [f[:h] + e for f in frames if len(f) > h + 8 and (e := _evened(f[h:], body[len(body) // 2]))]
        try:
            p = _shortest(idle, even, gap, AIR) if len(even) == len(frames) else None
        except ValueError:
            continue
        if p and p.kind == "pairs" and len(p.header) == h and p.trailer:
            p.even = body[len(body) // 2]
            if all(p.bits(f) is not None for f in frames):
                return p
    return None


def _with_head(p, frame):
    """(number of the header, data bits) of a frame, (0, None) if it is none.  Codings made of pulses take
    up to three more headers: their frames may come without one or, a repeat code, with another and no data."""
    for i in range(len(p.heads)):
        if (b := p.bits(frame, i)) is not None:
            return i, b
    if p.sym and len(p.heads) < 4:
        for h in (0, 2):
            if len(frame) > h and frame[0][0] != p.idle and p._pulses(frame[h:]) is not None:
                p.heads.append(frame[:h])
                return len(p.heads) - 1, p._pulses(frame[h:])
    return 0, None


class _Asm:
    """Program text; every instruction of a side-set program carries the level."""

    def __init__(self):
        self.lines, self.n = [], 0

    def label(self, name):
        self.lines.append(f"{name}:")

    def op(self, text, level=None, ticks=1):
        side = "" if level is None else f" side {level}"
        self.lines.append(f"    {text}{side}" + (f" [{ticks - 1}]" if ticks > 1 else ""))

    def dispatch(self, name, n, level):
        """Go to name0 ... by the number in Y, which counts down; the last one follows."""
        for i in range(n - 1):
            if i:
                self.op(f"jmp y-- {name}_{i}", level)
                self.label(f"{name}_{i}")
            self.op(f"jmp !y {name}{i}", level)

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


def tick_of(times, least=8, short=0):
    """The coarsest divider that keeps every time within 1 % and the shortest at 8 ticks (or `least`) or more; the
    one that comes nearest if there is none.  `short`: this time must not be longer than 250 ticks."""
    top = max(1, int(min(times) / least), math.ceil(short / 250))
    err = {d: max((abs(max(1, round(t / d)) * d - t) - 2) / t for t in times) for d in range(top, max(0, int(short / 250) - 1), -1) if d}
    return next((d for d, e in err.items() if e <= 0.01), min(err, key=err.get))


def write_program(p, out="uo2", name="learned"):
    """The .pga source of a transmitter for a learned protocol, with its timing contracts.

    Host words per frame: number of bits - 1 (biphase: of half bits; symbols and steps: of
    pulses), then the bits, 16 or 15 in a word, the first one in bit 15.  With several headers the first word is
    the number of the header << 14 | the number of pulses.  See host_words()."""
    times = [d for _, d in sum(p.heads, []) + p.zero + p.one + p.trailer]
    pulses = list((p.sym or {}).values())
    step = pulses[1][1] - pulses[0][1] if p.kind == "steps" else 0
    div = tick_of(times + ([*pulses[0], step] if step else [d for x in pulses for d in x]), 8 if step else max(8, 2 * len(pulses)), step)
    T = lambda d: max(1, round(d / div))                     # noqa: E731
    idle, act = p.idle, 1 - p.idle
    a, con, cfg = _Asm(), [], []
    if p.sym:
        cfg = [f".side {out} 1"]
        a.lines.append(".wrap_target")
        a.op("pull", idle)
        if p.select:
            a.op("out y, 2", idle)
            a.op("out x, 14", idle)
        else:
            a.op("mov x, osr", idle)
            a.op("out null, 16", idle)                       # the bits come in the words that follow ...
        a.op("pull ifempty", idle)                           # ... and the first of them has to be here before the first edge
        a.dispatch("head", len(p.heads), idle)
        for i, head in reversed(list(enumerate(p.heads))):
            if p.select:
                a.label(f"head{i}")
            for k, (lv, d) in enumerate(head):
                a.hold(T(d) - (2 if p.select and k == len(head) - 1 else 0), lv)
            if p.select:
                a.op("jmp data", idle)
        a.label("bit")
    if step:
        m, s, b = T(pulses[0][0]), T(pulses[0][1]), T(step)
        a.op(f"out y, {len(next(iter(p.sym)))}", act)
        a.hold(m - 1, act, 1 << 16)                          # no loops here: Y is the number
        a.label("space")
        a.hold(s - 2, idle, 1 << 16)
        a.label("step")
        a.op("jmp !y next", idle)
        a.label("more")
        a.hold(b - 2, idle, 1 << 16)
        a.op("jmp y-- step", idle)
        a.label("next")
        if p.select:
            a.label("data")
        a.op("jmp x-- bit", idle)
        con += [f"after bit space {m} {m}", f"after step step {b} {b} !next", "after step next 1 1 !more", "exact next bit|end 1",
                f"exact space step {s - 2}"]
    elif p.sym:
        names = [f"mark{i}" for i in range(len(pulses))]
        pair = p.kind == "pairs"
        if pair:
            a.op("out y, 1", act, 2)
        else:
            a.op(f"out y, {len(next(iter(p.sym)))}", act)
        a.dispatch("mark", len(names), act)
        for i in reversed(range(len(names))):
            m, s = (T(x) for x in pulses[i])
            a.label(names[i])
            a.hold(m - (3 if pair else 1 + min(2 * i + 1, 2 * len(names) - 3) if i or len(names) > 1 else 1), act, 256)
            a.label(f"space{i}")
            a.hold(s - 1, idle, 256)
            if not i and p.select:
                a.label("data")
            a.op("jmp x-- bit", idle)
            if i:
                a.label(f"last{i}")
                a.op("jmp end", idle)
            others = "|".join(n for n in names if n != names[i])
            if m <= 256:
                con.append(f"after bit space{i} {m} {m}" + (f" !{others}" if others else ""))
            if s <= 256:
                con.append(f"exact space{i} bit|{f'last{i}' if i else 'end'} {s}")
    if p.sym:
        a.label("end")
        for lv, d in p.trailer:
            a.hold(T(d), lv)
        a.hold(max(1, T(p.gap) - 4 - p.select), idle)        # and the ticks before the next frame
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
        a.hold(max(1, T(p.gap) - 4), idle)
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
        a.op("out pins, 1", ticks=min(32, t - 1))
        a.hold(t - 1 - min(32, t - 1), plain=256)
        a.op("jmp x-- bit")
        a.label("end")
        a.op(f"set pins, {idle}")
        a.hold(max(1, T(p.gap) - 5))
        con.append(f"after bit bit|end {t} {t}")
    unit = {"biphase": "half bits", "symbols": "pulses", "steps": "pulses"}.get(p.kind, "bits")
    count = f"number of the header << 14 | number of {unit}" if p.select else f"number of {unit} - 1"
    head = [f"; Written by polyglot.learn from captured frames: {p!r}.",
            f"; Host: {count}, then the bits, {_per_word(p)} in a word, the first in bit 15.",
            f".program {name}", f".clkdiv {div}"]
    return "\n".join(head + cfg + [f".shift out left autopull {_per_word(p)}", ".fifo_join tx"] + [".timing " + c for c in con] + a.lines + [".wrap"]) + "\n"


def _per_word(p):
    """Data bits in a host word: 16, or 15 where a pulse takes three."""
    return 16 - 16 % len(next(iter(p.sym))) if p.sym else 16


def host_words(p, bits, head=0):
    """The words that make the program of write_program() send a frame."""
    n = len(p.codes(bits)) if p.sym else len(bits) * (2 if p.kind == "biphase" else 1)
    return [head << 14 | n if p.select else n - 1] + [
        sum(b << (15 - i) for i, b in enumerate(bits[k:k + _per_word(p)])) for k in range(0, max(1, len(bits)), _per_word(p))]


# --- and what has no code in it -------------------------------------------------
def as_heard(runs, out="uo2", name="as_heard"):
    """For a signal without a coding, one pulse or a strange one: a program that sends the measured times, whatever they
    are, and the words for this signal.  `runs` from the first edge to the last, [(level, clocks)].  Returns
    (source, words, the clocks that each run will take)."""
    div = max(60, math.ceil(max(d for _, d in runs) / 65_000 / 60) * 60)
    act, idle = runs[0][0], 1 - runs[0][0]
    n = [max(0, min(0xFFFF, round(d / div) - 3)) for _, d in runs]
    src = f"""; Written by polyglot.learn: no coding found, so this repeats what was heard.
; Host: a mark and a space in turn, each a word: its length in ticks - 3.
.program {name}
.clkdiv {div}
.side {out} 1
.fifo_join tx
.timing exact mark mark 1 !load
.timing exact space space 1 !next
.timing after load space 2 2
.timing after next mark 2 2
.timing exact mark load 1 !mark
.timing exact space next 1 !space
.wrap_target
next:
    pull side {idle}
    mov x, osr side {idle}
mark:
    jmp x-- mark side {act}
load:
    pull side {act}
    mov x, osr side {act}
space:
    jmp x-- space side {idle}
.wrap
"""
    return src, n + [0] * (len(n) & 1), [(x + 3) * div for x in n]
