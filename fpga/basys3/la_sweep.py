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
CAP_DIR = os.path.join(ROOT, "fpga", "basys3", "captures")
SAVE = {"dir": CAP_DIR, "case": None, "files": []}   # set by main(); files: (case, path, rate, chans)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for blk in iter(lambda: f.read(1 << 20), b""):
            h.update(blk)
    return h.hexdigest()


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


def make_hw_bench(pg, bank, rate):
    base = BANK_BASE[bank]

    class HWBench:
        def __init__(self, nets=(), stim=None, loop=0):
            self.loop = loop
            self.loads = []
            self.pushes = [[] for _ in range(4)]
            self.q = [[] for _ in range(4)]
            self.rx = [[] for _ in range(4)]
            self.chans = []
            self.trace = bytearray()
            self.hw_rate = rate
            self.every = 60_000_000 // rate
            self.t = 0

        def load(self, core, prog, origin=0, patch=None):
            if isinstance(prog, str):
                path = os.path.join(ROOT, prog)
                src, label = (open(path).read(), prog) if os.path.exists(path) else (prog, "<inline>")
                if patch:
                    src = patch(src)
                prog = asm.assemble(src, label)
            self.loads.append((core, prog, origin))

        def push(self, core, *words):
            self.pushes[core].extend(w & 0xFFFF for w in words)

        def start(self):
            pass

        def run(self, cycles, record=(), pop=True, every=1):
            self.chans = [bench.pin(p) for p in record]
            self.t += cycles
            dur_s = cycles / 60_000_000.0
            # Drop sample rate for long captures so fx2lafw stays within USB/RAM limits
            cap_rate = self.hw_rate if dur_s < 0.25 else 1_000_000
            self.every = 60_000_000 // cap_rate
            cap_s = max(0.55, dur_s + 0.45)
            samples = int(cap_rate * cap_s)

            pg.stop()
            pg.write(host.R_CTRL, 0xF000)
            pg.write(host.R_LOOP, self.loop)
            pg.write(host.R_FLAGS, 0)
            mask = 0
            for core, prog, origin in self.loads:
                pg.load(prog, core, origin)
                mask |= 1 << core
            for core, words in enumerate(self.pushes):
                if words:
                    pg.push(core, *words[:4])

            with tempfile.NamedTemporaryFile(suffix=".bin", delete=False) as f:
                raw_path = f.name
            proc = None
            try:
                proc = subprocess.Popen(
                    ["sigrok-cli", "-d", "fx2lafw",
                     "--config", f"samplerate={cap_rate}",
                     "--samples", str(samples),
                     "-O", "binary", "-o", raw_path],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
                )
                time.sleep(0.30)
                pg.enable(mask, restart=True, divsync=True)
                for core, words in enumerate(self.pushes):
                    for w in words[4:]:
                        t0 = time.monotonic()
                        while pg.read(0x80 + 8 * core + 6) & 0x01:
                            if time.monotonic() - t0 > 0.5:
                                break
                        pg.push(core, w)
                _, err = proc.communicate(timeout=max(20, int(cap_s * 4) + 10))
                pg.stop()
                if proc.returncode:
                    raise RuntimeError(f"fx2lafw capture failed: {err.strip()}")
                raw = open(raw_path, "rb").read()
                save_capture(raw_path, cap_rate, self.chans, base)
            except Exception:
                if proc and proc.poll() is None:
                    proc.kill()
                    proc.wait()
                pg.stop()
                raise
            finally:
                if os.path.exists(raw_path):
                    os.unlink(raw_path)

            if not raw or not self.chans:
                self.trace = bytearray()
                return

            lut = bytearray(256)
            for b in range(256):
                v = 0
                for i, p in enumerate(self.chans):
                    bit = p - base
                    if 0 <= bit < 8 and ((b >> bit) & 1):
                        v |= 1 << i
                lut[b] = v
            mapped = raw.translate(bytes(lut))

            lead = len(mapped) - len(mapped.lstrip(mapped[:1]))
            if lead == len(mapped):
                self.trace = bytearray(mapped[:2000])
            else:
                trail = len(mapped.rstrip(mapped[-1:]))
                pad = min(4000, cap_rate // 500)
                s = max(0, lead - pad)
                e = min(len(mapped), trail + pad)
                self.trace = bytearray(mapped[s:e])

        def decode(self, channels, decoder, annotations, extra=()):
            assert [bench.pin(p) for _, p in channels] == self.chans, "record= must match channels"
            dec = decoder
            for i, (name, _) in enumerate(channels):
                dec = re.sub(rf"=({re.escape(name)})(?=:|$)", f"={i}", dec)
            with tempfile.NamedTemporaryFile(suffix=".bin", delete=False) as f:
                f.write(bytes(self.trace))
                path = f.name
            try:
                rate = 60_000_000 // self.every
                cmd = ["sigrok-cli", "-I", f"binary:numchannels=8:samplerate={rate}", "-i", path]
                for d in ([dec] + list(extra)):
                    cmd += ["-P", d]
                cmd += ["-A", annotations]
                out = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            finally:
                if os.path.exists(path):
                    os.unlink(path)
            if out.returncode:
                raise RuntimeError(out.stderr.strip())
            return [l.split(": ", 1)[1] if ": " in l else l for l in out.stdout.splitlines()]

    return HWBench


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default="COM5")
    ap.add_argument("--bank", choices=["JC", "JB"], required=True)
    ap.add_argument("--rate", type=int, default=12_000_000)
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--stream", action="store_true")
    ap.add_argument("--no-save", action="store_true", help="do not keep the captures as .sr files")
    ap.add_argument("--captures", default=CAP_DIR, help="where to keep them (default fpga/basys3/captures)")
    ap.add_argument("--bitstream", default=os.path.join(ROOT, "fpga", "basys3", "build", "polyglot_basys3.bit"),
                    help="bitstream on the board, hashed into the manifest")
    args = ap.parse_args()
    SAVE["dir"] = None if args.no_save else os.path.abspath(args.captures)

    targets = discover_cases(args.bank, include_stream=args.stream)
    if args.only:
        targets = [t for t in targets if any(k in t[0]["name"] for k in args.only)]

    print(f"Bank {args.bank}: {len(targets)} target case(s) at {args.rate/1e6:.1f} MHz")
    bridge = ESP32Bridge(args.port)
    pg = host.Host(bridge.xfer)
    orig_bench = bench.Bench
    hw_cls = make_hw_bench(pg, args.bank, args.rate)

    passed, failed = 0, 0
    results = []
    try:
        bench.Bench = hw_cls
        cases.Bench = cases_b.Bench = cases_c.Bench = hw_cls
        for c, _, fits in targets:
            tag = "" if fits else " (stream)"
            SAVE["case"] = c["name"]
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
        pg.stop()
        bridge.close()

    summary = f"{passed}/{passed + failed} passed on Basys 3 + fx2lafw ({args.bank})"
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
