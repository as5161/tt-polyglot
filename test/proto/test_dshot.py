"""DShot600 (programs/dshot600.pga) against an ESC-side decoder model.

Runs the cycle-accurate Polyglot model (tools/polyglot/sim.py) at 60 MHz
(1 cycle = 16.67 ns).  The program uses the v2.1 fractional divider
(.clkdiv 12.5) to get exactly 100 cycles (1.667 us) per bit.

The decoder works like an ESC: it finds rising edges, measures each high
time, and decides 1 / 0 by comparing with half a bit period.  A frame ends
after the line stays low for longer than 2 bit periods.

Checks, per frame:
  - 16 bits, MSB first; CRC = (v ^ v >> 4 ^ v >> 8) & 0xF matches
  - bit period 1.667 us +-3 %, T1H 1.25 us +-5 %, T0H 0.625 us +-5 %
    (both with the fractional divider's 12/13-cycle tick jitter)
  - throttle and telemetry bit decoded; back-to-back frames do not merge

    python3 test/proto/test_dshot.py

SPDX-License-Identifier: Apache-2.0
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))

from polyglot.asm import load_file  # noqa: E402
from polyglot.run import Bus, load  # noqa: E402
from polyglot.sim import Cluster  # noqa: E402

PIN = 8 + 2            # uo2 in the pin space
BIT = 100              # cycles per bit at 60 MHz (1.667 us)


def frame(throttle, telemetry=0):
    v = (throttle & 0x7FF) << 1 | (telemetry & 1)
    crc = (v ^ (v >> 4) ^ (v >> 8)) & 0xF
    return v << 4 | crc


def decode(trace):
    """trace: list of line levels, one per cycle.  Returns list of frames:
    (bits, highs, periods)."""
    rises = [i for i in range(1, len(trace)) if trace[i] and not trace[i - 1]]
    frames, cur = [], None
    prev_rise = None
    for r in rises:
        h = 0
        while r + h < len(trace) and trace[r + h]:
            h += 1
        if prev_rise is None or r - prev_rise > 2 * BIT:
            cur = {"bits": [], "highs": [], "periods": []}
            frames.append(cur)
        else:
            cur["periods"].append(r - prev_rise)
        cur["bits"].append(1 if h > BIT // 2 else 0)
        cur["highs"].append(h)
        prev_rise = r
    return frames


def run(words, gaps, cycles):
    """Push each frame when the TX FIFO is empty and `gaps` cycles passed."""
    m = Cluster(aw=8)
    bus = Bus(m)
    load(bus, load_file(os.path.join(HERE, "..", "..", "programs", "dshot600.pga")), 0, 0)
    bus.cyc(1, 0, 0xA0, 1 | 1 << 4 | 1 << 8)
    q = list(words)
    trace = []
    wait = 0
    for _ in range(cycles):
        level = (m.pout >> PIN) & 1
        trace.append(level)
        if q and wait <= 0 and m.cores[0].tx.empty:
            bus.cyc(1, 0, 0x80 + 5, q.pop(0))
            wait = gaps
        else:
            bus.cyc()
            wait -= 1
    return trace


def main():
    fails = 0

    def check(name, ok, detail=""):
        nonlocal fails
        print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))
        fails += 0 if ok else 1

    cmds = [(0, 0), (48, 0), (1046, 1), (2047, 0), (1, 1)]
    words = [frame(t, tl) for t, tl in cmds]
    trace = run(words, gaps=16 * BIT + 4 * BIT, cycles=len(words) * 22 * BIT + 2000)
    frames = decode(trace)
    check("frame count", len(frames) == len(words), f"{len(frames)}")
    for (t, tl), w, f in zip(cmds, words, frames):
        bits = f["bits"]
        v = sum(b << (15 - i) for i, b in enumerate(bits)) if len(bits) == 16 else None
        check(f"frame {t:4d}/{tl}: 16 bits, value", v == w, f"{len(bits)} bits, {hex(v) if v is not None else v}")
        if v is not None:
            val = v >> 4
            crc_ok = (v & 0xF) == ((val ^ (val >> 4) ^ (val >> 8)) & 0xF)
            check(f"frame {t:4d}/{tl}: CRC, throttle, telemetry", crc_ok and val >> 1 == t and val & 1 == tl)
        per = f["periods"]
        ones = [h for h, b in zip(f["highs"], bits) if b]
        zeros = [h for h, b in zip(f["highs"], bits) if not b]
        check(f"frame {t:4d}/{tl}: bit period 1.667 us +-3 %", all(97 <= p <= 103 for p in per),
              f"{min(per)}..{max(per)} cycles")
        check(f"frame {t:4d}/{tl}: T1H 1.25 us / T0H 0.625 us +-5 %",
              all(71 <= h <= 79 for h in ones) and all(35 <= h <= 40 for h in zeros),
              f"T1H {sorted(set(ones))} T0H {sorted(set(zeros))}")

    print("dshot600:", "all passed" if not fails else f"{fails} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
