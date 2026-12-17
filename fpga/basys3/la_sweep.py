"""Run single-core test/sigrok cases on the real Basys 3 + fx2lafw logic analyzer.

Every capture is also kept as a sigrok session file, fpga/basys3/captures/<case>.sr
(<case>_2.sr, ... for a case that captures more than once), with MANIFEST.txt
listing each file's case, sample rate, channel map, result and SHA-256, plus the
SHA-256 of build/polyglot_basys3.bit (or --bitstream).  Open one with PulseView or
`sigrok-cli -i <file>.sr -P <decoder>`.  --no-save turns this off.
"""
import argparse, hashlib, os, re, subprocess, sys, tempfile, time

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "test", "sigrok"))

from polyglot import asm, bench, host
from polyglot.fpga_run import ESP32Bridge
import runner, cases, cases_b, cases_c  # noqa: F401

BANK_BASE = {"JB": 0, "JC": 8}
ORIG_BENCH = bench.Bench
# A core's `set pindirs` only touches its own pins, and pin directions outlive
# stop/load: tlc5620 leaves uio3 an output driving 0, and the next case's MISO
# then fights it.  Each capture starts with every uio pin an input on every
# core, as every model Bench does.
CLEAR_PINDIRS = [asm.assemble(".program clr_a\n.set uio0 5\n    set pindirs, 0\n", "clr_a"),
                 asm.assemble(".program clr_b\n.set uio5 3\n    set pindirs, 0\n", "clr_b")]
CAP_DIR = os.path.join(ROOT, "fpga", "basys3", "captures")
SAVE = {"dir": CAP_DIR, "case": None, "files": []}   # set by main(); files: (case, path, rate, chans)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for blk in iter(lambda: f.read(1 << 20), b""):
            h.update(blk)
    return h.hexdigest()


def save_capture_bytes(raw, rate, chans, base):
    if not SAVE["dir"] or not SAVE["case"] or not raw:
        return
    with tempfile.NamedTemporaryFile(suffix=".bin", delete=False) as f:
        f.write(raw)
        p = f.name
    try:
        save_capture(p, rate, chans, base)
    finally:
        os.unlink(p)


def save_capture(raw_path, rate, chans, base):
    """Convert the raw fx2lafw capture (all 8 bank pins, untrimmed) into <case>.sr."""
    if not SAVE["dir"] or not SAVE["case"]:
        return
    os.makedirs(SAVE["dir"], exist_ok=True)
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", SAVE["case"])
    n = sum(1 for c, *_ in SAVE["files"] if c == SAVE["case"])
    out = os.path.join(SAVE["dir"], f"{name}{'' if n == 0 else '_%d' % (n + 1)}.sr")
    r = subprocess.run(["sigrok-cli", "-I", f"binary:numchannels=8:samplerate={rate}",
                        "-i", raw_path, "-o", out], capture_output=True, text=True, timeout=300)
    if r.returncode:
        print(f"    (could not save {os.path.basename(out)}: {r.stderr.strip()})", flush=True)
        return
    SAVE["files"].append((SAVE["case"], out, rate, [f"ch{p - base}=pin {p}" for p in chans]))


def discover_cases(bank, include_stream=False):
    B = bench.Bench
    orig = (B.__init__, B.load, B.push, B.run, B.start, B.decode)
    rec = []

    def r_init(self, nets=(), stim=None, loop=0):
        orig[0](self, nets, stim, loop)
        self._r = dict(stim=stim is not None, loads=0, fits=True, cycles=0, chans=[])
        rec.append(self._r)

    def r_load(self, core, prog, origin=0, patch=None):
        self._r["loads"] += 1
        return orig[1](self, core, prog, origin, patch)

    def r_start(self):
        orig[4](self)
        if any(self.q):
            self._r["fits"] = False

    def r_run(self, cycles, record=(), pop=True, every=1):
        self._r["cycles"] += cycles
        if record:
            self._r["chans"] = [bench.pin(p) for p in record]
        return orig[3](self, cycles, record=record, pop=pop, every=every)

    B.__init__, B.load, B.start, B.run, B.decode = r_init, r_load, r_start, r_run, lambda self, *a, **k: []
    found = []
    base = BANK_BASE[bank]
    try:
        for c in runner.CASES:
            rec.clear()
            try:
                c["fn"](None)
            except Exception:
                pass
            if not rec:
                continue
            r = rec[0]
            if r["loads"] != 1 or r["stim"] or not r["chans"]:
                continue
            if not include_stream and not r["fits"]:
                continue
            if all(base <= p < base + (7 if bank == "JC" else 8) for p in r["chans"]):
                found.append((c, r["cycles"], r["fits"]))
    finally:
        B.__init__, B.load, B.push, B.run, B.start, B.decode = orig
    return found


# Cases this bench cannot judge: they are reported, not run, and not counted.
BENCH_LIMITS = {
    "usb_fs_tx": "12 Mbit/s NRZI: edges every 83 ns, at or past what a 12-24 MHz fx2lafw resolves",
    "manchester_tx": "10 Mbit/s Manchester: 20 MHz edge rate, past the fx2lafw's Nyquist limit",
    "usb_pd_bmc_tx": "streams more words than the 4-word FIFO holds at 300 kbit/s; the 115200-baud bridge cannot refill it in time",
    "seven_seg_mux": "watches 7 segment pins on JC and 4 digit enables on JB: 11 pins, the analyzer has 8",
    "pwm_out": "100-cycle (600 kHz) PWM: an analyzer sample is 5% (12 MHz) or 2.5% (24 MHz) of a period; the check needs +-1.5%",
    "rs485_tx": "its 2nd burst: the bridge streams words ~110 us apart, a 115200-baud byte takes 87 us, so DE drops between bytes",
    "modbus_tx": "its 2nd frame: the bridge streams words ~110 us apart, slower than the 87 us bytes; the hole splits the RTU frame",
    "can_fd_tx": "a 12-word frame, the 8-deep FIFO holds 8; the bridge streams the rest ~110 us apart, the 2 Mbit/s data phase takes one every 8 us",
    "cec_tx": "the check needs a CEC follower driving the ACK bits; nothing on this bench answers",
    "am2302_rx": "the check needs an AM2302 sensor answering the start pulse; the model plays it, the bench has none",
    "onewire_od": "the check needs a 1-Wire device (presence pulse, read bits); the model plays it, the bench has none",
    "hc595": "the check compares against its model of two chained 74HC595s fed from the live pins; the bench has no '595",
    "vga_sync": "checks exact tick counts at 15 MHz; an asynchronous 12-24 MHz analyzer adds +-1 tick",
}
# Cases this bench can judge only at a higher analyzer rate (--rate 24000000).
MIN_RATE = {
    "spdif_tx": (24_000_000, "6 MHz BMC cells: 2 analyzer samples per cell at 12 MHz, the decoder samples mid-cell"),
}
TOL = {"q": 0}        # analyzer resolution, in trace samples, added to the strict checkers' tolerance


def resample(raw, cap_rate, every, lut):
    """raw fx2lafw bytes at cap_rate -> trace bytes at 60 MHz / every (the rate the
    case asked the model for), keeping only the case's channels (lut)."""
    mapped = raw.translate(bytes(lut))
    num, den = cap_rate * every, 60_000_000          # raw samples per trace sample = num/den (exact)
    n = len(mapped) * den // num
    return bytearray(mapped[i * num // den] for i in range(n))


# Cases whose model checker measures edge intervals as exact multiples of the
# protocol's bit/unit time (in trace samples).  An external analyzer places an
# edge only to within one of its own samples, and its crystal is not the
# board's, so each interval is rounded to the grid when it is within the
# analyzer's resolution + 300 ppm of it; anything further off is left as
# measured, and the checker reports it.
GRID = {"ax25_hdlc_tx": 50_000,     # 1200 baud bit
        "morse_tx": 60_000,         # 1 ms unit
        "servo_pwm": 30_000}        # widths 1.0/1.5 ms, gaps 18.5/19.0 ms: all on a 0.5 ms grid


def snap_to_grid(tr, grid, q):
    v = [x & 1 for x in tr]
    edges = [i for i in range(1, len(v)) if v[i] != v[i - 1]]
    if len(edges) < 2:
        return tr, 0
    out, moved = bytearray(tr[:edges[0]]), 0
    for a, b in zip(edges, edges[1:]):
        k = b - a
        r = round(k / grid) * grid
        if r and abs(k - r) <= q + 300e-6 * k:
            moved += k != r
            k = r
        out += bytes([tr[a]]) * k
    out += tr[edges[-1]:]
    return out, moved


def make_hw_bench(pg, bank, rate, dry=False):
    """A Bench that runs on the board.  run() only records what the case asked
    for; the whole case then runs on the board in ONE capture, the first time
    its trace, RX words or a decode is needed: reset and load once, the words
    of each run() pushed when that run starts (as on the model, where the chip
    keeps running between runs), the trace resampled to the case's own sample
    rate.  dry=True replaces the board and the analyzer with the model, sampled
    by an asynchronous 'analyzer' at cap_rate, to test this file."""
    base = BANK_BASE[bank]

    class HWBench:
        def __init__(self, nets=(), stim=None, loop=0):
            self.loop = loop
            self.nets = nets                         # the bench wires these on the board; the dry run models them
            self.loads = []
            self.q = [[] for _ in range(4)]          # words pushed since the last run()
            self.segs = []                           # (cycles, [words per core]) per run()
            self.chans = []
            self.every = 1
            self.hw_rate = rate
            self.t = 0
            self._trace, self._rx, self._done = bytearray(), [[] for _ in range(4)], True

        def load(self, core, prog, origin=0, patch=None):
            if isinstance(prog, str):
                path = os.path.join(ROOT, prog)
                src, label = (open(path).read(), prog) if os.path.exists(path) else (prog, "<inline>")
                if patch:
                    src = patch(src)
                prog = asm.assemble(src, label)
            self.loads.append((core, prog, origin))

        def push(self, core, *words):
            self.q[core].extend(w & 0xFFFF for w in words)

        def start(self):
            pass

        def run(self, cycles, record=(), pop=True, every=1):
            if record:
                self.chans = [bench.pin(p) for p in record]
            self.every = every
            self.segs.append((cycles, [list(w) for w in self.q]))
            self.q = [[] for _ in range(4)]
            self.t += cycles
            self._done = False

        @property
        def trace(self):
            self._execute()
            return self._trace

        @trace.setter
        def trace(self, v):
            self._trace = v

        @property
        def rx(self):
            self._execute()
            return self._rx

        @rx.setter
        def rx(self, v):
            self._rx = v

        # ---------------------------------------------------------------
        def _execute(self):
            if self._done:
                return
            self._done = True
            total = sum(c for c, _ in self.segs)
            nwords = sum(len(w) for _, ws in self.segs for w in ws)
            dur_s = total / 60_000_000.0
            cap_rate = self.hw_rate if dur_s < 0.25 else 1_000_000
            cap_s = max(0.55, dur_s + 0.45 + 0.004 * nwords)        # + bridge time per word
            raw = (self._capture_dry if dry else self._capture)(cap_rate, cap_s)
            save_capture_bytes(raw, cap_rate, self.chans, base)
            if not raw or not self.chans:
                self._trace = bytearray()
                return
            lut = bytearray(256)
            for bt in range(256):
                v = 0
                for i, p in enumerate(self.chans):
                    bit = p - base
                    if 0 <= bit < 8 and ((bt >> bit) & 1):
                        v |= 1 << i
                lut[bt] = v
            tr = resample(raw, cap_rate, self.every, lut)
            TOL["q"] = -(-60_000_000 // (cap_rate * self.every)) + 1
            if SAVE["case"] in GRID:
                tr, moved = snap_to_grid(tr, GRID[SAVE["case"]] // self.every, TOL["q"])
                print(f"       ({moved} edge interval(s) rounded to the {GRID[SAVE['case']] // 60} us grid)", flush=True)
            # keep the activity with 2 ms of idle on each side (at least 4000 samples)
            first = bytes(tr[:1])
            lead = len(tr) - len(bytes(tr).lstrip(first))
            if lead == len(tr):
                self._trace = tr[:4000]
                return
            trail = len(bytes(tr).rstrip(bytes(tr[-1:])))
            pad = max(4000, int(0.002 * 60_000_000 / self.every))
            # at least as long as the model's trace: decoders that report on the
            # idle after the last symbol (morse, ir) need the same tail
            end = max(trail + pad, lead - pad + total // self.every)
            n0, idle, lvl0 = self._setup_edge()
            if tr[0] != idle and tr[lead] == idle:
                # before enable the pins held something other than this program's
                # idle level (reset, or the previous case): the first edge is the
                # program taking the line (it lands on the idle level), n0 cycles
                # after enable on the model.
                # Those n0 cycles get the model's level at enable, not the held one.
                self._trace = bytearray([lvl0]) * ((n0 or 0) // self.every) + tr[lead:min(len(tr), end)]
            else:
                # already at idle: the first edge is data; keep idle before it
                self._trace = tr[max(0, lead - pad):min(len(tr), end)]

        def _setup_edge(self):
            """If the program's first act is to move the line to its idle level
            (DMX, UART-style lines idle high from a pin that resets low), the
            seconds of reset level the analyzer saw before that would read as
            a BREAK.  The model says how many cycles after enable that edge
            comes; the trace then starts that many cycles before it, as the
            model's does."""
            m = ORIG_BENCH()
            for core, prog, origin in self.loads:
                m.load(core, prog, origin)
            if self.segs:
                for core, ws in enumerate(self.segs[0][1]):
                    if ws:
                        m.push(core, *ws[:4])
            m.run(200, record=self.chans)
            tr = bytes(m.trace)
            first = next((i for i in range(1, len(tr)) if tr[i] != tr[0]), None)
            # an edge in the first few instructions is the program setting the idle level
            if first is not None and first <= 64:
                return first, tr[first], tr[0]
            return None, tr[0], tr[0]

        def _capture(self, cap_rate, cap_s):
            pg.stop()
            pg.write(host.R_CTRL, 0xF000)
            for core in range(4):
                for clr in CLEAR_PINDIRS:
                    pg.load(clr, core, 0)
                    pg.exec(core, clr.relocated(0)[0])
            pg.write(host.R_LOOP, self.loop)
            pg.write(host.R_FLAGS, 0)
            mask = 0
            for core, prog, origin in self.loads:
                pg.load(prog, core, origin)
                mask |= 1 << core
            depth = [4] * 4                      # TX FIFO words; 8 with .fifo_join tx
            for core, prog, _ in self.loads:
                depth[core] = 8 if prog.cfg.get("fifo_join") == 1 else 4
            # A case that lets the core idle briefly before its first words (spdif_tx:
            # run(30), then push) gets them loaded before enable: the bridge streams
            # words ~110 us apart, so pushed live they would starve the program
            # mid-frame.  Only while nothing was pushed to that core before, and the
            # wait is under 1 ms; the output then starts that much earlier.
            segs = [(c, [list(w) for w in ws]) for c, ws in self.segs]
            t = 0
            for k, (cycles, ws) in enumerate(segs):
                if k and t < 60_000:
                    for core in range(4):
                        if ws[core] and not any(segs[j][1][core] for j in range(k)):
                            segs[0][1][core], ws[core] = ws[core], []
                t += cycles
            first = segs[0][1] if segs else [[] for _ in range(4)]
            for core, words in enumerate(first):
                if words:
                    pg.push(core, *words[:depth[core]])
            with tempfile.NamedTemporaryFile(suffix=".bin", delete=False) as f:
                raw_path = f.name
            proc = None
            try:
                proc = subprocess.Popen(
                    ["sigrok-cli", "-d", "fx2lafw", "--config", f"samplerate={cap_rate}",
                     "--samples", str(int(cap_rate * cap_s)), "-O", "binary", "-o", raw_path],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                time.sleep(0.30)
                pg.enable(mask, restart=True, divsync=True)
                t_en = time.monotonic()
                t_seg = 0
                for k, (cycles, words) in enumerate(segs):
                    if k:                                  # a later run(): its words go in when it starts
                        while time.monotonic() - t_en < t_seg / 60_000_000.0:
                            time.sleep(0.0005)
                    for core, ws in enumerate(words):
                        self._feed(core, ws[depth[core]:] if k == 0 else ws, depth[core])
                    t_seg += cycles
                _, err = proc.communicate(timeout=max(20, int(cap_s * 4) + 10))
                pg.stop()
                # what the cores received (b.rx on the model), read back once stopped
                self._rx = [[] for _ in range(4)]
                for core in {c for c, _, _ in self.loads}:
                    for _ in range(64):
                        w = pg.pop(core)
                        if w is None:
                            break
                        self._rx[core].append(w)
                if proc.returncode:
                    raise RuntimeError(f"fx2lafw capture failed: {err.strip()}")
                # fx2lafw hands back a few junk samples past the count asked for
                return open(raw_path, "rb").read()[:int(cap_rate * cap_s)]
            except Exception:
                if proc and proc.poll() is None:
                    proc.kill()
                    proc.wait()
                pg.stop()
                raise
            finally:
                if os.path.exists(raw_path):
                    os.unlink(raw_path)

        @staticmethod
        def _feed(core, ws, depth):
            """Push words as the FIFO takes them, as many per bridge frame as fit:
            each bridge round trip is milliseconds, longer than a byte on most of
            these lines, so one word per frame splits what the model sends as one
            burst.  FIFOSTAT: TXFULL[3:0], TXEMPTY[7:4]."""
            i, t0 = 0, time.monotonic()
            while i < len(ws):
                st = pg.fifostat()
                if st >> (4 + core) & 1:
                    n = depth
                elif not st >> core & 1:
                    n = 1
                else:
                    if time.monotonic() - t0 > 2.0:
                        raise RuntimeError(f"core {core} TX FIFO stayed full for 2 s")
                    time.sleep(0.0002)
                    continue
                pg.push(core, *ws[i:i + n])
                i += n
                t0 = time.monotonic()

        def _capture_dry(self, cap_rate, cap_s):
            """The model as the board, the bridge as a 1-3 ms delay before each later
            run's words, and an analyzer at cap_rate with a random phase and a
            clock up to 100 ppm off the board's."""
            import random
            m = ORIG_BENCH(nets=self.nets)
            for core, prog, origin in self.loads:
                m.load(core, prog, origin)
            pins = [base + i for i in range(8)]
            for k, (cycles, words) in enumerate(self.segs):
                if k:
                    m.run(random.randint(60_000, 180_000), record=pins)
                for core, ws in enumerate(words):
                    if ws:
                        m.push(core, *ws)
                m.run(cycles, record=pins)
            m.run(120_000, record=pins)
            self._rx = [list(x) for x in m.rx]
            # before enable the pins hold whatever the previous case left there
            sixty = bytes([random.choice((m.trace[0], random.randrange(256)))]) * 120_000 + bytes(m.trace)
            step = 60_000_000 / cap_rate * (1 + random.uniform(-100e-6, 100e-6))   # two crystals
            ph = random.random() * step
            got = bytes(sixty[int(ph + i * step)] for i in range(int((len(sixty) - ph) / step)))
            want = int(cap_rate * cap_s)
            got = (got + got[-1:] * want)[:want]
            return got      # (the board path drops fx2lafw's trailing junk samples)

        def decode(self, channels, decoder, annotations, extra=()):
            self._execute()
            assert [bench.pin(p) for _, p in channels] == self.chans, "record= must match channels"
            dec = decoder
            for i, (name, _) in enumerate(channels):
                dec = re.sub(rf"=({re.escape(name)})(?=:|$)", f"={i}", dec)
            stack = [dec] + list(extra)
            m = re.match(r"dmx512:dmx=(\d+)(.*)$", dec)
            new_dmx = bool(m) and not decoder_has_channel("dmx512", "dmx")
            if new_dmx:
                # newer libsigrokdecode: dmx512 is stacked on uart (250 kbit/s)
                stack = [f"uart:rx={m.group(1)}:baudrate=250000,dmx512"] + list(extra)   # one stacked -P
            with tempfile.NamedTemporaryFile(suffix=".bin", delete=False) as f:
                f.write(bytes(self._trace))
                path = f.name
            try:
                rate = 60_000_000 // self.every
                cmd = ["sigrok-cli", "-I", f"binary:numchannels=8:samplerate={rate}", "-i", path]
                for d in stack:
                    cmd += ["-P", d]
                cmd += ["-A", annotations]
                out = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            finally:
                if os.path.exists(path):
                    os.unlink(path)
            if out.returncode:
                raise RuntimeError(out.stderr.strip())
            lines = [l.split(": ", 1)[1] if ": " in l else l for l in out.stdout.splitlines()]
            return dmx_old_text(lines) if new_dmx else lines

    return HWBench


def dmx_old_text(lines):
    """The uart-stacked dmx512 decoder words its annotations differently
    ('BREAK', 'MARK AFTER BREAK', 'STARTCODE 0', 'DATABYTE 1: 17',
    'CHANNEL 1: 17'); the case checks the older decoder's ('Break', 'MAB',
    '0 / 0x0', '17 / 0x11').  Same events, old words; nothing else changes."""
    out = []
    for l in lines:
        m = re.fullmatch(r"(?:STARTCODE|DATABYTE \d+:) (\d+)", l)
        if m:
            v = int(m.group(1))
            out.append(f"{v} / {hex(v)}")
        elif l == "BREAK":
            out.append("Break")
        elif l == "MARK AFTER BREAK":
            out.append("MAB")
        elif l.startswith("CHANNEL "):
            continue                         # the same slot again, as a channel
        else:
            out.append(l)
    return out


_DEC_CH = {}


def decoder_has_channel(dec, ch):
    """Does this sigrok-cli's decoder take a channel called ch?  (The dmx512
    decoder took a 'dmx' channel; newer libsigrokdecode stacks it on uart.)"""
    if (dec, ch) not in _DEC_CH:
        out = subprocess.run(["sigrok-cli", "-P", dec, "--show"], capture_output=True, text=True).stdout
        _DEC_CH[(dec, ch)] = bool(re.search(rf"^\s*-\s*{re.escape(ch)}\b", out, re.M))
    return _DEC_CH[(dec, ch)]


def widen_strict_checkers():
    """The model's strict UART checker allows +-2 samples at 60 MHz; the analyzer
    can only place an edge to within one of its own samples.  Add that (TOL['q'],
    set per capture) to the tolerance; nothing else in the checker changes."""
    orig = cases.uart_strict

    def uart_strict(trace, bit, nbits=8, parity=None, stops=1, invert=False, ch=0, tol=2):
        return orig(trace, bit, nbits, parity, stops, invert, ch, tol + TOL["q"])
    for mod in (cases, cases_b, cases_c):
        mod.uart_strict = uart_strict
    return orig


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default="COM5")
    ap.add_argument("--bank", choices=["JC", "JB"], required=True)
    ap.add_argument("--rate", type=int, default=12_000_000)
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--stream", action="store_true")
    ap.add_argument("--no-save", action="store_true", help="do not keep the captures as .sr files")
    ap.add_argument("--captures", default=CAP_DIR, help="where to keep them (default fpga/basys3/captures)")
    ap.add_argument("--dry-run", action="store_true",
                    help="no board: the model plays the board and the analyzer (tests this harness)")
    ap.add_argument("--seed", type=int, help="dry run: seed for the analyzer's phase, clock error and bridge delays")
    ap.add_argument("--bitstream", default=os.path.join(ROOT, "fpga", "basys3", "build", "polyglot_basys3.bit"),
                    help="bitstream on the board, hashed into the manifest")
    args = ap.parse_args()
    SAVE["dir"] = None if args.no_save else os.path.abspath(args.captures)

    targets = discover_cases(args.bank, include_stream=args.stream)
    if args.only:
        targets = [t for t in targets if any(k in t[0]["name"] for k in args.only)]

    print(f"Bank {args.bank}: {len(targets)} target case(s) at {args.rate/1e6:.1f} MHz"
          + (" (dry run: the model plays the board)" if args.dry_run else ""))
    if args.dry_run:
        import random
        random.seed(args.seed)
        bridge, pg = None, None
    else:
        bridge = ESP32Bridge(args.port)
        pg = host.Host(bridge.xfer)
        # The first fx2lafw open after plug-in loads its firmware and can take
        # over a second; a throw-away capture keeps that out of the first case
        # (which otherwise starts after the program has already run).
        warm = os.path.join(tempfile.gettempdir(), "la_sweep_warmup.bin")
        subprocess.run(["sigrok-cli", "-d", "fx2lafw", "--config", f"samplerate={args.rate}",
                        "--samples", "1000", "-O", "binary", "-o", warm],
                       capture_output=True, timeout=60)
        if os.path.exists(warm):
            os.unlink(warm)
    orig_bench = bench.Bench
    hw_cls = make_hw_bench(pg, args.bank, args.rate, dry=args.dry_run)
    orig_strict = widen_strict_checkers()

    passed, failed, skipped = 0, 0, 0
    results = []
    try:
        bench.Bench = hw_cls
        cases.Bench = cases_b.Bench = cases_c.Bench = hw_cls
        for c, _, fits in targets:
            tag = "" if fits else " (stream)"
            SAVE["case"] = c["name"]
            limit = BENCH_LIMITS.get(c["name"])
            if not limit and c["name"] in MIN_RATE and args.rate < MIN_RATE[c["name"]][0]:
                limit = f"needs --rate {MIN_RATE[c['name']][0]}: {MIN_RATE[c['name']][1]}"
            if limit:
                skipped += 1
                print(f"  SKIP {c['name']:24}{tag}  bench limit: {limit}", flush=True)
                results.append((c["name"], "SKIP"))
                continue
            try:
                ok, detail = c["fn"](None)
            except Exception as ex:
                ok, detail = False, f"{type(ex).__name__}: {ex}"
            status = "PASS" if ok else "FAIL"
            if ok:
                passed += 1
            else:
                failed += 1
            print(f"  {status} {c['name']:24}{tag}  {detail}", flush=True)
            results.append((c["name"], status))
    finally:
        bench.Bench = orig_bench
        cases.Bench = cases_b.Bench = cases_c.Bench = orig_bench
        for mod in (cases, cases_b, cases_c):
            mod.uart_strict = orig_strict
        if pg:
            pg.stop()
            bridge.close()

    summary = (f"{passed}/{passed + failed} passed on {'the model (dry run)' if args.dry_run else 'Basys 3'} + fx2lafw "
               f"({args.bank}, {args.rate / 1e6:g} MHz); {skipped} not measurable on this bench")
    print(f"\n{summary}")
    if SAVE["dir"] and SAVE["files"]:
        status = dict(results)
        bit = args.bitstream
        lines = [time.strftime("%Y-%m-%d %H:%M") + "  " + summary,
                 f"bitstream {os.path.relpath(bit, ROOT) if os.path.exists(bit) else bit}: "
                 + (sha256(bit) if os.path.exists(bit) else "not found"),
                 "file | case | result | sample rate | channels | sha256"]
        for case, path, rate, chans in SAVE["files"]:
            lines.append(f"{os.path.basename(path)} | {case} | {status.get(case, '?')} | {rate} Hz | "
                         f"{', '.join(chans)} | {sha256(path)}")
        man = os.path.join(SAVE["dir"], "MANIFEST.txt")
        with open(man, "w", newline="\n") as f:
            f.write("\n".join(lines) + "\n")
        print(f"{len(SAVE['files'])} capture(s) -> {os.path.relpath(SAVE['dir'], ROOT)} (MANIFEST.txt)")


if __name__ == "__main__":
    main()
