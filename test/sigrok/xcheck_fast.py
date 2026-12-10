"""Cross-check: the bench's idle fast-forward must be bit-exact.

Runs each case once single-stepped (PG_BENCH_SLOW=1) and once fast-forwarded,
and compares every run's full pin trace and every word popped from every RX
FIFO.  Usage: python3 test/sigrok/xcheck_fast.py [case-name-substrings]"""
import hashlib
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
LIMIT = 60_000_000          # cycles: longer cases are not single-stepped

CHILD = r'''
import hashlib, json, os, sys, time
sys.path.insert(0, os.path.join(sys.argv[1], "..", "..", "tools"))
sys.path.insert(0, sys.argv[1])
import runner
from polyglot import bench
runner.load_cases()
c = next(x for x in runner.CASES if x["name"] == sys.argv[2])
t = time.time()
ok, msg = c["fn"](None)
print(json.dumps(dict(ok=bool(ok), dt=time.time() - t,
      runs=[[n, hashlib.sha1(tr).hexdigest(), rx] for n, tr, rx in bench.LOG])))
'''


def run(name, slow):
    env = dict(os.environ, PG_BENCH_LOG="1")
    if slow:
        env["PG_BENCH_SLOW"] = "1"
    out = subprocess.run([sys.executable, "-c", CHILD, HERE, name], env=env,
                         capture_output=True, text=True)
    if out.returncode:
        return dict(err=(out.stderr or out.stdout)[-400:] or f"exit {out.returncode}")
    return json.loads(out.stdout.strip().splitlines()[-1])


def main():
    sys.path.insert(0, HERE)
    import runner
    runner.load_cases()
    want = sys.argv[1:]
    names = [c["name"] for c in runner.CASES if not want or any(w in c["name"] for w in want)]
    bad = skipped = 0
    for n in names:
        f = run(n, False)
        if "err" not in f and not f["runs"]:
            print(f"N/A  {n:26s} no bench runs (checked by its own model script)")
            skipped += 1
            continue
        cyc = 0 if "err" in f else max((r[0] for r in f["runs"]), default=0)
        if cyc > LIMIT:
            print(f"SKIP {n:26s} {cyc / 1e6:.0f} M cycles: too long to single-step")
            skipped += 1
            continue
        s = run(n, True)
        if "err" in f or "err" in s:
            print(f"ERR  {n}: {(f.get('err') or s.get('err'))}")
            bad += 1
            continue
        same = f["runs"] == s["runs"]
        bad += not same
        print(f"{'SAME' if same else 'DIFF'} {n:26s} slow {s['dt']:6.1f}s fast {f['dt']:6.1f}s "
              f"({len(s['runs'])} runs, ok={s['ok']}/{f['ok']})")
    print(f"{len(names) - bad - skipped}/{len(names) - skipped} bit-exact ({skipped} not compared: too long or no bench runs)")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
