"""tools/polyglot/srd.py against sigrok-cli: every recording that the test
suite decodes is decoded by both, and the printed annotations must be equal.

    python3 test/sigrok/xcheck_srd.py [--rtl BUILD] [names]

The recordings are the golden model's, or the chip's with the library that
test/rtl/build.sh makes.

SPDX-License-Identifier: Apache-2.0
"""
import importlib.util
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path[:0] = [HERE, os.path.join(ROOT, "tools"), os.path.join(ROOT, "test", "proto"), os.path.join(ROOT, "heldout")]
from polyglot import bench, srd  # noqa: E402

cli = bench.Bench.decode
seen = dict(calls=0, lines=0, bad=[], cli=0.0, srd=0.0)


def both(self, channels, decoder, annotations, extra=(), srzip=False):
    t0 = time.time()
    a = cli(self, channels, decoder, annotations, extra, srzip)
    t1 = time.time()
    b, _ = srd.decode(self.trace, getattr(self, "_w", 1), bench.F_CLK // getattr(self, "every", 1), [n for n, _ in channels],
                      ",".join([decoder, *extra]), annotations)
    seen["cli"] += t1 - t0
    seen["srd"] += time.time() - t1
    seen["calls"] += 1
    seen["lines"] += len(a)
    if a != b:
        k = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
        seen["bad"].append(f"{decoder}: {len(a)} against {len(b)} lines, first difference at {k}: {a[k:k + 2]} {b[k:k + 2]}")
        print("   DIFFERS", seen["bad"][-1][:300], flush=True)
    return a


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, path))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def main(argv):
    bench.Bench.decode = both
    if "--rtl" in argv:
        i = argv.index("--rtl")
        sys.path.insert(0, os.path.join(ROOT, "test", "rtl"))
        import rtl_bench as rb
        rb.open_lib(argv[i + 1])
        bench.Bench = rb.ChipBench
        del argv[i:i + 2]
    names = argv
    import runner
    todo = [(c["name"], lambda fn=c["fn"]: fn(None)) for c in runner.load_cases()]
    todo += [("heldout_" + c.__name__, c) for c in module("heldout_run", "heldout/run.py").CASES]
    todo += [("round3_" + n, f) for n, _, f in module("round3_run", "heldout/round3/run.py").cases()]
    for name, fn in todo:
        if names and not any(re.fullmatch(n, name) for n in names):
            continue
        n = seen["calls"]
        try:
            fn()
        except Exception as e:
            print(f"   {name}: {type(e).__name__}: {str(e)[:200]}")
        if seen["calls"] > n:
            print(f"{name:<24} {seen['calls'] - n} recordings", flush=True)
    print(f"\n{seen['calls']} recordings, {seen['lines']} annotations, {len(seen['bad'])} differ "
          f"(sigrok-cli {seen['cli']:.0f} s, srd.py {seen['srd']:.0f} s)")
    return 1 if seen["bad"] or not seen["calls"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
