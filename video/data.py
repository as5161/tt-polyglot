"""What the film shows, taken from runs of the chip's RTL and from the logic analyser.

    test/rtl/build.sh build/rtl; tools/prove/chip_aig.sh build/chip.aag
    python3 video/data.py OUT_DIR

OUT_DIR gets data.js: an invented protocol from the first edge to the last, a dozen remote controls and
what the chip says after hearing them, a piece of the recording of each of the 126 tests, and four captures
from the board.

SPDX-License-Identifier: Apache-2.0
"""
import gc
import json
import os
import re
import subprocess
import sys
import time
import zipfile

import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path[:0] = [os.path.join(ROOT, *p.split("/")) for p in ("test/rtl", "tools", "tools/prove", "test/sigrok", "test/learn", "heldout")]
import rtl_bench as rb  # noqa: E402
from polyglot import bench, srd  # noqa: E402

SEED = 110
CAPTURES = [("WS2812", "a light strip", "captures/ws2812.sr", [(1, "DIN")], "rgb_led_ws281x:din=1", r"rgb_led_ws281x-1: (#\w+)"),
            ("USB", "low speed", "captures/usb_ls_tx.sr", [(4, "D+"), (5, "D-")], "usb_signalling:dp=4:dm=5:signalling=low-speed,usb_packet",
             r"usb_packet-1: (?:Databyte: |PID: |SYNC(?=:))(\w*)"),
            ("SPI", "mode 1", "captures_jb_spi/spi_master_mode1.sr", [(0, "SCK"), (1, "CS"), (2, "MOSI"), (3, "MISO")],
             "spi:clk=0:mosi=2:miso=3:cs=1:cpha=1", r"spi-1: (\w\w)$"),
            ("DALI", "lighting", "captures/dali_tx.sr", [(0, "bus")], "dali:dali=0", r"dali-1: ([01])$")]


def edges(v):
    return (np.flatnonzero(np.diff(v.astype(np.int8))) + 1).tolist()


def channels(b):
    t = np.frombuffer(bytes(b.trace), dtype=np.uint8 if getattr(b, "_w", 1) == 1 else "<u2")
    return [(p, (t >> i) & 1) for i, p in enumerate(b.chans)], len(t)


def invented():
    """One invented protocol: heard, learned, proved, spoken."""
    import invent
    import prove
    from aig import Chip
    chip, took = Chip(os.path.join(ROOT, "build", "chip.aag")), []

    def prover(prog):
        t = time.time()
        bad = prove.refine(chip, 3, prog)[0]
        took.append(time.time() - t)
        return bad
    r = invent.round_trip(SEED, prover)
    assert r["ok"], r["why"]
    b = r["bench"]
    names = ["SCL", "SDA", "TX", "line", "out"]
    ch, n = channels(b)

    def anns(stack, title):
        _, s = srd.decode(b.trace, 1, 60_000_000, names, stack, stack.split(":")[0])
        want = next(c for _, t, c in type(s.decs[0]).annotation_rows if t == title)
        return [(a[2], a[3], min(a[4], key=len)) for a in s.anns if a[1] in want]
    return dict(protocol=r["protocol"], total=n, lanes=[dict(name=m, start=int(v[0]), edges=edges(v)) for m, (_, v) in zip(names, ch)],
                said=r["said"], spoke=r["spoke"], events=r["events"], src=r["src"], sent=r["sent"], heard=r["heard"], words=r["words"],
                clocks=r["clocks"], differ=r["differ"], proved=took[0], contracts=[(c["spec"], c["detail"]) for c in r["contracts"]],
                uart=anns("uart:rx=TX:baudrate=115200:format=ascii", "RX"), i2c=anns("i2c:scl=SCL:sda=SDA", "Address/Data"))


def remotes():
    """Real remote controls: what the receiver showed and what the chip says, marks high, in microseconds."""
    import remotes as rm
    sys.path.insert(0, os.path.join(ROOT, "docs", "figures"))
    from make import REMOTES
    with open(os.path.join(ROOT, "playground", "remotes.json")) as f:
        examples = {x["name"]: x for x in json.load(f)}
    out = []
    for name in REMOTES:
        r, p, said = rm.learn_one(examples[name]["raw"], None)
        assert not r["why"], name
        frames = [(f, b) for f, _, _, b in said if b is not None]
        big = max(range(len(frames)), key=lambda i: len(frames[i][0]))
        k = sum(len(f) + 1 for f, _ in frames[:big])
        heard, sent = [d / 60 for _, d in frames[big][0]], [d for _, d in r["out"][k:k + len(frames[big][0])]]
        out.append(dict(name=name, span=round(max(sum(heard), sum(sent))),
                        lanes=[dict(start=0, edges=[0] + [round(sum(x[:i + 1])) for i in range(len(x))]) for x in (heard, sent)]))
    return out


def library():
    """44 edges or so of every test."""
    import runner
    from run import module
    cases = [(c["name"], lambda f=c["fn"]: f(None), 0) for c in runner.load_cases()]
    cases += [(f.__name__, f, 1) for f in module("heldout_run", "heldout/run.py").CASES]
    cases += [(n, f, 3) for n, _, f in module("round3_run", "heldout/round3/run.py").cases()]
    run, now = rb.ChipBench.run, [""]

    def recording(self, cycles, record=(), pop=True, every=1, drain=True):      # tests with a device model record nothing: take their pins
        if not record and now[0] != "gpib":
            record = [f"uio{p}" if p < 8 else f"uo{p - 8}" if p < 16 else f"ui{p - 16}" for p in sorted(self.used) if p < 21][:12]
        return run(self, cycles, record, pop, every, drain)
    rb.ChipBench.run = recording
    out = []
    for name, fn, rnd in cases:
        now[0] = name
        assert fn()[0], name
        best = max((b for b in rb.LIVE if len(b.trace) and b.chans), key=lambda b: max(len(edges(v)) for _, v in channels(b)[0]))
        ch, n = channels(best)
        es = [edges(v) for _, v in ch]
        e = max(es, key=len)
        a, z = e[0], e[min(len(e) - 1, 44)]
        span = max(z - a, 20)
        a, z = max(0, a - span // 14), min(n, z + span // 14)
        top = sorted(sorted(range(len(ch)), key=lambda i: -len(es[i]))[:3])
        out.append(dict(name=name, round=rnd, span=z - a, lanes=[dict(start=int(ch[i][1][a]), edges=[x - a for x in es[i] if a < x < z]) for i in top if es[i]]))
        for b in rb.LIVE:
            b.close()
        rb.LIVE.clear()
        gc.collect()
    rb.ChipBench.run = run
    return out


def board():
    """Captures of the Basys 3, with what sigrok reads in them."""
    out = []
    for name, what, path, chans, stack, pattern in CAPTURES:
        path = os.path.join(ROOT, "fpga", "basys3", path)
        with zipfile.ZipFile(path) as z:
            parts = sorted((n for n in z.namelist() if n.startswith("logic")), key=lambda s: [int(x) for x in re.findall(r"\d+", s)])
            t = np.frombuffer(b"".join(z.read(p) for p in parts), dtype=np.uint8)
        env = {k: v for k, v in os.environ.items() if k != "SIGROKDECODE_DIR"}
        txt = subprocess.run(["sigrok-cli", "-i", path, "-P", stack, "--protocol-decoder-samplenum"], capture_output=True, text=True, env=env, check=True).stdout
        anns = []
        for line in txt.splitlines():
            m = re.match(r"(\d+)-(\d+) " + pattern, line)
            if m and (not anns or anns[-1][:2] != [int(m[1]), int(m[2])]):
                anns.append([int(m[1]), int(m[2]), m[3] or "SYNC"])
        es = [edges((t >> i) & 1) for i, _ in chans]
        a, z = min(e[0] for e in es if e), max(e[-1] for e in es if e)
        a, z = a - (z - a) // 40, z + (z - a) // 40
        out.append(dict(name=name, what=what, span=z - a, lanes=[dict(name=n, start=int((t[a] >> i) & 1), edges=[x - a for x in e if a < x < z]) for (i, n), e in zip(chans, es)],
                        anns=[[p - a, q - a, s] for p, q, s in anns if p < z]))
    return out


def main(argv):
    os.chdir(ROOT)
    os.makedirs(argv[0], exist_ok=True)
    rb.open_lib(os.path.join(ROOT, "build", "rtl"))
    data = dict(invented=invented(), remotes=remotes(), board=board())
    bench.Bench = rb.ChipBench
    data["library"] = library()
    path = os.path.join(argv[0], "data.js")
    with open(path, "w") as f:
        f.write("window.DATA=" + json.dumps(data, separators=(",", ":")) + ";\n")
    print(f"{len(data['library'])} tests, {len(data['board'])} captures, {os.path.getsize(path) // 1024} KB in {path}")


if __name__ == "__main__":
    main(sys.argv[1:])
