"""The playground's Python side: the repository's own assembler, timing checker,
prover, learner and test suite, run in the browser on the chip's RTL.

worker.js unpacks the repository, sets `bridge.CHIP` to the Verilated chip and
calls the functions below; each returns JSON.

SPDX-License-Identifier: Apache-2.0
"""
import ctypes
import gc
import importlib.util
import json
import os
import random
import re
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
os.environ["SIGROKDECODE_DIR"] = os.path.join(ROOT, "decoders")     # where the blind round looks for them
sys.path[:0] = [os.path.join(ROOT, *p.split("/")) for p in
                ("tools", "tools/prove", "test/rtl", "test/sigrok", "test/proto", "test/learn")]
import rtl_bench as rb  # noqa: E402
from polyglot import asm, bench, srd, timing  # noqa: E402

srd.DIRS.insert(0, os.path.join(ROOT, "decoders"))

CHIP = None                                       # the Emscripten module
PIN = [f"uio{i}" for i in range(8)] + [f"uo{i}" for i in range(8)] + [f"ui{i}" for i in range(5)]
MAX_RUNS, MAX_ANNS = 60_000, 6_000                # what one recording may send to the page


class WasmLib:
    """The C interface of test/rtl/chip.cpp, called in WebAssembly instead of through ctypes."""

    def __init__(self, m):
        self.m = m
        for n in ("new", "free", "has_gate", "net", "half", "frame_done", "auto", "queue", "depth", "queued", "busy",
                  "rx_n", "rx", "stat", "pins", "pout", "poe", "gate_bad", "gate_first", "gate_cycles", "lag",
                  "stream", "noise"):
            setattr(self, "chip_" + n, getattr(m, "_chip_" + n))
        self.buf = m._malloc(65536)

    def _in(self, data):
        self.m.HEAPU8.set(bytearray(data), self.buf)
        return self.buf

    def _out(self, p, n):
        return self.m.HEAPU8.subarray(p, p + n).to_bytes()

    def chip_run(self, c, n, em, ev, change, frame):
        return int(self.m._w_run(c, float(min(n, 1 << 52)), em, ev, change, frame))

    def chip_record(self, c, arr, n, every):
        self.m._w_record(c, self._in(bytes(arr)), n, float(every))

    def chip_frame(self, c, data, n):
        self.m._chip_frame(c, self._in(data), n)

    def chip_response(self, c, buf, n):
        k = self.m._chip_response(c, self.buf, n)
        ctypes.memmove(buf, self._out(self.buf, k), k)
        return k

    def chip_time(self, c):
        return int(self.m._w_time(c))

    def chip_clean(self, c):
        return int(self.m._w_clean(c))

    def chip_fed(self, c):
        return int(self.m._w_fed(c))

    def chip_miso_bad(self, c):
        return int(self.m._w_miso_bad(c))

    def chip_trace_n(self, c):
        return int(self.m._w_trace_n(c))

    def chip_trace(self, c, buf, off, n):
        ctypes.memmove(buf, self._out(int(self.m._w_trace(c, float(off))), n), n)


class Bench(rb.ChipBench):
    """The test bench on the chip.  It remembers what it loaded and what its decoders said."""

    def __init__(self, *a, **k):
        self.loaded, self.sessions = [], []
        super().__init__(*a, **k)

    def load(self, core, prog, origin=0, patch=None):
        p = super().load(core, prog, origin, patch)
        self.loaded.append((core, p.name, len(p.words)))
        return p

    def decode(self, channels, decoder, annotations, extra=(), srzip=False):
        text, s = srd.decode(self.trace, self._w, bench.F_CLK // self.every, [n for n, _ in channels],
                             ",".join([decoder, *extra]), annotations)
        self.sessions.append((channels, s))
        return text


def boot(chip):
    """Open the chip and list the library."""
    global CHIP, CASES
    CHIP = chip
    rb.LIB = WasmLib(chip)
    bench.Bench = rb.ChipBench = Bench
    import runner
    CASES = {}                                    # key -> test
    for c in runner.load_cases():
        CASES[c["name"]] = dict(name=c["name"], prog=c["prog"], what=c["what"], checker=c["checker"], fn=c["fn"], patch=True)
    for f in module("heldout_run", "heldout/run.py").CASES:
        n = f.__name__
        p = next(("heldout/" + x for x in sorted(os.listdir(os.path.join(ROOT, "heldout"))) if x.startswith(n) and x.endswith(".pga")), None)
        if p:
            CASES["heldout_" + n] = dict(name=p[8:-4], prog=p, what="", checker="", fn=f, patch=False)
    for n, p, f in module("round3_run", "heldout/round3/run.py").cases():
        CASES["round3_" + n] = dict(name=n, prog=os.path.relpath(p, ROOT), what="", checker="", fn=f, patch=False)
    group, groups = "", {}
    with open(os.path.join(ROOT, "docs", "programs.md")) as f:              # the library's own chapters
        for line in f:
            if line.startswith("## "):
                group = line[3:].split("(")[0].strip()
            elif line.startswith("| [`"):
                groups[line.split("`")[1]] = group
    out = []
    for key, c in CASES.items():
        with open(os.path.join(ROOT, c["prog"])) as f:
            src = f.read()
        what = c["what"] or src.split("\n")[0].strip("; ").rstrip(".:")
        out.append(dict(key=key, name=c["name"], what=what, checker=c["checker"], prog=c["prog"], src=src,
                        group=groups.get(c["name"], "Drawn at random, written blind")))
    return json.dumps(out)


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, path))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def contracts(prog):
    out = []
    for r in timing.check_directives(prog):
        out.append(dict(spec=r["spec"], status=r["status"], detail=r["detail"], ticks=r["ticks"][:8]))
    return out


def check(src, name="program", log=None):
    """Assemble, and check every `.timing` line against every path of the program."""
    try:
        p = asm.assemble(src, name)
    except asm.AsmError as e:
        msg = str(e)
        part = msg.split(":", 2)
        line = int(part[1]) if len(part) > 2 and part[1].strip().isdigit() else 0
        return json.dumps(dict(ok=False, line=line, error=part[2].strip() if line else msg))
    except Exception as e:                                                  # noqa: BLE001
        return json.dumps(dict(ok=False, line=0, error=f"{type(e).__name__}: {e}"))
    con = contracts(p)
    text = [dict(pc=i, word=f"{w:06x}", asm=asm.disassemble(w)) for i, w in enumerate(p.words)]
    return json.dumps(dict(ok=True, words=len(p.words), contracts=con, listing=text, clkdiv=p.cfg["clkdiv"],
                           clkfrac=p.cfg.get("clkfrac", 0), labels=p.labels))


def recording(b):
    """One bench for the page: level changes of the recorded pins and the decoders' rows."""
    if not b.trace or not b.chans:
        return None
    starts, vals, end = srd.runs_of(bytes(b.trace), b._w)
    names = {}
    rows = []
    for channels, s in b.sessions:
        for n, p in channels:
            names[bench.pin(p)] = n
        for k, d in enumerate(s.decs):
            cls = type(d)
            anns = [a for a in s.anns if a[0] == k]
            for rid, title, classes in getattr(cls, "annotation_rows", ()) or [("all", cls.name, tuple(range(len(cls.annotations))))]:
                r = [[a[2], a[3], a[1], *a[4][:3]] for a in anns if a[1] in classes]
                if r:
                    rows.append(dict(dec=cls.id, title=title, anns=r[:MAX_ANNS]))
    return dict(rate=bench.F_CLK / b.every, end=end, chans=[dict(pin=PIN[p], name=names.get(p, PIN[p])) for p in b.chans],
                t=starts[:MAX_RUNS], v=vals[:MAX_RUNS], cut=len(starts) > MAX_RUNS, rows=rows,
                loaded=[dict(core=c, name=n, words=w) for c, n, w in b.loaded])


def tidy(live):
    recs = [r for r in map(recording, live) if r]
    for b in live:
        b.close()
    live.clear()
    gc.collect()
    return recs


def edited(original, text):
    """A test's `patch`: the editor's text instead of the library's.  Some tests
    adapt a line or two of the program first (a pin, an address); those lines are kept."""
    def patch(s):
        if s == original:
            return text
        a, b = original.split("\n"), s.split("\n")
        change = {x: y for x, y in zip(a, b) if x != y} if len(a) == len(b) else {}
        return "\n".join(change.get(x, x) for x in text.split("\n"))
    return patch


def run_case(name, src=None, log=None):
    """The repository's own test for a library program, with the editor's text in its place."""
    c = CASES[name]
    t0, k0 = time.time(), rb.STATS["cycles"]
    rb.LIVE.clear()
    path = os.path.join(ROOT, c["prog"])
    with open(path) as f:
        original = f.read()
    new = src is not None and src != original
    try:
        if c["patch"]:
            ok, detail = c["fn"](edited(original, src) if new else None)
        else:                                     # the blind rounds' judges read the program from its file
            if new:
                with open(path, "w") as f:
                    f.write(src)
            ok, detail = c["fn"]()
    except Exception as e:                                                  # noqa: BLE001
        traceback.print_exc()
        ok, detail = False, f"{type(e).__name__}: {e}"
    finally:
        with open(path, "w") as f:
            f.write(original)
    recs = tidy(rb.LIVE)
    return json.dumps(dict(ok=bool(ok), detail=str(detail)[:1200], secs=time.time() - t0, clocks=rb.STATS["cycles"] - k0, recs=recs))


_chip = None
_lemmas = {}


def prove(src, name="program", log=lambda s: None):
    """The timing contracts of this program on the RTL of the whole chip, in all four cores."""
    global _chip
    import prove as pv
    from aig import Chip
    t0 = time.time()
    if _chip is None:
        log("reading the chip")
        _chip = Chip(os.path.join(ROOT, "chip.aag"))
    prog = asm.assemble(src, name)
    con = contracts(prog)
    cores = []
    n = 0
    for c in range(4):
        if c not in _lemmas:
            log(f"what every program relies on, core {c}")
            _lemmas[c] = pv.lemmas(_chip, c, lambda s: None)
        log(f"{name} in core {c}")
        bad, n = pv.refine(_chip, c, prog)
        cores.append([str(x) for x in (_lemmas[c] or [])] + [str(x) for x in bad])
    ok = all(not b for b in cores) and bool(con) and all(r["status"] == "PASS" for r in con)
    return json.dumps(dict(ok=ok, contracts=con, cores=cores, instructions=n, registers=len(_chip.next), gates=len(_chip.ands),
                           secs=time.time() - t0))


def invent(seed, log=lambda s: None):
    """test/learn/invent.py for one protocol, with everything the page shows."""
    global _chip
    import invent as iv
    import prove as pv
    from aig import Chip
    t0, k0 = time.time(), rb.STATS["cycles"]
    if _chip is None:
        log("reading the chip")
        _chip = Chip(os.path.join(ROOT, "chip.aag"))
    rb.LIVE.clear()
    inv = iv.Invented(random.Random(seed))
    r = iv.round_trip(seed, lambda prog: pv.refine(_chip, 3, prog)[0], log)
    b = r["bench"]
    b.sessions = []
    names = [("SCL", "uio4"), ("SDA", "uio5"), ("TX", "uo0"), ("line", "ui3"), ("out", "uo2")]
    b.decode(names, "i2c:scl=SCL:sda=SDA", "i2c")
    b.decode(names, "uart:rx=TX:baudrate=115200:format=ascii", "uart")
    rec = recording(b)
    for x in rb.LIVE:
        x.close()
    rb.LIVE.clear()
    frames = [[a, z, 0, 3, f"frame {i + 1}"] for i, (a, z) in enumerate(r["said"])]
    frames += [[a, z, 0, 4, f"new data {i + 1}"] for i, (a, z) in enumerate(r.get("spoke", []))]
    out = dict(ok=r["ok"], why=r["why"], seed=seed, protocol=r["protocol"], rec=rec, frames=frames, events=[[t, n] for n, t in r["events"]],
               secs=time.time() - t0, clocks=rb.STATS["cycles"] - k0, same=r.get("clocks", 0), differ=r.get("differ", 0), n=inv.n)
    if "src" in r:
        p = r["learned"]
        out.update(src=r["src"], learned=repr(p), words=r["words"], kind=p.kind,
                   contracts=[dict(spec=c["spec"], status=c["status"], detail=c["detail"]) for c in r["contracts"]])
    if "heard" in r:
        out.update(sent=r["sent"], heard=r["heard"])
    return json.dumps(out)


def remote(text, log=lambda s: None):
    """test/learn/remotes.py for one recording of a remote control: numbers in microseconds, mark first,
    or the text of a Flipper Zero's .ir file, of which the first raw signal counts."""
    global _chip
    import prove as pv
    import remotes as rm
    from aig import Chip
    t0, k0 = time.time(), rb.STATS["cycles"]
    raw = re.findall(r"^data:(.*)$", text, re.M)
    d = [abs(int(x)) for x in re.findall(r"-?\d+", raw[0] if raw else text)]
    if len(d) < 3 or sum(d) > 4_000_000:
        return json.dumps(dict(ok=False, why="That is not a recording: it takes at least three numbers, the microseconds of mark, space, mark ... and four seconds at most."))
    if _chip is None:
        log("reading the chip")
        _chip = Chip(os.path.join(ROOT, "chip.aag"))
    rb.LIVE.clear()
    rm.DIV, rm.REST, rm.MARK = 30, 35_000, 30_000                                 # half as much to simulate after the last edge
    r, p, said = rm.learn_one(d, lambda prog: pv.refine(_chip, 3, prog)[0], log)
    for x in rb.LIVE:
        x.close()
    rb.LIVE.clear()
    edges, end, marks = {}, 0, []
    for line, runs in enumerate((rm.clean(d), r.get("out", []))):
        t = 2000
        for lv, x in runs:
            edges.setdefault(t, {})[line] = 1 - lv               # low is a mark, as at the receiver
            t += x
        edges.setdefault(t, {})[line] = 1
        end = max(end, t + 2000)
    t, out = 2000, r.get("out", [])
    for _, _, h, b in said or []:                                # what every pulse of the chip says
        if b is None or r["why"]:
            continue
        n, at = len(p.runs(b, h)), len(p.heads[h])
        pos = [t]
        for _, x in out[:n + 1]:
            pos.append(pos[-1] + x)
        for i, c in enumerate(p.codes(b) if p.sym else []):
            marks.append([pos[at + 2 * i], pos[min(at + 2 * i + 2, n)], 0, 0, c])
        if b and not p.sym:
            marks.append([pos[0], pos[n], 0, 0, "".join(map(str, b)), f"{len(b)} bits"])
        t, out = pos[-1], out[n + 1:]
    ts, vs, lv = [0], [3], 3
    for t in sorted(edges):
        for line, v in edges[t].items():
            lv = lv & ~(1 << line) | v << line
        ts.append(t)
        vs.append(lv)
    return json.dumps(dict(
        ok=not r["why"], why=r["why"], marks=marks, learned=r.get("protocol", ""), src=r.get("src", ""), words=r.get("words", 0),
        rec=dict(rate=1e6, t=ts, v=vs, end=end, rows=[], chans=[dict(name="Remote", pin="ui3"), dict(name="Chip", pin="uo2")][:2 if "out" in r else 1]),
        contracts=r.get("checks", []), frames=[None if b is None else dict(bits="".join(map(str, b)), head=h) for _, _, h, b in said or []],
        runs=r.get("runs", 0), worst=r.get("worst", 0), far=r.get("far", 0), dev=r.get("dev", {}), secs=time.time() - t0,
        clocks=rb.STATS["cycles"] - k0))


def break_one(src, log=None):
    """A one-instruction bug, drawn from the operators the mutation tests use."""
    import runner
    c = runner.candidates(src)
    if not c:
        return json.dumps(None)
    where, text = random.choice(c)
    kind = where.split()[-1]
    return json.dumps(dict(src=text, what={
        "count": "a count is off by one", "wait": "it waits for the other level", "jmp": "the jump tests the wrong thing",
        "shift": "it moves a bit too few, or none", "mov": "a value is inverted", "side": "a side-set bit is flipped",
        "delay": "one tick more"}.get(kind, kind)))
