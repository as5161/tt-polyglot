"""Learn-and-Replay end-to-end verification (Roadmap #6).

Demonstrates Polyglot's core thesis: "a chip that learns protocols after it is made."
  1. An unknown protocol waveform drives Core 0 (programs/edge_capture.pga).
  2. tools/polyglot/learn.py ingests the raw (state, TIME) FIFO records, infers
     the timing quantum (clkdiv), and synthesizes a brand-new .pga program.
  3. Core 1 loads and executes the synthesized program, replaying the waveform
     on uo0..uo3.
  4. An independent waveform checker compares Core 1's output against the
     original stimulus (exact pin-state sequence + pulse durations within the
     4-cycle edge_capture sampling tolerance).

    python3 test/proto/test_learn_replay.py

SPDX-License-Identifier: Apache-2.0
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..", "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))

from polyglot.asm import assemble, load_file  # noqa: E402
from polyglot.learn import synthesize_replay  # noqa: E402
from polyglot.run import Bus, load  # noqa: E402
from polyglot.sim import Cluster  # noqa: E402

UI0 = 16
UO0 = 8


def capture_unknown(stim_segs):
    """Run Core 0 with edge_capture.pga on [(state, duration_cycles), ...]."""
    m = Cluster(aw=8, nc=1)
    bus = Bus(m)
    p_cap = load_file(os.path.join(ROOT, "programs", "edge_capture.pga"))
    load(bus, p_cap, 0, 0)
    bus.cyc(1, 0, 0xA0, 1 | (1 << 4) | (1 << 8))

    # Build cycle-indexed stimulus starting after 100 idle cycles
    events = []
    t = 100
    for st, dur in stim_segs:
        events.append((t, st))
        t += dur
    end = t + 200

    words = []
    ei, cur = 0, 0
    core = m.cores[0]
    for cyc in range(end):
        while ei < len(events) and events[ei][0] <= cyc:
            cur = events[ei][1]
            ei += 1
        bus.pins = cur << UI0
        if not core.rx.empty:
            words.append(bus.cyc(0, 1, 0x80 + 5) & 0xFFFF)
        else:
            m.cycle(0, 0, 0, 0, bus.pins)
    for _ in range(16):
        if not core.rx.empty:
            words.append(bus.cyc(0, 1, 0x80 + 5) & 0xFFFF)
        else:
            m.cycle(0, 0, 0, 0, bus.pins)
    return [(words[i], words[i + 1]) for i in range(0, len(words) - 1, 2)]


def replay_and_measure(pga_src, max_cycles=20000):
    """Run synthesized .pga on Core 1 and extract [(state, duration_cycles), ...] on uo0..uo3."""
    m = Cluster(aw=8, nc=2)
    bus = Bus(m)
    prog = assemble(pga_src, "learned_replay")
    load(bus, prog, 1, 0)
    bus.cyc(1, 0, 0xA0, 2 | (2 << 4) | (2 << 8))

    transitions = []
    prev = None
    for cyc in range(max_cycles):
        m.cycle(0, 0, 0, 0, 0)
        val = (m.pout >> UO0) & 0xF
        if prev is None:
            prev = val
            transitions.append((val, cyc))
        elif val != prev:
            transitions.append((val, cyc))
            prev = val
        if m.flags & 1:
            break

    # Skip initial idle 0 before first active edge
    if transitions and transitions[0][0] == 0 and len(transitions) > 1:
        transitions = transitions[1:]
    segs = []
    for i in range(len(transitions) - 1):
        segs.append((transitions[i][0], transitions[i + 1][1] - transitions[i][1]))
    if transitions:
        segs.append((transitions[-1][0], 0))
    return segs, len(prog.words)


def waveforms_match(expected, got, tol=6):
    if len(expected) != len(got):
        return False, f"len {len(got)} != {len(expected)}"
    for i, ((es, ed), (gs, gd)) in enumerate(zip(expected, got)):
        if es != gs:
            return False, f"seg {i}: state {gs} != {es}"
        if ed > 0 and abs(gd - ed) > tol:
            return False, f"seg {i}: dur {gd} != {ed} (tol {tol})"
    return True, f"{len(got)} segments matched"


def main():
    fails = 0

    def check(name, ok, detail=""):
        nonlocal fails
        print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))
        fails += 0 if ok else 1

    # Unknown Protocol A: Custom PWM serial frame (leader 120, short 40, long 80) on pin 0
    proto_a = [
        (1, 120), (0, 40),
        (1, 40), (0, 40),
        (1, 80), (0, 40),
        (1, 40), (0, 80),
        (1, 80), (0, 0),
    ]
    recs_a = capture_unknown(proto_a)
    src_a, div_a, _ = synthesize_replay(recs_a, name="learned_pwm")
    got_a, words_a = replay_and_measure(src_a)
    ok_a, det_a = waveforms_match(proto_a, got_a)
    check("Learn & replay: unknown PWM serial protocol",
          ok_a, f"clkdiv={div_a}, {words_a} words, {det_a}")

    # Unknown Protocol B: Multi-pin 4-bit parallel strobe/handshake on ui0..ui3
    proto_b = [
        (0b0001, 50), (0b0101, 50), (0b0001, 50),
        (0b0011, 50), (0b0111, 50), (0b0011, 50),
        (0b1010, 100), (0b1110, 50), (0b0000, 0),
    ]
    recs_b = capture_unknown(proto_b)
    src_b, div_b, _ = synthesize_replay(recs_b, name="learned_parallel")
    got_b, words_b = replay_and_measure(src_b)
    ok_b, det_b = waveforms_match(proto_b, got_b)
    check("Learn & replay: unknown 4-pin parallel strobe protocol",
          ok_b, f"clkdiv={div_b}, {words_b} words, {det_b}")

    # Negative/mutant checks: prove the checker catches timing & state errors
    bad_timing = src_a.replace(f".clkdiv {div_a}", f".clkdiv {div_a + 15}", 1)
    got_bt, _ = replay_and_measure(bad_timing)
    ok_bt, _ = waveforms_match(proto_a, got_bt)
    check("Mutant killed: wrong inferred clkdiv", not ok_bt)

    bad_state = src_b.replace("set pins, 5", "set pins, 6", 1)
    got_bs, _ = replay_and_measure(bad_state)
    ok_bs, _ = waveforms_match(proto_b, got_bs)
    check("Mutant killed: wrong replayed pin state", not ok_bs)

    print("learn_replay:", "all passed" if not fails else f"{fails} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
