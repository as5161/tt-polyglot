"""Protocol library runner: every program in programs/ is checked by an outside
decoder (sigrok's libsigrokdecode, via sigrok-cli) or an independent model, and
attacked with auto-generated program mutants.

    python3 test/sigrok/runner.py                 # all cases
    python3 test/sigrok/runner.py uart spi        # cases whose name contains a word
    python3 test/sigrok/runner.py --mutants 12    # + 12 mutants per program
    python3 test/sigrok/runner.py --table         # markdown table for the docs

A case is a function `fn(patch)` that loads its program through
`Bench.load(..., patch=patch)` and returns (ok, detail). A mutant is a patch
that changes one instruction (see `candidates` for the seven operators); the
case must fail. Survivors are printed so each can be judged.

SPDX-License-Identifier: Apache-2.0
"""
import os
import re
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, HERE)

CASES = []


def case(name, prog, checker, what):
    """Register a case. prog: program under test (path from the repo root).
    checker: 'sigrok:<decoder>' or 'model'. what: one line for the table."""
    def deco(fn):
        CASES.append(dict(name=name, prog=prog, checker=checker, what=what, fn=fn))
        return fn
    return deco


INSTR = re.compile(r"^(\s+)([a-z]+)\b([^;]*?)(\s*;.*)?$")


FLIPS = [("jmp !x ", "jmp !y "), ("jmp !y ", "jmp !x "), ("jmp x-- ", "jmp y-- "),
         ("jmp y-- ", "jmp x-- "), ("jmp pin ", "jmp !pin "), ("jmp !pin ", "jmp pin "),
         ("jmp !osre ", "jmp txne "), ("jmp txne ", "jmp !osre ")]


def candidates(src):
    """Every one-instruction mutation of a program, by operator:
      count  - an immediate loaded into X/Y +-1 (bit, byte and slot counts)
      wait   - wait polarity inverted
      jmp    - jump condition swapped (X/Y, pin/!pin, !osre/txne)
      shift  - IN/OUT width +-1, or pins <-> null as the source/destination
      mov    - a MOV source's inversion added or removed
      side   - one side-set bit flipped
      delay  - one more tick on an instruction"""
    lines = src.split("\n")
    out = []
    for i, l in enumerate(lines):
        m = INSTR.match(l)
        if not m or l.strip().startswith(".") or l.strip().endswith(":"):
            continue
        body, sep, cmt = l.partition(";")
        tail = sep + cmt

        def add(kind, nb):
            if nb != body:
                out.append((f"line {i + 1} {kind}", "\n".join(lines[:i] + [nb + tail] + lines[i + 1:])))
        mm = re.search(r"\bset ([xy]), (0x[0-9a-fA-F]+|\d+)", body)
        if mm:
            v = int(mm.group(2), 0)
            nv = v + 1 if v < 255 else v - 1
            add("count", body[:mm.start(2)] + str(nv) + body[mm.end(2):])
        mm = re.search(r"\bwait ([01]) ", body)
        if mm:
            add("wait", body[:mm.start(1)] + str(1 - int(mm.group(1))) + body[mm.end(1):])
        for a, b in FLIPS:
            if a in body:
                add("jmp", body.replace(a, b, 1))
                break
        mm = re.search(r"\b(in|out) (pins|null), (\d+)", body)
        if mm:
            n = int(mm.group(3))
            if n > 1:
                add("shift", body[:mm.start(3)] + str(n - 1) + body[mm.end(3):])
            add("shift", body[:mm.start(2)] + ("null" if mm.group(2) == "pins" else "pins") + body[mm.end(2):])
        mm = re.search(r"\bmov (\w+), ([!~]?)(\w+)", body)
        if mm:
            src_ = mm.group(3) if mm.group(2) else "!" + mm.group(3)
            add("mov", body[:mm.start(2)] + src_ + body[mm.end(3):])
        mm = re.search(r"side (\d+)", body)
        if mm:
            add("side", body[:mm.start(1)] + str(int(mm.group(1)) ^ 1) + body[mm.end(1):])
        md = re.search(r"\[(\d+)\]", body)
        add("delay", (body[:md.start()] + f"[{int(md.group(1)) + 1}]" + body[md.end():]) if md
            else body.rstrip() + " [1] ")
    return out


def mutants(src, k, seed=1):
    """k mutants drawn evenly over the operators and the whole program
    (deterministic: the same seed gives the same mutants)."""
    import random
    cands = candidates(src)
    rnd = random.Random(seed)
    by = {}
    for c in cands:
        by.setdefault(c[0].split()[-1], []).append(c)
    for v in by.values():
        rnd.shuffle(v)
    out, kinds = [], sorted(by)
    while len(out) < k and any(by.values()):
        for kd in kinds:
            if by[kd] and len(out) < k:
                out.append(by[kd].pop())
    return out


def load_cases():
    import runner          # the module the cases register into (not __main__)
    import cases  # noqa: F401
    import cases_b  # noqa: F401
    import cases_c  # noqa: F401
    import cases_d  # noqa: F401
    import cases_e  # noqa: F401
    import cases_f  # noqa: F401
    return runner.CASES


def main(argv):
    nm = 0
    if "--mutants" in argv:
        nm = int(argv[argv.index("--mutants") + 1])
    table = "--table" in argv
    words = [a for a in argv if not a.startswith("--") and not a.isdigit()]
    allc = load_cases()
    sel = [c for c in allc if not words or any(w in c["name"] for w in words)]
    fails, kills, total_m = [], 0, 0
    ops = {}
    rows = []
    t0 = time.time()
    for c in sel:
        t = time.time()
        try:
            ok, detail = c["fn"](None)
        except Exception as e:
            ok, detail = False, f"exception: {e!r}"
            traceback.print_exc()
        mres = ""
        if ok and nm:
            src = open(os.path.join(ROOT, c["prog"])).read()
            if getattr(c["fn"], "wrapped", False):
                ms = []
                mres = " mutants: n/a (own suite)"
            else:
                ms = mutants(src, nm)
            k = 0
            for label, msrc in ms:
                kind = label.split()[-1]
                ops.setdefault(kind, [0, 0])[1] += 1
                try:
                    mok, _ = c["fn"](lambda s, msrc=msrc: msrc)
                except Exception:
                    mok = False
                if not mok:
                    k += 1
                    ops[kind][0] += 1
                else:
                    print(f"   survived: {c['name']} {label}")
            kills += k
            total_m += len(ms)
            if ms:
                mres = f" mutants {k}/{len(ms)}"
        print(f"{'PASS' if ok else 'FAIL'} {c['name']:<26} {time.time() - t:5.1f}s {detail}{mres}")
        rows.append((c, ok, mres))
        if not ok:
            fails.append(c["name"])
    print(f"\n{len(sel) - len(fails)}/{len(sel)} cases passed in {time.time() - t0:.0f}s"
          + (f"; mutants killed {kills}/{total_m}" if nm else ""))
    if nm:
        print("by operator: " + ", ".join(f"{o} {a}/{b}" for o, (a, b) in sorted(ops.items())))
    if os.environ.get("PG_TIMING_XCHECK") and not nm:
        from polyglot.timing_xcheck import RECORDER
        ncon, nobs, problems, per = RECORDER.report()
        nint = sum(v[1] for v in per.values())
        print(f"\n.timing cross-check: {nobs}/{ncon} contracts observed on the model under these "
              f"stimuli ({nint} intervals), {len(problems)} disagreeing with the static analysis")
        for p in problems:
            print("  DISAGREE " + p)
        if "--xcheck-list" in argv:
            for (pname, spec), (res, n, bad) in sorted(per.items()):
                print(f"  {pname:20s} {n:7d} {'BAD' if bad else 'ok '} .timing {spec}")
        if problems:
            fails.append("timing cross-check")
    if table:
        print("\n| program | checked by | what |\n|---|---|---|")
        for c, ok, _ in rows:
            print(f"| `{os.path.basename(c['prog'])}` | {c['checker']} | {c['what']} |")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
