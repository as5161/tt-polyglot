"""NEC IR transmitter (programs/ir_nec_tx.pga) against an IR receiver/decoder model.

Runs the cycle-accurate Polyglot model (tools/polyglot/sim.py) at 60 MHz.
The decoder is written from the NEC protocol description, not from the ISA:

  - carrier: each burst is a train of LED pulses; the pulse rate must be
    38 kHz +-2 % (the pass band of a 38 kHz IR receiver module) with a duty
    cycle of 25..50 %
  - envelope: pulses closer than 2 carrier periods belong to one burst; a
    burst lasts (pulse count x carrier period), like the output of an IR
    receiver module; the space is the gap from there to the next burst
  - message: 9 ms leader burst, 4.5 ms space, 32 bits LSB first (address,
    ~address, command, ~command) in pulse-distance code: 562.5 us burst, then
    562.5 us space for 0 or 1687.5 us space for 1, then a 562.5 us stop
    burst.  Every burst and space must be within +-5 %
  - standard NEC: address and command are followed by their complements;
    extended NEC: a 16-bit address, the command is still complemented
  - repeat period: the next message's leader starts >= 108 ms after the
    previous one (-5 %)

Checks: a standard and an extended-address message, queued back to back (4
FIFO words), decode with correct timing; program mutants (33 kHz carrier,
2/3 duty, '1' space equal to '0' space, MSB first, short leader) are caught
on the first 20 ms of the waveform.

This test simulates ~280 ms of 60 MHz clock in all (1.5 to 2 minutes in Python).

    python3 test/proto/test_ir_nec.py

SPDX-License-Identifier: Apache-2.0
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))

from polyglot.asm import assemble  # noqa: E402
from polyglot.run import Bus, load  # noqa: E402
from polyglot.sim import Cluster  # noqa: E402

SRC_PATH = os.path.join(HERE, "..", "..", "programs", "ir_nec_tx.pga")
PIN = 8 + 2            # uo2
US = 60                # cycles per microsecond
F_CARRIER = 38_000


def run(src, words, cycles):
    """Push the words up front (the FIFO holds 4), then run.  Returns the line
    as a list of (cycle, new level) transitions."""
    m = Cluster(aw=8, nc=1)
    bus = Bus(m)
    load(bus, assemble(src, "ir_nec_tx"), 0, 0)
    for w in words:
        bus.cyc(1, 0, 0x80 + 5, w)
    bus.cyc(1, 0, 0xA0, 1 | 1 << 4 | 1 << 8)
    edges, last = [], 0
    cyc = m.cycle
    for t in range(cycles):
        cyc()
        v = (m.pout >> PIN) & 1
        if v != last:
            edges.append((t, v))
            last = v
    return edges


def bursts(edges):
    """Envelope detector.  Returns [(start, length, n_pulses, period, duty)]."""
    rises = [t for t, v in edges if v]
    falls = [t for t, v in edges if not v]
    highs = {r: f - r for r, f in zip(rises, falls)}
    out, grp = [], []
    gap = 2 * 60e6 / F_CARRIER
    for r in rises:
        if grp and r - grp[-1] > gap:
            out.append(grp)
            grp = []
        grp.append(r)
    if grp:
        out.append(grp)
    res = []
    for g in out:
        per = (g[-1] - g[0]) / (len(g) - 1) if len(g) > 1 else 0
        duty = (sum(highs.get(r, 0) for r in g) / len(g)) / per if per else 0
        res.append((g[0], len(g) * per, len(g), per, duty))
    return res


def within(v_cyc, nominal_us, tol=0.05):
    return abs(v_cyc / US / nominal_us - 1) <= tol


def decode(edges, end):
    """Returns (messages, errors).  A message is a dict with start, bits,
    and a list of timing errors; `end` is the last simulated cycle."""
    bs = bursts(edges)
    msgs, errors = [], []
    for s, ln, n, per, duty in bs:
        if per and not abs(60e6 / per / F_CARRIER - 1) <= 0.02:
            errors.append(f"carrier {60e6 / per / 1000:.2f} kHz at {s}")
        if per and not 0.25 <= duty <= 0.5:
            errors.append(f"duty {duty:.2f} at {s}")
    i = 0
    while i < len(bs):
        s, ln = bs[i][0], bs[i][1]
        if not within(ln, 9000):
            errors.append(f"burst of {ln / US:.0f} us at {s} where a 9 ms leader was expected")
            i += 1
            continue
        m = {"start": s, "bits": [], "err": []}
        msgs.append(m)
        nxt = bs[i + 1][0] if i + 1 < len(bs) else end
        if not within(nxt - (s + ln), 4500):
            m["err"].append(f"leader space {(nxt - s - ln) / US:.0f} us")
        i += 1
        while i < len(bs) and len(m["bits"]) < 32:
            s, ln = bs[i][0], bs[i][1]
            if i + 1 >= len(bs):        # no burst after this one: the window
                i = len(bs)             # ended (or the stop burst is missing)
                break
            sp = bs[i + 1][0] - (s + ln)
            if not within(ln, 562.5):
                m["err"].append(f"bit {len(m['bits'])} burst {ln / US:.0f} us")
            if within(sp, 562.5):
                m["bits"].append(0)
            elif within(sp, 1687.5):
                m["bits"].append(1)
            else:
                m["err"].append(f"bit {len(m['bits'])} space {sp / US:.0f} us")
                m["bits"].append(None)
            i += 1
        if len(m["bits"]) == 32:
            if i < len(bs):
                s, ln = bs[i][0], bs[i][1]
                m["stop"] = ln
                if not within(ln, 562.5):
                    m["err"].append(f"stop burst {ln / US:.0f} us")
                i += 1
            else:
                m["stop"] = None
    return msgs, errors


def fields(bits):
    if None in bits or len(bits) != 32:
        return None
    v = sum(b << k for k, b in enumerate(bits))
    return v & 0xFF, (v >> 8) & 0xFF, (v >> 16) & 0xFF, (v >> 24) & 0xFF


def words_for(addr, cmd, extended=False):
    a = addr if extended else (addr & 0xFF) | ((~addr & 0xFF) << 8)
    return [a, (cmd & 0xFF) | ((~cmd & 0xFF) << 8)]


MSGS = [(0x59, 0x16, False), (0xE31C, 0x0C, True)]
FULL = int(0.177 * 60e6)
PREFIX = int(0.020 * 60e6)


def evaluate(src, msgs=MSGS, cycles=FULL):
    """Returns a list of (name, ok, detail).  With a short `cycles` only the
    part of the first message inside the window is checked."""
    words = []
    for a, c, e in msgs:
        words += words_for(a, c, e)
    edges = run(src, words, cycles)
    got, errors = decode(edges, cycles)
    res = [("carrier 38 kHz +-2 %, duty 25..50 % in every burst", not errors, "; ".join(errors[:3]))]
    full = cycles == FULL
    if full:
        res.append(("message count", len(got) == len(msgs), f"{len(got)}"))
    for k, ((a, c, e), m) in enumerate(zip(msgs, got)):
        lab = f"message {k} ({'extended ' if e else ''}addr {a:#x}, cmd {c:#04x})"
        res.append((f"{lab}: leader, bits, stop burst within +-5 %", not m["err"], "; ".join(m["err"][:3])))
        want = [(w >> b) & 1 for w in words_for(a, c, e) for b in range(16)]
        if not full:
            n = len(m["bits"])
            res.append((f"{lab}: first {n} bits", n > 0 and m["bits"] == want[:n], ""))
            break
        f = fields(m["bits"])
        ok = f is not None and f[2] == c and f[3] == (~c & 0xFF) and (
            (f[1] << 8 | f[0]) == a if e else (f[0] == a and f[1] == (~a & 0xFF)))
        res.append((f"{lab}: 32 bits LSB first, complements", ok, f"{f}"))
        res.append((f"{lab}: stop burst present", m.get("stop") is not None, ""))
        if k:
            d = (m["start"] - got[k - 1]["start"]) / US / 1000
            res.append((f"{lab}: starts >= 108 ms after the previous leader", d >= 108 * 0.95, f"{d:.1f} ms"))
    if full:
        res.append(("LED off after the last message", not edges or edges[-1][1] == 0, ""))
    return res


MUTANTS = {
    "33 kHz carrier": [(".clkdiv 526", ".clkdiv 600")],
    "2/3 duty": [("bb: nop             side 1", "bb: nop             side 1 [1]"),
                  ("    jmp y-- bb      side 0 [1]", "    jmp y-- bb      side 0 [0]")],
    "'1' space = '0' space": [("    set x, 22", "    set x, 6 ")],
    "MSB first": [(".shift  out right", ".shift  out left ")],
    "leader burst 2.3 ms": [("    set yh, 1       side 0", "    set yh, 0       side 0")],
}


def main():
    fails = 0

    def check(name, ok, detail=""):
        nonlocal fails
        print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))
        fails += 0 if ok else 1

    with open(SRC_PATH) as f:
        src = f.read()
    for name, ok, detail in evaluate(src):
        check(name, ok, detail)
    # the 20 ms prefix check that the mutants get must pass on the real program
    pre = evaluate(src, MSGS[:1], PREFIX)
    check("20 ms prefix check (used for the mutants) passes", all(ok for _, ok, _ in pre) and len(pre) == 3)

    caught = 0
    for name, edits in MUTANTS.items():
        s = src
        for old, new in edits:
            assert s.count(old) == 1, f"mutant anchor not found: {name}"
            s = s.replace(old, new)
        r = evaluate(s, MSGS[:1], PREFIX)
        if len(r) == 3 and all(ok for _, ok, _ in r):
            print(f"  mutant survived: {name}")
        else:
            caught += 1
    check("program mutants caught", caught == len(MUTANTS), f"{caught}/{len(MUTANTS)}")

    print("ir_nec_tx:", "all passed" if not fails else f"{fails} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
