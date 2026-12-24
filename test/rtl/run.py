"""Every library program and held-out program on the chip's RTL, judged from outside.

    test/rtl/build.sh build/rtl                       # RTL
    python3 test/rtl/run.py build/rtl                 # all cases
    python3 test/rtl/run.py build/rtl uart spi        # some
    test/rtl/build.sh build/gate netlist.v cells.lib  # RTL + tapeout netlist
    python3 test/rtl/run.py build/gate --gate [--shard 0/2]

--lag N adds N clocks of input delay (pads, board, device).  --noise puts
random levels on every pin that the case does not use.  --json FILE writes the
results.

SPDX-License-Identifier: Apache-2.0
"""
import gc
import importlib.util
import json
import os
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path[:0] = [HERE, os.path.join(ROOT, "tools"), os.path.join(ROOT, "test", "sigrok"), os.path.join(ROOT, "heldout")]
import rtl_bench as rb  # noqa: E402
from polyglot import bench  # noqa: E402


def option(argv, name, conv=str, default=None):
    if name in argv:
        i = argv.index(name)
        v = conv(argv[i + 1])
        del argv[i:i + 2]
        return v
    return default


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, path))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def main(argv):
    shard = option(argv, "--shard", lambda s: tuple(map(int, s.split("/"))), (0, 1))
    rb.LAG = option(argv, "--lag", int, 0)
    out = option(argv, "--json")
    gate = "--gate" in argv
    rb.NOISE = "--noise" in argv
    argv = [a for a in argv if not a.startswith("--")]
    rb.open_lib(argv[0], gate)
    bench.Bench = rb.ChipBench                       # before the cases import it
    import runner
    cases = [(c["name"], c["fn"], True) for c in runner.load_cases()]
    cases += [("heldout_" + f.__name__, f, False) for f in module("heldout_run", "heldout/run.py").CASES]
    cases += [("round3_" + n, f, False) for n, _, f in module("round3_run", "heldout/round3/run.py").cases()]
    words = argv[1:]
    sel = [c for c in cases if not words or any(w in c[0] for w in words)]
    sel = [c for i, c in enumerate(sel) if i % shard[1] == shard[0]]
    fails, rows = [], []
    t0 = time.time()
    for name, fn, lib in sel:
        t = time.time()
        c0, g0, m0 = rb.STATS["cycles"], rb.STATS["gate_bad"], rb.STATS["miso_bad"]
        try:
            ok, detail = fn(None) if lib else fn()
        except Exception as e:
            ok, detail = False, f"exception: {e!r}"
            traceback.print_exc()
        for b in rb.LIVE:
            b.close()
        rb.LIVE.clear()
        gc.collect()
        bad = rb.STATS["gate_bad"] - g0
        if bad:
            ok = False
        if rb.STATS["miso_bad"] > m0:
            ok, detail = False, "MISO is not low between reads"
        g = (" netlist pins equal" if not bad else f" NETLIST DIFFERS on {bad} clocks") if gate else ""
        clocks = rb.STATS["cycles"] - c0
        rows.append(dict(case=name, ok=bool(ok), clocks=clocks, netlist_mismatches=bad if gate else None))
        print(f"{'PASS' if ok else 'FAIL'} {name:<26} {time.time() - t:6.1f}s {clocks:>10} clocks{g}  "
              f"{str(detail)[:200]}", flush=True)
        if not ok:
            fails.append(name)
    s = rb.STATS
    print(f"\n{len(sel) - len(fails)}/{len(sel)} cases pass on the chip RTL through its pins, {s['cycles']} clocks, "
          f"{time.time() - t0:.0f}s" + (f"; netlist compared on {s['gate_cycles']} clocks, {s['gate_bad']} differ" if gate else ""))
    if fails:
        print("failed: " + " ".join(fails))
    if out:
        with open(out, "w") as f:
            json.dump(dict(cases=rows, clocks=s["cycles"], netlist_clocks=s["gate_cycles"], netlist_mismatches=s["gate_bad"]), f, indent=1)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
