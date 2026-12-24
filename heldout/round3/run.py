"""Score round 3 programs on the chip's RTL with the round 3 judges.

    test/rtl/build.sh build/rtl
    python3 heldout/round3/run.py build/rtl [--dir DIR] [names]

DIR holds <name>.pga (default: this directory, the programs as they were
scored).  `--model` uses the golden model instead of the RTL.  test/rtl/run.py runs the same
tests with the rest of the library, also on the tapeout netlist.

SPDX-License-Identifier: Apache-2.0
"""
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path[:0] = [HERE, os.path.join(ROOT, "tools"), os.path.join(ROOT, "test", "rtl")]
from polyglot import bench, timing  # noqa: E402
from polyglot.asm import load_file  # noqa: E402


def cases(where=HERE):
    """[(name, path, test)]; a test loads the program into a bench and returns (ok, detail)."""
    from judges import JUDGES

    def test(path, judge):
        def run():
            con = timing.check_directives(load_file(path))
            held = bool(con) and all(r["status"] == "PASS" for r in con)

            def mk(nets=()):
                b = bench.Bench(nets=nets)
                b.load(0, path)
                return b
            ok, detail = judge(mk)
            return ok and held, ("" if held else "contracts: " + "; ".join(f"{r['spec']} {r['status']}" for r in con if r["status"] != "PASS")[:200] + "; ") + detail
        return run
    return [(n, os.path.join(where, n + ".pga"), test(os.path.join(where, n + ".pga"), j)) for n, j in JUDGES.items()]


def main(argv):
    model = "--model" in argv
    argv = [a for a in argv if a != "--model"]
    where = HERE
    if "--dir" in argv:
        i = argv.index("--dir")
        where = os.path.abspath(argv[i + 1])
        del argv[i:i + 2]
    if not model:
        import rtl_bench as rb
        rb.open_lib(argv.pop(0))
        bench.Bench = rb.ChipBench
    good = n = 0
    for name, path, test in cases(where):
        if argv and name not in argv:
            continue
        t = time.time()
        n += 1
        if not os.path.exists(path):
            print(f"MISSING {name}")
            continue
        try:
            prog = load_file(path)
            size = f"{len(prog.words)} words, {len(prog.timing)} contracts"
            ok, detail = test()
        except Exception as e:
            ok, detail, size = False, f"{type(e).__name__}: {e}", ""
        good += bool(ok)
        print(f"{'PASS' if ok else 'FAIL'} {name:<16} {size:<24} {time.time() - t:5.1f}s  {detail[:400]}", flush=True)
    print(f"\n{good}/{n} pass on the {'model' if model else 'chip RTL through its pins'}")
    return 0 if good == n else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
