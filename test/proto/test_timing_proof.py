"""`.timing` contracts: static proof, model cross-check and program mutants.

  1. Every annotated program in programs/ passes `.timing` statically.
  2. The cycle-accurate model never produces an interval the static analysis
     excluded (timing_xcheck), for each annotated program under stimulus.
  3. Timing mutants (a changed delay, a changed clkdiv) are caught: statically
     (FAIL) for delays, and by the model cross-check for the program as built.
  4. The reaction-latency formula  T*clkdiv+1 .. T*clkdiv+clkdiv  matches the
     model over every input phase.
  5. Honesty: data-dependent loops, `out pc` and the path cap give UNKNOWN.

    python3 test/proto/test_timing_proof.py

SPDX-License-Identifier: Apache-2.0
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..", "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))

from polyglot.asm import assemble  # noqa: E402
from polyglot.timing import analyze, blocking_pcs, check_directives  # noqa: E402
from polyglot.timing_xcheck import _intervals, check, observe, react_latency  # noqa: E402

FAILS = []


def ok(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


def src(name):
    with open(os.path.join(ROOT, "programs", name + ".pga")) as f:
        return f.read()


# program, words to push, cycles to run
STIM = {
    "uart_tx": ([0x55, 0xA3, 0xFF], 60000),
    "ws2812": ([0xA5C3, 0x0F0F, 0xFFFF, 0x0000], 6000),
    "spi_master": ([0xA5, 0x3C, 0xFF], 4000),
}


def statuses(prog):
    return [c["status"] for c in check_directives(prog)]


def main():
    # 1 + 2: static proof and model cross-check on the real programs
    for name, (push, cycles) in STIM.items():
        prog = assemble(src(name), name)
        st = statuses(prog)
        ok(st and all(s == "PASS" for s in st), f"{name}: {len(st)} .timing contracts proven statically")
        obs = observe(prog, cycles, push)
        n, problems = check(prog, obs)
        ok(not problems and n > 0, f"{name}: model agrees on {n} observed intervals {problems[:2]}")

    # 3: mutants.  Each is a one-line change to the program text.
    mutants = {
        "uart_tx": [("data bit one tick long", "jmp x-- bit            [6]", "jmp x-- bit            [7]"),
                    ("start bit one tick short", "set x, 7        side 0 [7]", "set x, 7        side 0 [6]"),
                    ("stop bit one tick long", "pull            side 1 [7]", "pull            side 1 [8]")],
        "ws2812": [("T0H 5 ticks", "jmp !x zero     side 1 [3]", "jmp !x zero     side 1 [4]"),
                   ("T1H tail 5 ticks", "jmp bit         side 1 [3]", "jmp bit         side 1 [4]"),
                   ("bit cell 11 ticks", "out x, 1        side 0 [3]", "out x, 1        side 0 [2]")],
        "spi_master": [("SCK low 3 ticks", "out pins, 1     side 0 [1]", "out pins, 1     side 0 [2]"),
                       ("SCK high 3 ticks", "jmp x-- bit     side 1", "jmp x-- bit     side 1 [1]")],
    }
    for name, muts in mutants.items():
        for desc, a, b in muts:
            text = src(name)
            assert a in text, (name, a)
            m = assemble(text.replace(a, b, 1), name)
            st = statuses(m)
            ok("FAIL" in st, f"{name} mutant '{desc}': caught statically ({st.count('FAIL')} contract(s) FAIL)")
    # a wrong clkdiv changes the model's cycles per tick: the static tick contracts still
    # hold, so the cross-check (cycles) is what catches it
    prog = assemble(src("uart_tx").replace(".clkdiv 65", ".clkdiv 64"), "uart_tx")
    obs = observe(prog, 60000, [0x55])
    real = assemble(src("uart_tx"), "uart_tx")
    bad = [d for d in _intervals(obs, real.labels["bit"], real.labels["bit"], False, blocking_pcs(real))
           if d != 8 * 65]
    ok(bool(bad), "uart_tx mutant 'clkdiv 64': model bit time differs from the 65-clock contract")

    # 4: reaction latency formula against the model
    for body, T in (("wait 1 gpio 16", 1), ("wait 1 gpio 16 [2]", 3), ("wait 1 gpio 16\n    nop", 2)):
        for d in (1, 2, 3, 4, 7):
            text = f""".program r
.clkdiv {d}
.set uo0 1
.timing react w {T}
.wrap_target
w:
    {body}
    set pins, 1
    wait 0 gpio 16
    set pins, 0
.wrap
"""
            prog = assemble(text, "r")
            res = check_directives(prog)[0]
            lo, hi = react_latency(prog, "w")
            good = res["status"] == "PASS" and res["ticks"] == [T] and (lo, hi) == (T * d + 1, T * d + d)
            ok(good, f"react T={T} clkdiv={d}: static {res['status']} {res['ticks']}, model {lo}..{hi} clk, formula {T * d + 1}..{T * d + d}")
    prog = assemble(".program r\n.clkdiv 2\n.set uo0 1\n.timing react w 1\n.wrap_target\nw:\n wait 1 gpio 16 [2]\n set pins, 1\n.wrap\n", "r")
    ok(statuses(prog) == ["FAIL"], "react bound 1 < 3 ticks is FAIL")

    # 5: honesty cases
    cases = {
        "counted loop between the end points is UNKNOWN":
            ".program t\n.side uo0 1\n.timing exact a b 3\na:\n set x, 3 side 1\nl:\n nop\n jmp x-- l\nb:\n nop side 0\n",
        "out pc is dynamic, UNKNOWN":
            ".program t\n.side uo0 1\n.timing exact a b 2\na:\n out pc, 8 side 1\nb:\n nop side 0\n",
        "start on a blocking instruction needs 'after'":
            ".program t\n.side uo0 1\n.timing exact a b 2\na:\n wait 1 gpio 16\nb:\n nop side 0\n",
        "unknown label is an ERROR":
            ".program t\n.timing exact a nowhere 2\na:\n nop\n",
    }
    want = {"counted loop between the end points is UNKNOWN": "UNKNOWN", "out pc is dynamic, UNKNOWN": "UNKNOWN",
            "start on a blocking instruction needs 'after'": "UNKNOWN", "unknown label is an ERROR": "ERROR"}
    for desc, text in cases.items():
        prog = assemble(text, "t")
        ok(statuses(prog) == [want[desc]], f"{desc}: {statuses(prog)}")
    rep = analyze(assemble(cases["unknown label is an ERROR"], "t"))
    ok(bool(rep["errors"]), "ERROR/FAIL verdicts become analyzer errors (pgasm --check-timing exits 1)")

    # 6: end-point alternatives (`a|b`) and error-exit exclusions (`!lbl`), on can_rx
    rx = src("can_rx")
    ok(statuses(assemble(rx, "can_rx")) == ["PASS"] * 5, f"can_rx contracts: {statuses(assemble(rx, 'can_rx'))}")
    mut = rx.replace("hl0_st:\n    set y, 4        [8]", "hl0_st:\n    set y, 4        [9]")
    ok(mut != rx and "FAIL" in statuses(assemble(mut, "can_rx")), "can_rx stuff-bit pad +1 tick is FAIL")
    mut = rx.replace("    set pins, 0     [11]", "    set pins, 0     [10]")
    ok(mut != rx and "FAIL" in statuses(assemble(mut, "can_rx")), "can_rx ACK slot -1 tick is FAIL")
    t = ".program t\n.timing exact a b|c 2 !e\na:\n jmp !x e\n nop\nb:\n nop\nc:\n nop\ne:\n jmp b [9]\n"
    ok(statuses(assemble(t, "t")) == ["PASS"], f"alternative end points + excluded exit: {statuses(assemble(t, 't'))}")
    ok(statuses(assemble(t.replace(" !e", ""), "t")) != ["PASS"], "same without the exclusion is not PASS")

    print("timing_proof:", "all passed" if not FAILS else f"{len(FAILS)} FAILED")
    sys.exit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
