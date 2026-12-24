"""Protocols that do not exist: drawn at random, learned, proved and spoken,
while the other three cores hold their own conversations.

    test/rtl/build.sh build/rtl
    python3 test/learn/invent.py build/rtl [--aig chip.aag] [--n 100] [--seed S] [--show] [--gate]

Every round draws a line code (pulse distance, pulse width or biphase), its
times, idle level, header and frame length.  A transmitter outside the chip
sends four frames of random data on ui3.  Core 3 records the edges; the host
finds the coding from the edges alone (tools/polyglot/learn.py), writes a program
with its timing contracts, has them proved on the chip's RTL and loads the
program into core 3.  Core 3 then sends data that was in none of the frames,
and the inventor's own receiver has to read it.  Meanwhile cores 0 and 1 talk
I2C to each other and core 2 sends text on a UART: their pins must be, clock
for clock, what they are when core 3 does nothing.  With --gate the tapeout
netlist runs beside the RTL and every output pin is compared.

SPDX-License-Identifier: Apache-2.0
"""
import os
import random
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path[:0] = [os.path.join(ROOT, "tools"), os.path.join(ROOT, "test", "rtl"), os.path.join(ROOT, "tools", "prove")]
import rtl_bench as rb  # noqa: E402
from polyglot import bench, learn, timing  # noqa: E402
from polyglot.asm import assemble  # noqa: E402

US = 60                                           # clocks in a microsecond
CAPTURE = "tools/polyglot/run_capture.pga"
TEXT = "While core 3 learns, core 2 keeps sending this sentence and cores 0 and 1 keep talking I2C. " * 2


class Invented:
    """A line protocol nobody uses, and its own transmitter and receiver.  Times in microseconds."""

    def __init__(self, rng):
        self.kind = rng.choice(("pulse distance", "pulse width", "biphase"))
        self.idle = rng.randrange(2)
        self.t = rng.uniform(5, 12)
        self.long = self.t * rng.uniform(2, 3.2)
        self.n = rng.randrange(8, 25)
        self.header = ()
        self.period = self.kind == "pulse width" and rng.random() < 0.5     # the space makes up for the pulse
        if self.kind != "biphase" and rng.random() < 0.75:
            self.header = (self.t * rng.uniform(4, 9), self.t * rng.uniform(2, 5))

    def __str__(self):
        s = f"{self.kind}, {self.t:.1f}" + (f"/{self.long:.1f}" if self.kind != "biphase" else "") + " us"
        s += ", constant period" if self.period else ""
        s += f", header {self.header[0]:.0f}+{self.header[1]:.0f} us" if self.header else ""
        return s + f", {self.n} bits, idle {'high' if self.idle else 'low'}"

    def data(self, rng):
        d = [rng.randrange(2) for _ in range(self.n)]
        if self.kind == "biphase":
            d[0] = 1                              # a start bit, as every such protocol has
        return d

    def say(self, bits):
        """[(level, microseconds)] of a frame."""
        a, i = 1 - self.idle, self.idle
        out = [(a, self.header[0]), (i, self.header[1])] if self.header else []
        for b in bits:
            if self.kind == "biphase":
                out += [(a, self.t), (i, self.t)] if b else [(i, self.t), (a, self.t)]
            elif self.kind == "pulse distance":
                out += [(a, self.t), (i, self.long if b else self.t)]
            else:
                m = self.long if b else self.t
                out += [(a, m), (i, self.t + self.long - m if self.period else self.t)]
        if self.kind == "pulse distance":
            out.append((a, self.t))
        return out

    def frames(self, runs):
        """Received runs [(level, microseconds)] split into frames where the line rests."""
        rest = 1.5 * max(2 * self.t if self.kind == "biphase" else self.long, self.header[1] if self.header else 0)
        out, cur = [], []
        for lv, d in runs:
            if lv == self.idle and d > rest:
                out, cur = out + ([cur] if cur else []), []
            elif cur or lv != self.idle:
                cur.append((lv, d))
        return out + ([cur] if cur else [])

    def hear(self, frame):
        """The data of a received frame, or None: every time within 10 %."""
        near = lambda d, x: abs(d - x) <= 0.1 * x + 0.1  # noqa: E731
        f = list(frame)
        if self.header:
            if len(f) < 2 or not near(f[0][1], self.header[0]) or not near(f[1][1], self.header[1]):
                return None
            f = f[2:]
        out = []
        if self.kind == "biphase":
            half = []
            for lv, d in f:
                k = 1 if near(d, self.t) else 2 if near(d, 2 * self.t) else 0
                if not k:
                    return None
                half += [lv] * k
            half += [self.idle] * (len(half) & 1)
            for x, y in zip(half[::2], half[1::2]):
                if x == y:
                    return None
                out.append(int(x != self.idle))
            return out
        for k in range(0, len(f), 2):
            mark, space = f[k][1], f[k + 1][1] if k + 1 < len(f) else None
            if self.kind == "pulse distance":
                if not near(mark, self.t) or space is not None and not (near(space, self.t) or near(space, self.long)):
                    return None
                if space is not None:
                    out.append(int(space > (self.t + self.long) / 2))
            else:
                b = int(mark > (self.t + self.long) / 2)
                want = self.long if b else self.t
                if not near(mark, want):
                    return None
                if space is not None and not near(space, self.t + self.long - want if self.period else self.t):
                    return None
                out.append(b)
        return out


def runs_on(trace, bit, start=0):
    """[(level, microseconds)] of one recorded pin from `start` on, without the last run."""
    out, last, at = [], None, start
    for i in range(start, len(trace)):
        v = trace[i] >> bit & 1
        if v != last:
            if last is not None:
                out.append((last, (i - at) / US))
            last, at = v, i
    return out


def round_trip(seed, prover=None, log=lambda s: None):
    """One invented protocol, start to finish.  Returns a dict with everything that happened."""
    rng = random.Random(seed)
    inv = Invented(rng)
    r = dict(protocol=str(inv), invented=inv, ok=False, why="", events=[])
    train = [inv.data(rng) for _ in range(4)]
    length = lambda f: sum(d for _, d in f)  # noqa: E731
    gap = 5 * max(inv.header[0] if inv.header else 0, 2 * inv.t if inv.kind == "biphase" else inv.long)
    ev, t = [], 40 * US
    r["said"] = []                                # where the frames are, in clocks from the start
    for d in train:
        at = float(t)
        for lv, us in inv.say(d):
            ev.append((round(at), {19: lv}))
            at += us * US
        ev.append((round(at), {19: inv.idle}))
        r["said"].append((t, at))
        t = at + gap * US
    heard = round(t)
    pins = ["uio4", "uio5", "uo0", "ui3", "uo2"]
    nets = [("uio4", "uio6"), ("uio5", "uio7")]

    def others(b):
        b.load(0, "programs/i2c_master.pga")
        b.load(1, "fpga/basys3/i2c_target_uio67.pga")
        b.load(2, "programs/uart_tx.pga")
        for k in range(26):
            b.push(1, 0x30 + k)
            b.push(0, 0xA120, 0x2020 | ((0x41 + k) << 6 & 0x1FC0) | 0x20, 0xA160, 0x7FE0)
        b.push(2, *(ord(c) for c in TEXT))

    b = rb.ChipBench(nets=nets, stim=bench.Steps(ev, {19: inv.idle}))
    r["bench"] = b
    others(b)
    b.load(3, CAPTURE)
    b.run(heard, record=pins, drain=False)
    r["events"].append(("four frames heard", b.t - b.t0))
    log("learning")
    try:
        p = learn.learn(learn.capture_runs([w & 0xFFFF for w in b.rx[3]]))
    except ValueError as e:
        r["why"] = f"not learned: {e}"
        return r
    src = learn.write_program(p)
    prog = assemble(src, "learned")
    r.update(learned=p, src=src, words=len(prog.words))
    con = timing.check_directives(prog)
    r["contracts"] = con
    if not con or any(c["status"] != "PASS" for c in con):
        r["why"] = "a contract of the written program does not hold"
        return r
    if prover:
        log("proving")
        bad = prover(prog)
        if bad:
            r["why"] = f"not proved: {bad[:2]}"
            return r
    # Data never sent before.  Bits that were the same in every frame stay as they were.
    _, frames = learn.frames_of(learn.capture_runs([w & 0xFFFF for w in b.rx[3]]))
    seen = [p.bits(f) for f in frames]
    n = len(seen[0])
    new = []
    while len(new) < 3:
        d = [seen[0][i] if len({s[i] for s in seen}) == 1 else rng.randrange(2) for i in range(n)]
        if d not in seen and d not in new:
            new.append(d)
    log("speaking")
    b.swap(3, src)
    r["events"].append(("the program it wrote is loaded into core 3", b.t - b.t0))
    start = len(b.trace)
    for d in new:
        b.push(3, *learn.host_words(p, d))
    b.run(round(3 * (max(length(inv.say(f)) for f in train) + p.gap / US + 60) * US) + 60 * US, record=pins, drain=False)
    runs = runs_on(b.trace, 4, start)
    out = inv.frames(runs)
    got = [inv.hear(f) for f in out]
    r["spoke"], at, k = [], start, 0              # and where core 3 speaks
    for i, (lv, d) in enumerate(runs):
        if k < len(out) and runs[i:i + len(out[k])] == out[k]:
            r["spoke"].append((at, at + sum(x for _, x in out[k]) * US))
            k += 1
        at += d * US
    r.update(sent=new, heard=got)
    flip = [[1 - x for x in d] for d in new]
    if got != new and got != flip:
        r["why"] = f"the inventor's receiver read {got} for {new}"
        return r
    # The same three conversations with core 3 asleep.
    log("comparing the other cores")
    q = rb.ChipBench(nets=nets)
    others(q)
    q.run(b.t - b.t0, record=pins[:3], drain=False)
    q.close()
    k = min(len(q.trace), len(b.trace))
    r["clocks"] = k
    r["differ"] = sum(1 for x, y in zip(q.trace[:k], b.trace[:k]) if x != y & 7)
    r["ok"] = r["differ"] == 0
    if not r["ok"]:
        r["why"] = f"the other cores' pins differ on {r['differ']} clocks"
    return r


def main(argv):
    def opt(name, default, conv=int):
        if name in argv:
            i = argv.index(name)
            v = conv(argv[i + 1])
            del argv[i:i + 2]
            return v
        return default
    n, seed, aig = opt("--n", 20), opt("--seed", 1), opt("--aig", None, str)
    show = "--show" in argv
    rb.open_lib([a for a in argv if not a.startswith("--")][0], "--gate" in argv)
    prover = None
    if aig:
        import prove
        from aig import Chip
        chip = Chip(aig)
        prover = lambda prog: prove.refine(chip, 3, prog)[0]  # noqa: E731
    good, t0, clocks, kinds = 0, time.time(), 0, {}
    for s in range(seed, seed + n):
        r = round_trip(s, prover)
        r["bench"].close()
        good += r["ok"]
        clocks += r.get("clocks", 0)
        k = kinds.setdefault(r["invented"].kind, [0, 0])
        k[0] += r["ok"]
        k[1] += 1
        print(f"{'PASS' if r['ok'] else 'FAIL'} {s:4d}  {r['protocol']}" + (f"; {r.get('words', 0)} words, {len(r.get('contracts', []))} contracts"
              f"{' proved' if prover else ''}, 3 new frames read back" if r["ok"] else f"; {r['why'][:300]}"), flush=True)
        if show and "src" in r:
            print(r["src"])
    print(f"\n{good}/{n} invented protocols learned and spoken (" + ", ".join(f"{k} {a}/{b}" for k, (a, b) in sorted(kinds.items()))
          + f"); the other three cores' pins equal on all {clocks} clocks ({time.time() - t0:.0f} s)")
    g = rb.STATS
    if g["gate_cycles"]:
        print(f"netlist: every output pin equal to the RTL's on {g['gate_cycles'] - g['gate_bad']} of {g['gate_cycles']} clocks")
    return 0 if good == n and not g["gate_bad"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
