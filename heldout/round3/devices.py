"""Round 3 benches: device models as coroutines, and a chip replaced by a
reference written in Python, to test the judges before there is any program.

SPDX-License-Identifier: Apache-2.0
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from polyglot import bench  # noqa: E402
from polyglot.bench import pin  # noqa: E402

US = 60                          # clocks
NEVER = 1 << 62


class Script:
    """Runs a generator against time.  It yields a number of clocks to wait, a
    condition to wait for, or (condition, timeout); the yield returns False on
    a timeout."""

    def __init__(self, gen):
        self.gen, self.wake, self.cond, self.first = gen, 0, None, True

    def run(self, t):
        while True:
            if self.cond is not None:
                if self.cond():
                    r = True
                elif t >= self.wake:
                    r = False
                else:
                    return
            elif t < self.wake:
                return
            else:
                r = None
            try:
                y = next(self.gen) if self.first else self.gen.send(r)
                self.first = False
            except StopIteration:
                self.cond, self.wake = None, NEVER
                return
            if isinstance(y, tuple):
                self.cond, self.wake = y[0], t + y[1]
            elif callable(y):
                self.cond, self.wake = y, NEVER
            else:
                self.cond, self.wake = None, t + y


class Device:
    """A device on the chip's pins: stim for a Bench.  `script(d)` is a generator."""

    def __init__(self, b, script, **idle):
        self.b, self.t = b, 0
        self.lv = {pin(p): v for p, v in idle.items()}
        self.bad = []
        self.s = Script(script(self))

    def __call__(self, t):
        self.t = t
        self.s.run(t)
        return {p: v for p, v in self.lv.items() if v is not None}

    def next_change(self, t):
        return self.s.wake

    def chip(self, p):
        """Level the chip drives on pin p, None if it does not."""
        p = pin(p)
        m = self.b.m
        return (m.pout >> p) & 1 if p >= 8 or (m.poe >> p) & 1 else None

    def drive(self, p, v):
        self.lv[pin(p)] = v

    def wire(self, p):
        """Level of an open-drain wire with a pull-up."""
        return int(self.chip(p) != 0 and self.lv.get(pin(p)) != 0)

    def err(self, *a):
        self.bad.append(" ".join(str(x) for x in a) + f" at {self.t / US:.1f} us")


class RefBench(bench.Bench):
    """A Bench whose chip is a Python generator with the pins and FIFOs of core 0."""
    program = None

    class _M:
        pout = poe = 0

    def __init__(self, nets=(), stim=None, loop=0):
        self.m = self._M()
        self.nets = [tuple(pin(p) for p in n) for n in nets]
        self.stim = stim
        self.t = 0
        self.rx = [[], [], [], []]
        self.fifo = []
        self.trace = bytearray()
        self.chans = []
        self.flags_ = 0
        self.levels = [0x1F00FF] * 3
        self.script = None

    def load(self, core, prog, origin=0, patch=None):
        self.script = Script(type(self).program(self))

    def push(self, core, *w):
        self.fifo += list(w)

    # what the reference program uses
    def set(self, p, v):
        p = pin(p)
        self.m.pout = self.m.pout & ~(1 << p) | v << p

    def oe(self, p, v):
        p = pin(p)
        self.m.poe = self.m.poe & ~(1 << p) | v << p

    def od(self, p, v):
        """Open drain: 0 pulls low, 1 releases."""
        self.set(p, 0)
        self.oe(p, 1 - v)

    def get(self, p):
        return self.levels[0] >> pin(p) & 1               # two clocks ago, as on the chip

    def word(self):
        return self.fifo.pop(0)

    def queued(self):
        return bool(self.fifo)

    def put(self, w):
        self.rx[0].append(w)

    def run(self, cycles, record=(), pop=True, every=1):
        self.chans = [pin(p) for p in record]
        self._w = 1 if len(self.chans) <= 8 else 2
        self.every = every
        if not hasattr(self, "t0"):
            self.t0 = self.t
        end = self.t + cycles
        while self.t < end:
            ext = self.stim(self.t) if self.stim else None
            v = self._pins(ext)
            k = 1
            nxt = min(end, self.script.wake if self.script.cond is None else self.t + 1)
            if self.stim is not None:
                nxt = min(nxt, self.stim.next_change(self.t) if hasattr(self.stim, "next_change") else self.t + 1)
            k = max(1, nxt - self.t)
            if self.chans:
                b = sum((v >> p & 1) << i for i, p in enumerate(self.chans)).to_bytes(self._w, "little")
                n = (self.t + k + every - 1) // every - (self.t + every - 1) // every
                self.trace += b * n
            self.levels = (self.levels + [v] * min(k, 3))[-3:]
            self.t += k
            self.script.run(self.t)
        return self

    @property
    def flags(self):
        return self.flags_
