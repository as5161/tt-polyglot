"""ChipBench: the Bench API of tools/polyglot/bench.py on the chip itself.

The device under test is `tt_um_polyglot` (Verilator), driven only through its
24 pins: programs are loaded, FIFOs fed and emptied over the real SPI port at
clk/8 by a host that polls FIFOSTAT as firmware would, external devices and
jumpers sit on the pins, and the recorded pins go to the same judges
(sigrok, independent decoders, device models) as in test/sigrok.  The golden
model takes no part.  With a netlist library, the post-PnR netlist runs beside
the RTL on the same inputs and every output pin is compared on every clock.

SPDX-License-Identifier: Apache-2.0
"""
import ctypes as C
import os
import random
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from polyglot import bench, host  # noqa: E402
from polyglot.asm import assemble  # noqa: E402

LIB = None
GATE = False
LAG = 0                 # extra input delay in clocks: pads, board and device
NOISE = False           # random levels on every pin that no program, wire or device uses
STATS = dict(cycles=0, gate_cycles=0, gate_bad=0, miso_bad=0, benches=0, first=None)
LIVE = []


def open_lib(path, gate=False):
    global LIB, GATE
    LIB = C.CDLL(os.path.join(os.path.abspath(path), "libchip.so"))
    u32, u64, i, p = C.c_uint32, C.c_uint64, C.c_int, C.c_void_p
    for name, res, args in [
            ("chip_new", p, [i]), ("chip_free", None, [p]), ("chip_has_gate", i, []), ("chip_net", None, [p, u32]),
            ("chip_half", None, [p, i]), ("chip_record", None, [p, C.POINTER(i), i, u64]),
            ("chip_run", u64, [p, u64, u32, u32, i, i]), ("chip_frame", None, [p, C.c_char_p, i]),
            ("chip_frame_done", i, [p]), ("chip_response", i, [p, C.c_char_p, i]), ("chip_auto", None, [p, i, i]),
            ("chip_queue", None, [p, i, u32]), ("chip_depth", None, [p, i, i]), ("chip_queued", i, [p]),
            ("chip_busy", i, [p]), ("chip_rx_n", i, [p, i]), ("chip_rx", u32, [p, i, i]), ("chip_stat", u32, [p]),
            ("chip_pins", u32, [p]), ("chip_pout", u32, [p]), ("chip_poe", u32, [p]), ("chip_trace_n", u64, [p]),
            ("chip_trace", None, [p, C.c_char_p, u64, u64]), ("chip_gate_bad", u64, [p]), ("chip_miso_bad", u64, [p]), ("chip_reset", i, [p, i]),
            ("chip_gate_first", u64, [p]), ("chip_gate_cycles", u64, [p]), ("chip_lag", None, [p, i]),
            ("chip_stream", None, [p, i]), ("chip_noise", None, [p, u32]), ("chip_time", u64, [p]), ("chip_clean", u64, [p]), ("chip_fed", u64, [p])]:
        f = getattr(LIB, name)
        f.restype, f.argtypes = res, args
    GATE = gate
    if gate and not LIB.chip_has_gate():
        raise SystemExit("this library was built without a netlist")


def pins_of(prog):
    """Every pin a program reads or drives, from its words and configuration."""
    c, s = prog.cfg, set()
    for base, n in (("out_base", c["out_cnt"]), ("set_base", c["set_cnt"]), ("side_base", c["side_cnt"])):
        s |= {(c[base] + i) & 31 for i in range(n)}
    if c.get("dpll_mode"):
        s.add(c["jmp_pin"])
    for w in prog.words:
        op = (w >> 20) & 15
        if op == 0 and (w >> 7) & 15 in (6, 8):                       # jmp pin / !pin
            s.add(c["jmp_pin"])
        elif op == 1 and (w >> 8) & 3 == 0:                           # wait gpio n
            s.add(w & 31)
        elif op == 1 and (w >> 8) & 3 == 1:                           # wait pin n
            s.add((c["in_base"] + (w & 31)) & 31)
        elif op == 2 and (w >> 8) & 7 == 0:                           # in pins, n
            s |= {(c["in_base"] + i) & 31 for i in range(w & 15 or 16)}
        elif op == 5 and w & 15 == 0 or op == 1 and (w >> 8) & 3 == 3:  # mov x, pins / wait match: masked reads
            s |= {(c["in_base"] + i) & 31 for i in range(READS.get(prog.name, 16))}
    return s


# Programs that read all 16 pins from IN_BASE in one instruction and mask them: how many of those they use.
READS = {}


class _Fifo:
    full = False
    empty = True


class _Core:
    tx, rx = _Fifo(), _Fifo()


class _View:
    """What a device model may see of the chip: its output pins."""
    pout = poe = 0
    cores = [_Core()] * 4


class ChipBench(bench.Bench):
    HOST = 1500          # clocks the SPI host may take to deliver a word or fetch one

    def __init__(self, nets=(), stim=None, loop=0):
        self.c = LIB.chip_new(1 if GATE else 0)
        STATS["benches"] += 1
        LIB.chip_lag(self.c, LAG)
        LIVE.append(self)
        self.m = _View()
        self.nets = [tuple(bench.pin(p) for p in n) for n in nets]
        for n in self.nets:
            LIB.chip_net(self.c, sum(1 << p for p in set(n)))
        self.stim = stim
        self.t = 0                               # bench time
        self.clocks = 0                          # clocks of the chip
        self.rx = [[] for _ in range(4)]
        self.trace = bytearray()
        self.chans = []
        self.mask = 0
        self.join = [0] * 4
        self.used = {p for n in self.nets for p in n} | {p for p in range(8) if loop >> p & 1}
        self.q = [[] for _ in range(4)]
        self._tn = 0
        self.pins = 0xFF | (0x1F << 16)
        self._frame(host.write_frame(0xA2, [0]))
        self._frame(host.write_frame(0xA0, [0xF000]))
        if loop:
            self._frame(host.write_frame(0xA7, [loop]))

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass

    def close(self):
        if self.c:
            self._account()
            LIB.chip_free(self.c)
            self.c = None

    def _account(self):
        STATS["cycles"] += self.clocks
        STATS["miso_bad"] += LIB.chip_miso_bad(self.c)       # MISO is low unless a word is being read
        if GATE:
            STATS["gate_cycles"] += LIB.chip_gate_cycles(self.c)
            bad = LIB.chip_gate_bad(self.c)
            STATS["gate_bad"] += bad
            if bad and STATS["first"] is None:
                STATS["first"] = LIB.chip_gate_first(self.c)

    # --- time --------------------------------------------------------------
    def _adv(self, limit, frame=False):
        """Advance up to `limit` clocks (or to the end of the pending frame)."""
        end = self.t + limit
        while self.t < end:
            em = ev = 0
            k = end - self.t
            if self.stim is not None:
                for p, b in self.stim(self.t).items():
                    em |= 1 << p
                    ev |= (b & 1) << p
                if hasattr(self.stim, "next_change"):
                    k = min(k, max(1, self.stim.next_change(self.t) - self.t))
                else:
                    k = 1
            n = LIB.chip_run(self.c, k, em, ev, 1 if self.stim is not None else 0, 1 if frame else 0)
            self.t += n
            self.clocks += n
            self.m.pout, self.m.poe = LIB.chip_pout(self.c), LIB.chip_poe(self.c)
            self.pins = LIB.chip_pins(self.c)
            if frame and LIB.chip_frame_done(self.c):
                return

    def _early(self):
        """Levels the outside world drives before the cores start (timed stimuli, not device models)."""
        em = ev = 0
        if isinstance(self.stim, bench.Steps):
            for p, b in self.stim(self.t).items():
                em |= 1 << p
                ev |= (b & 1) << p
        return em, ev

    def _frame(self, data, ops=1):
        """One SPI frame, start to end.  Before the cores start, time counts
        one clock per host operation (as on the model), so stimuli given at
        absolute times keep their place relative to the start."""
        LIB.chip_frame(self.c, bytes(data), len(data))
        if getattr(self, "_started", False):
            self._adv(1 << 40, frame=True)
        else:
            while not LIB.chip_frame_done(self.c):
                self.clocks += LIB.chip_run(self.c, 1 << 40, *self._early(), 0, 1)
            self.t += ops
            self.m.pout, self.m.poe = LIB.chip_pout(self.c), LIB.chip_poe(self.c)
            self.pins = LIB.chip_pins(self.c)
        buf = C.create_string_buffer(len(data))
        LIB.chip_response(self.c, buf, len(data))
        self._collect()
        return buf.raw

    def _collect(self):
        n = LIB.chip_trace_n(self.c)
        if n > self._tn:
            buf = C.create_string_buffer(n - self._tn)
            LIB.chip_trace(self.c, buf, self._tn, n - self._tn)
            self.trace += buf.raw
            self._tn = n
        for c in range(4):
            for i in range(getattr(self, "_rn", [0] * 4)[c], LIB.chip_rx_n(self.c, c)):
                self.rx[c].append(LIB.chip_rx(self.c, c, i) & 0xFFFFFF)
        self._rn = [LIB.chip_rx_n(self.c, c) for c in range(4)]

    # --- host --------------------------------------------------------------
    def _host(self, hw, addr, data=0, hr=0):
        if hw:
            self._frame(host.write_frame(addr, [data]))
            if 0x80 <= addr < 0xA0 and addr & 7 == 2:
                self.join[(addr - 0x80) >> 3] = (data >> 17) & 3
            return None
        return host.parse_read(self._frame(host.read_frame(addr, 1)), 1)[0]

    def load(self, core, prog, origin=0, patch=None):
        if isinstance(prog, str):
            path = os.path.join(ROOT, prog)
            if os.path.exists(path):
                src = open(path).read()
                name = os.path.splitext(os.path.basename(path))[0]
            else:
                src, name = prog, "inline"
            if patch:
                src = patch(src)
            prog = assemble(src, name)
        self.prog = prog
        self.used |= pins_of(prog)
        r = prog.regs(origin)
        w = prog.relocated(origin)
        if not self.mask >> core & 1:            # the SRAM powers up with anything in it
            rnd = random.Random(f"{prog.name} {core}")
            self._frame(host.write_frame(host.imem(core, 0), [rnd.getrandbits(24) for _ in range(256)]), 0)
        self._frame(host.write_frame(host.imem(core, origin), w), len(w))
        self._frame(host.write_frame(host.creg(core, 0), [r[n] for n in range(5)]), 5)
        self._frame(host.write_frame(host.R_POLY + core, [prog.cfg["poly"]]))
        self._frame(host.write_frame(host.R_POLY_HI + core, [prog.cfg.get("poly_hi", 0)]))
        self._frame(host.write_frame(host.creg(core, host.R_PC), [origin]))
        self.join[core] = (r[2] >> 17) & 3
        LIB.chip_depth(self.c, core, {1: 8, 2: 0}.get(self.join[core], 4))
        self.mask |= 1 << core
        return prog

    def swap(self, core, prog, patch=None):
        """Give one core another program while the others run: stop it, load, start it with empty FIFOs."""
        LIB.chip_auto(self.c, 1, 1)
        self._frame(host.write_frame(0xA0, [self.mask & ~(1 << core)]))
        p = self.load(core, prog, patch=patch)
        self._frame(host.write_frame(0xA0, [self.mask | 0x1110 << core]))
        LIB.chip_auto(self.c, 0, 0)
        return p

    def push(self, core, *words):
        if getattr(self, "_started", False):
            for w in words:
                LIB.chip_queue(self.c, core, w & 0xFFFFFF)
        else:
            self.q[core].extend(words)

    def start(self):
        for c in range(4):                       # pre-fill like a host would
            d = {1: 8, 2: 0}.get(self.join[c], 4)
            if self.q[c] and d:
                w = [w & 0xFFFFFF for w in self.q[c][:d]]
                self._frame(host.write_frame(host.creg(c, host.R_FIFO), w), len(w))
                self.q[c] = self.q[c][d:]
        for c in range(4):
            for w in self.q[c]:
                LIB.chip_queue(self.c, c, w & 0xFFFFFF)
            self.q[c] = []
        m = self.mask
        f = host.write_frame(0xA0, [m | (m << 4) | (m << 8)])
        LIB.chip_frame(self.c, f, len(f))
        self.clocks += LIB.chip_run(self.c, 1 << 40, *self._early(), 0, 2)     # up to the last bit: the cores start now
        self.t += 1
        self.m.pout, self.m.poe = LIB.chip_pout(self.c), LIB.chip_poe(self.c)
        self._started = True

    def run(self, cycles, record=(), pop=True, every=1, drain=True):
        """Run for `cycles`.  Tests size that window for a host that delivers at
        once; `drain` keeps the clock running until this host has delivered everything."""
        self.chans = [bench.pin(p) for p in record]
        assert len(self.chans) <= 16
        self._w = 1 if len(self.chans) <= 8 else 2
        self.every = every
        arr = (C.c_int * max(1, len(self.chans)))(*self.chans)
        if NOISE:
            self.used |= set(self.chans)
            LIB.chip_noise(self.c, sum(1 << p for p in (*range(8), *range(16, 21)) if p not in self.used))
        if not getattr(self, "_started", False):
            self.start()
            self.t0 = self.t
        LIB.chip_record(self.c, arr, len(self.chans), every)
        LIB.chip_stream(self.c, 1 if self.stream else 0)
        LIB.chip_auto(self.c, 1, 1 if pop else 0)
        self._adv(cycles)
        if drain and LIB.chip_queued(self.c):
            limit = self.t + cycles + self.HOST * LIB.chip_queued(self.c)
            while (LIB.chip_queued(self.c) or LIB.chip_busy(self.c) and LIB.chip_fed(self.c) == 0) and self.t < limit:
                self._adv(256)                   # let it finish, then give the program the window again
            self._adv(cycles)
        if pop:                                  # words received inside the window belong to it
            end, limit = LIB.chip_time(self.c), self.t + 20 * self.HOST
            while LIB.chip_clean(self.c) < end and self.t < limit:
                self._adv(64)
        LIB.chip_auto(self.c, 0, 0)
        while LIB.chip_busy(self.c):
            self._adv(16)
        self._collect()
        return self

    @property
    def flags(self):
        return self._host(0, 0xA2, hr=1) & 0xFF
