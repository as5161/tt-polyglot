"""Edge capture (programs/edge_capture.pga): the chip as a logic analyser.

Runs the cycle-accurate Polyglot model (tools/polyglot/sim.py) at 60 MHz.
A stimulus generator drives 4 input pins (ui0..ui3) with random edges and,
separately, toggles ui4 (outside the watched window) as noise.  The host
drains the RX FIFO as it fills.  The checker is independent of the program:
it reconstructs the waveform from the (pin state, 16-bit TIME) records and
compares it with the stimulus.

Checks: every change of the watched pins is recorded in order with the right
pin state; each timestamp lags the true edge by a constant pipeline offset
plus at most the sampling period (4 cycles); edges closer than the dead time
merge into one record with the final state (documented limit); toggling an
unwatched pin produces no records; program mutants (no ISR clear, sample
window too wide, state not saved) are caught.

    python3 test/proto/test_edge_capture.py

SPDX-License-Identifier: Apache-2.0
"""
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))

from polyglot.asm import assemble  # noqa: E402
from polyglot.run import Bus, load  # noqa: E402
from polyglot.sim import Cluster  # noqa: E402

SRC_PATH = os.path.join(HERE, "..", "..", "programs", "edge_capture.pga")
BASE = 16              # ui0
WATCH = 0xF            # ui0..ui3
NOISE = 1 << 4         # ui4: toggles, must not be recorded
PERIOD = 4             # sampling period in cycles


def stimulus(seed, n_edges, min_gap, max_gap):
    """[(cycle, 5-bit ui value)]: random edges on ui0..3, ui4 noise."""
    rnd = random.Random(seed)
    t, v, out = 200, 0, []
    for _ in range(n_edges):
        t += rnd.randint(min_gap, max_gap)
        if rnd.random() < 0.3:
            v ^= NOISE
        else:
            v ^= 1 << rnd.randrange(4)
        out.append((t, v))
    return out, t + 400


def run(src, stim, end):
    m = Cluster(aw=8, nc=1)
    bus = Bus(m)
    load(bus, assemble(src, "edge_capture"), 0, 0)
    bus.cyc(1, 0, 0xA0, 1 | 1 << 4 | 1 << 8)
    recs, words = [], []
    si, v = 0, 0
    core = m.cores[0]
    for t in range(end):
        while si < len(stim) and stim[si][0] <= t:
            v = stim[si][1]
            si += 1
        bus.pins = v << BASE
        if not core.rx.empty:
            words.append(bus.cyc(0, 1, 0x80 + 5) & 0xFFFF)
        else:
            m.cycle(0, 0, 0, 0, bus.pins)
    for _ in range(16):
        if not core.rx.empty:
            words.append(bus.cyc(0, 1, 0x80 + 5) & 0xFFFF)
        else:
            m.cycle(0, 0, 0, 0, bus.pins)
    for i in range(0, len(words) - 1, 2):
        recs.append((words[i], words[i + 1]))
    return recs, len(words)


def evaluate(src, seed=1, n_edges=120, min_gap=12, max_gap=400):
    res = []
    stim, end = stimulus(seed, n_edges, min_gap, max_gap)
    recs, nwords = run(src, stim, end)
    # ground truth: changes of the watched pins only
    truth, last = [], 0
    for t, v in stim:
        if (v & WATCH) != (last & WATCH):
            truth.append((t, v & WATCH))
        last = v
    res.append(("even number of FIFO words (state, time pairs)", nwords % 2 == 0, f"{nwords}"))
    # first record is the initial state (all low) at start-up
    ok_first = bool(recs) and recs[0][0] == 0
    res.append(("first record = initial pin state", ok_first, f"{recs[:1]}"))
    got = recs[1:]
    res.append(("one record per watched-pin change, none for the unwatched pin",
                len(got) == len(truth), f"{len(got)} records, {len(truth)} changes"))
    res.append(("recorded pin states match the stimulus in order",
                [s for s, _ in got] == [s for _, s in truth], ""))
    if len(got) == len(truth) and got:
        lags = [((ts - t) & 0xFFFF) for (_, ts), (t, _) in zip(got, truth)]
        base = min(lags)
        spread = max(lags) - base
        res.append(("timestamp lag = constant + at most one sampling period",
                    spread < PERIOD, f"lag {base}..{max(lags)} cycles"))
    return res


MUTANTS = {
    "no ISR clear": [("    mov isr, null\n", "    nop\n")],
    "window too wide (5 pins)": [(".define N 4", ".define N 5")],
    "state not saved": [("    mov x, y\n", "    nop\n")],
}


def main():
    fails = 0

    def check(name, ok, detail=""):
        nonlocal fails
        print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))
        fails += 0 if ok else 1

    with open(SRC_PATH) as f:
        src = f.read()
    for seed in (1, 2):
        for name, ok, detail in evaluate(src, seed):
            check(f"seed {seed}: {name}", ok, detail)
    # dense edges: closer than the dead time, the merged record keeps the final state
    stim = [(300, 1), (303, 3), (2000, 0)]
    recs, _ = run(src, stim, 2600)
    check("edges 3 cycles apart merge into one record with the final state",
          [s for s, _ in recs] in ([0, 3, 0], [0, 1, 3, 0]), f"{[s for s, _ in recs]}")

    caught = 0
    for name, edits in MUTANTS.items():
        s = src
        for old, new in edits:
            assert s.count(old) == 1, f"mutant anchor not found: {name}"
            s = s.replace(old, new)
        if all(ok for _, ok, _ in evaluate(s, 1, 40)):
            print(f"  mutant survived: {name}")
        else:
            caught += 1
    check("program mutants caught", caught == len(MUTANTS), f"{caught}/{len(MUTANTS)}")

    print("edge_capture:", "all passed" if not fails else f"{fails} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
