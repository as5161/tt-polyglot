"""Every one-instruction change of every program: who notices?

    python3 test/rtl/mutants.py build/rtl [--shard 0/8] [--json OUT] [names]
    python3 test/rtl/mutants.py --sum SHARD.json...

A change is one of the seven kinds of runner.py: a count off by one, a wait or a jump
on the wrong thing, a bit too few, a value or a side-set bit inverted, one tick more.  The
program's own timing contracts are asked first, as the assembler would before anything runs;
then its test, on the chip's RTL through the pins.  The survivors are listed: either
the protocol does not care (an idle time one tick longer), or a test is missing.

SPDX-License-Identifier: Apache-2.0
"""
import json
import os
import signal
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path[:0] = [HERE, os.path.join(ROOT, "tools"), os.path.join(ROOT, "test", "sigrok")]
import rtl_bench as rb  # noqa: E402
from polyglot import bench, timing  # noqa: E402
from polyglot.asm import AsmError, assemble  # noqa: E402

LIMIT = 40              # seconds: a program that hangs has been noticed


class Slow(Exception):
    pass


def alarm(*_):
    raise Slow


def contracts(src):
    """True if every contract still holds."""
    try:
        res = timing.check_directives(assemble(src, "mutant"))
    except (AsmError, ValueError, KeyError):
        return False
    return all(r["status"] == "PASS" for r in res)


def passes(test, limit=LIMIT):
    signal.signal(signal.SIGALRM, alarm)
    signal.alarm(limit)
    try:
        return bool(test()[0])
    except Slow:
        return False
    except Exception:                                                      # noqa: BLE001  a bench that falls over has noticed too
        return False
    finally:
        signal.alarm(0)
        for b in rb.LIVE:
            b.close()
        rb.LIVE.clear()


def total(rows):
    n = len(rows)
    by = {v: [r for r in rows if r["noticed"] == v] for v in ("contracts", "test", "nobody")}
    print(f"\n{n} changes of {len({r['program'] for r in rows})} programs: {len(by['contracts'])} noticed by the contracts before running, "
          f"{len(by['test'])} by the test on the chip, {len(by['nobody'])} by nobody ({100 * (n - len(by['nobody'])) / max(n, 1):.0f} % noticed)")
    kinds = sorted({r["kind"] for r in rows})
    print("| kind | changes | contracts | test | nobody |\n|---|---|---|---|---|")
    for k in kinds:
        c = [sum(r["kind"] == k and r["noticed"] == v for r in rows) for v in ("contracts", "test", "nobody")]
        print(f"| {k} | {sum(c)} | {c[0]} | {c[1]} | {c[2]} |")


def main(argv):
    def opt(name, default, conv=str):
        if name in argv:
            i = argv.index(name)
            v = conv(argv[i + 1])
            del argv[i:i + 2]
            return v
        return default
    out = opt("--json", None)
    if "--sum" in argv:
        rows = []
        for f in argv[argv.index("--sum") + 1:]:
            with open(f) as h:
                rows += json.load(h)
        total(rows)
        if out:
            with open(out, "w") as f:
                json.dump(rows, f, indent=1)
        return 0
    shard = opt("--shard", (0, 1), lambda s: tuple(map(int, s.split("/"))))
    rb.open_lib(argv.pop(0))
    bench.Bench = rb.ChipBench
    import runner
    from run import module
    todo = []
    for c in runner.load_cases():
        todo.append((c["name"], os.path.join(ROOT, c["prog"]), lambda src, fn=c["fn"]: fn(lambda _: src) if src else fn(None)))
    r3 = module("round3_run", "heldout/round3/run.py")
    tmp = os.path.join(ROOT, "build", f"mutants{shard[0]}")
    os.makedirs(tmp, exist_ok=True)

    def blind(name):
        def run(src):
            if src:
                with open(os.path.join(tmp, name + ".pga"), "w") as f:
                    f.write(src)
            return dict((n, t) for n, _, t in r3.cases(tmp if src else r3.HERE))[name]()
        return run
    todo += [(n, p, blind(n)) for n, p, _ in r3.cases()]
    jobs = []
    for name, path, test in todo:
        if argv and name not in argv:
            continue
        with open(path) as f:
            src = f.read()
        jobs += [(name, test, src, what, text) for what, text in runner.candidates(src)]
    jobs = [j for i, j in enumerate(jobs) if i % shard[1] == shard[0]]
    print(f"{len(jobs)} changes", flush=True)
    rows, sound, t0 = [], {}, time.time()
    for name, test, src, what, text in jobs:
        if name not in sound:
            sound[name] = passes(lambda: test(None), 600)
            if not sound[name]:
                print(f"{name}: its test fails without a change", flush=True)
        kind = what.split()[-1]
        noticed = "contracts" if not contracts(text) else "nobody" if passes(lambda: test(text)) else "test"
        rows.append(dict(program=name, change=what, kind=kind, noticed=noticed))
        if noticed == "nobody":
            print(f"survived: {name} {what}: {text.splitlines()[int(what.split()[1]) - 1].strip()[:90]}", flush=True)
    total(rows)
    print(f"({time.time() - t0:.0f} s)")
    if out:
        with open(out, "w") as f:
            json.dump(rows, f, indent=1)
    return 0 if all(sound.values()) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
