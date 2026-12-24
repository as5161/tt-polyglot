"""bench - run Polyglot programs on the cycle-accurate model with wired pins,
capture a logic trace and decode it with sigrok's protocol decoders.

    b = Bench()
    b.load(0, "programs/uart_tx.pga")
    b.push(0, 0x48, 0x69)
    b.run(20000)
    b.decode([("TX", 8)], "uart:rx=TX:baudrate=115200", "uart=rx-data")

Pin numbers are the model's: uio0..7 = 0..7, uo0..7 = 8..15, ui0..4 = 16..20.
A pin that nothing drives reads 1 (pull-up) unless it is in `nets` or driven by
`stim`. `nets` are wired-AND groups (open-drain buses, or jumpers between a
driver and a receiver). `stim(t)` returns {pin: 0/1} for external drivers;
an external driver takes part in the wired-AND of its net.

The decoders are sigrok's (libsigrokdecode via sigrok-cli): written by other
people from the protocol specs, so they are an outside check on the programs.

SPDX-License-Identifier: Apache-2.0
"""
import hashlib
import os
import re
import subprocess
import sys
import tempfile

from .asm import assemble
from .sim import Cluster

FAST = os.environ.get("PG_BENCH_SLOW", "") == ""   # idle fast-forward (exact)
XCHECK = os.environ.get("PG_TIMING_XCHECK", "") != ""   # record for the .timing cross-check
LOG = [] if os.environ.get("PG_BENCH_LOG") else None   # (t, sha1 of the trace so far, rx) per run, for cross-checks

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
F_CLK = 60_000_000


def pin(name):
    """'uio3' -> 3, 'uo1' -> 9, 'ui0' -> 16, or an int."""
    if isinstance(name, int):
        return name
    m = re.fullmatch(r"(uio|uo|ui)(\d)", name)
    base = {"uio": 0, "uo": 8, "ui": 16}[m.group(1)]
    return base + int(m.group(2))


class Bench:
    HOST = 20            # clocks the host may take to deliver or fetch a word (test/rtl: the real SPI port)
    stream = False       # the host may stream TX words in one burst (it knows the program keeps up)

    def __init__(self, nets=(), stim=None, loop=0):
        self.m = Cluster(aw=8)
        self.nets = [tuple(pin(p) for p in n) for n in nets]
        self.stim = stim
        self.t = 0
        self.rx = [[] for _ in range(4)]
        self.q = [[] for _ in range(4)]          # words fed to TX FIFOs while running
        self.trace = bytearray()
        self.chans = []
        self.mask = 0
        self.pins = 0xFF | (0x1F << 16)
        self._host(1, 0xA2, 0)                     # clear flags
        self._host(1, 0xA0, 0xF000)                # clear every FIFO
        if loop:
            self._host(1, 0xA7, loop)

    # --- host side -------------------------------------------------------
    def _host(self, hw, addr, data=0, hr=0):
        r = self.m.cycle(hw, hr, addr, data, self.pins)
        self.t += 1
        return r

    def load(self, core, prog, origin=0, patch=None):
        """prog: a .pga path (relative to the repo), source text, or Program."""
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
        from .run import load as _load      # pgrun's loader: bank words + registers
        _load(_Shim(self), prog, core, origin)
        if XCHECK:
            from .timing_xcheck import RECORDER
            RECORDER.install()
            RECORDER.attach(self.m.cores[core], prog, origin, self)
        self.mask |= 1 << core
        return prog

    def push(self, core, *words):
        """Queue words for a core's TX FIFO; fed whenever the FIFO has room."""
        self.q[core].extend(words)

    def start(self):
        for c in range(4):                       # pre-fill like a host would
            while self.q[c] and not self.m.cores[c].tx.full:
                self._host(1, 0x80 + 8 * c + 5, self.q[c].pop(0))
        m = self.mask
        self.pins = self._pins()
        self._host(1, 0xA0, m | (m << 4) | (m << 8))

    # --- wires -------------------------------------------------------------
    def _pins(self, ext=None):
        m = self.m
        v = 0
        v |= m.pout & 0xFF00                       # uo: plain outputs
        for i in range(8):                         # uio: driven or pulled up
            if (m.poe >> i) & 1:
                v |= ((m.pout >> i) & 1) << i
            else:
                v |= 1 << i
        v |= 0x1F << 16
        if ext:
            for p, b in ext.items():
                if p not in self._netpins:
                    v = (v & ~(1 << p)) | ((b & 1) << p)
        for net in self.nets:
            a = 1
            for p in net:
                if 8 <= p < 16 or (p < 8 and (m.poe >> p) & 1):
                    a &= (m.pout >> p) & 1
                if ext and p in ext:
                    a &= ext[p] & 1
            for p in net:
                v = (v & ~(1 << p)) | (a << p)
        return v

    @property
    def _netpins(self):
        return {p for n in self.nets for p in n}

    def run(self, cycles, record=(), pop=True, every=1):
        """Run; record = pins (up to 16) captured for sigrok every `every`
        cycles (decimation for slow protocols; decode() scales the rate)."""
        if not self.t or not getattr(self, "_started", False):
            self.start()
            self._started = True
            self.t0 = self.t                     # bench time of the first recorded sample
        self.chans = [pin(p) for p in record]
        assert len(self.chans) <= 16
        self._w = 1 if len(self.chans) <= 8 else 2       # bytes per sample
        self.every = every
        end = self.t + cycles
        while self.t < end:
            ext = self.stim(self.t) if self.stim else None
            if FAST:
                k = self._idle(ext, end)
                if k:
                    continue
            self.pins = self._pins(ext)
            if self.chans and self.t % every == 0:
                b = 0
                for i, p in enumerate(self.chans):
                    b |= ((self.pins >> p) & 1) << i
                self.trace += b.to_bytes(self._w, "little")
            popped = False
            for c in range(4):
                if self.q[c] and not self.m.cores[c].tx.full:
                    self._host(1, 0x80 + 8 * c + 5, self.q[c].pop(0))
                    popped = True
                    break
            if pop and not popped:
                for c in range(4):
                    if not self.m.cores[c].rx.empty:
                        self.rx[c].append(self._host(0, 0x80 + 8 * c + 5, hr=1) & 0xFFFFFF)
                        popped = True
                        break
            if not popped:
                self._host(0, 0)
        if LOG is not None:
            # hash the trace incrementally: a copy per run is O(runs x length)
            h, k = getattr(self, "_logh", None), getattr(self, "_logn", 0)
            if h is None or len(self.trace) < k:
                h, k = hashlib.sha1(), 0
            h.update(memoryview(self.trace)[k:])
            self._logh, self._logn = h, len(self.trace)
            LOG.append((self.t, h.digest(), [list(r) for r in self.rx]))
        return self

    def _idle(self, ext, end):
        """Fast-forward through cycles on which no core ticks.

        On such a cycle the model changes only each enabled core's divider
        count, the free-running timer and the DPLL edge detector, so skipping
        them is exact as long as no input changes and the host is idle.
        Returns the number of cycles skipped (0 = take a normal cycle)."""
        m = self.m
        if m.en == 0:
            return 0
        for c in range(4):
            if self.q[c] and not m.cores[c].tx.full:
                return 0
            if not m.cores[c].rx.empty:
                return 0
        pins = self._pins(ext)
        epins = m.eff_pins(pins)
        k = None
        for i, core in enumerate(m.cores):
            c = core.cfg
            if core.exec_pend:
                return 0
            if c.dpll_mode and core.jmp_pin_prev != ((epins >> c.jmp_pin) & 1):
                return 0
            if not (m.en >> i) & 1:
                continue
            if core.divcnt == 0 or c.clkdiv == 0:
                return 0
            left = (c.clkdiv - 1 + core.frac_step) - core.divcnt + 1   # non-tick cycles left
            k = left if k is None else min(k, left)
        if not k or k < 2:
            return 0
        k = min(k, end - self.t)
        n = 0                       # stop early at the first input change
        if self.stim is None:
            n = k
        elif hasattr(self.stim, "next_change"):
            n = min(k, self.stim.next_change(self.t) - self.t)
        else:
            while n < k and self._pins(self.stim(self.t + n)) == pins:
                n += 1
        if n == 0:
            return 0
        self.pins = pins
        if self.chans:
            b = 0
            for i, p in enumerate(self.chans):
                b |= ((pins >> p) & 1) << i
            e = self.every
            k = (self.t + n + e - 1) // e - (self.t + e - 1) // e
            self.trace.extend(b.to_bytes(self._w, "little") * k)
        for i, core in enumerate(m.cores):
            core.jmp_pin_prev = (epins >> core.cfg.jmp_pin) & 1
            if (m.en >> i) & 1:
                lim = core.cfg.clkdiv - 1 + core.frac_step
                core.divcnt = 0 if core.divcnt + n > lim else core.divcnt + n
        m.timer = (m.timer + n) & 0xFFFF
        self.t += n
        return n

    @property
    def flags(self):
        return self.m.flags

    # --- sigrok ------------------------------------------------------------
    def decode(self, channels, decoder, annotations, extra=(), srzip=False):
        """channels: [(name, pin)] in the order recorded (must match run(record=)).
        Returns sigrok's annotation lines for `annotations` (e.g. 'uart=rx-data').
        srzip=True hands sigrok a session file instead of raw binary, so the
        sample rate is known before the decoder starts (decoders such as
        `swim` read it in start())."""
        assert [pin(p) for _, p in channels] == self.chans, "record= must match channels"
        dec = decoder
        for i, (name, _) in enumerate(channels):
            dec = re.sub(rf"=({re.escape(name)})(?=[:,]|$)", f"={i}", dec)
        rate = F_CLK // getattr(self, "every", 1)
        w = getattr(self, "_w", 1)
        with tempfile.NamedTemporaryFile(suffix=".sr" if srzip else ".bin", delete=False) as f:
            path = f.name
            if srzip:
                import zipfile
                meta = (f"[global]\nsigrok version=0.5.2\n\n[device 1]\ncapturefile=logic-1\n"
                        f"total probes={8 * w}\nsamplerate={rate} Hz\ntotal analog=0\n"
                        + "".join(f"probe{i + 1}={i}\n" for i in range(8 * w)) + f"unitsize={w}\n")
                with zipfile.ZipFile(f, "w") as z:
                    z.writestr("version", "2")
                    z.writestr("metadata", meta)
                    z.writestr("logic-1-1", bytes(self.trace))
            else:
                f.write(bytes(self.trace))
        try:
            cmd = ["sigrok-cli", "-i", path] if srzip else \
                  ["sigrok-cli", "-I", f"binary:numchannels={8 * w}:samplerate={rate}", "-i", path]
            for d in ([dec] + list(extra)):
                cmd += ["-P", d]
            cmd += ["-A", annotations]
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        finally:
            os.unlink(path)
        if out.returncode:
            raise RuntimeError(out.stderr)
        return [l.split(": ", 1)[1] if ": " in l else l for l in out.stdout.splitlines()]


class Steps:
    """A stimulus from a list of (cycle, {pin: level}) change points.  Its
    next_change() lets the idle fast-forward jump straight to the next edge."""

    def __init__(self, events, initial=None):
        import bisect
        self._bisect = bisect.bisect_right
        self.ts = [t for t, _ in events]
        self.lv = []
        cur = dict(initial or {})
        for _, d in events:
            cur = {**cur, **d}
            self.lv.append(cur)
        self.initial = dict(initial or {})

    def __call__(self, t):
        i = self._bisect(self.ts, t) - 1
        return self.lv[i] if i >= 0 else self.initial

    def next_change(self, t):
        i = self._bisect(self.ts, t)
        return self.ts[i] if i < len(self.ts) else 1 << 62


def on_chip():
    """`Bench` on the chip itself: the same interface, but the program runs on the
    RTL of the whole chip behind its 24 pins.  Programs and words go through the SPI
    port at clk/8 from a host that polls, and inputs pass the synchronisers.
    Builds test/rtl with Verilator the first time."""
    root = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
    sys.path.insert(0, os.path.join(root, "test", "rtl"))
    import rtl_bench
    build = os.path.join(root, "build", "rtl")
    if not os.path.exists(os.path.join(build, "libchip.so")):
        subprocess.run([os.path.join(root, "test", "rtl", "build.sh"), build], check=True)
    if rtl_bench.LIB is None:
        rtl_bench.open_lib(build)
    return rtl_bench.ChipBench


class _Shim:
    """Lets pgrun's register loader drive a Bench."""
    def __init__(self, b):
        self.b = b

    def cyc(self, hw=0, hr=0, addr=0, data=0):
        return self.b._host(hw, addr, data, hr)

    def write(self, addr, *words):
        for i, w in enumerate(words):
            self.cyc(1, 0, addr + i if addr >= 0x400 else addr, w)
