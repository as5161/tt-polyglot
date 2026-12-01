"""DMX512-A transmitter (programs/dmx512_tx.pga) against a DMX512 receiver model.

Runs the cycle-accurate Polyglot model (tools/polyglot/sim.py) at 60 MHz.
The receiver model is written from ANSI E1.11 (DMX512-A), not from the ISA:

  - a low period >= 88 us is a BREAK (the transmitter must send >= 92 us);
    it must be followed by a MARK AFTER BREAK (transmitter: >= 12 us, < 1 s)
  - a shorter low period starts a slot: 250 kbit/s (4 us/bit), start bit low,
    8 data bits LSB first, 2 stop bits high; every edge inside a slot must
    sit on the 4 us bit grid (+-2 %), the line must stay high through both
    stop bits (MTBS >= 0)
  - the first slot after a break is the start code, the rest are data slots

Checks: three packets (start codes 0x00 and 0x17, 8 / 2 / 24 slots) decode
exactly; BREAK, MAB and stop-bit times are in spec; with a full FIFO slots are
back to back (44 us per slot); the line idles at mark; program mutants (short
break, short MAB, one stop bit, MSB first) are caught.

    python3 test/proto/test_dmx512.py

SPDX-License-Identifier: Apache-2.0
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))

from polyglot.asm import assemble  # noqa: E402
from polyglot.run import Bus, load  # noqa: E402
from polyglot.sim import Cluster  # noqa: E402

SRC_PATH = os.path.join(HERE, "..", "..", "programs", "dmx512_tx.pga")
PIN = 8 + 0            # uo0
US = 60                # cycles per microsecond
BIT = 4 * US           # 250 kbit/s
TOL = BIT * 2 // 100   # +-2 % of a bit


def run(src, packets, gap_after=(), idle=200 * US):
    """Feed the packets into the TX FIFO whenever it has room.  After the
    packets listed in gap_after, the host waits 300 us (line idles at mark).
    Returns the line level per cycle."""
    m = Cluster(aw=8, nc=1)
    bus = Bus(m)
    load(bus, assemble(src, "dmx512_tx"), 0, 0)
    bus.cyc(1, 0, 0xA0, 1 | 1 << 4 | 1 << 8)
    q = []
    for i, (sc, slots) in enumerate(packets):
        q.append(0x100 | sc)
        q += list(slots)
        if i in gap_after:
            q.append(None)               # host pause marker
    trace = []
    pause = 0
    while q or not m.cores[0].tx.empty or pause > 0:
        trace.append((m.pout >> PIN) & 1)
        if pause > 0:
            pause -= 1
            bus.cyc()
        elif q and q[0] is None:
            q.pop(0)
            pause = 300 * US
            bus.cyc()
        elif q and not m.cores[0].tx.full:
            bus.cyc(1, 0, 0x80 + 5, q.pop(0))
        else:
            bus.cyc()
    for _ in range(12 * BIT + idle):     # let the last slot finish, then idle
        trace.append((m.pout >> PIN) & 1)
        bus.cyc()
    return trace


def run_length(trace, i):
    v = trace[i]
    j = i
    while j < len(trace) and trace[j] == v:
        j += 1
    return j - i


def decode(trace):
    """DMX512 receiver.  Returns (packets, errors); packets are dicts with
    break, mab, slots, slot_starts."""
    packets, errors = [], []
    cur = None
    t = 1
    n = len(trace)
    while t < n:
        if not (trace[t] == 0 and trace[t - 1] == 1):
            t += 1
            continue
        low = run_length(trace, t)
        if low >= 88 * US:                                   # BREAK
            if t + low >= n:
                errors.append(f"line stuck low at {t}")
                break
            mab = run_length(trace, t + low)
            cur = {"break": low, "mab": mab, "slots": [], "starts": []}
            packets.append(cur)
            t += low + mab
            continue
        if low > 9 * BIT + TOL:
            errors.append(f"low for {low / US:.1f} us at {t}: neither a slot nor a BREAK")
        if cur is None:
            errors.append(f"slot at {t} before any BREAK")
            cur = {"break": 0, "mab": 0, "slots": [], "starts": []}
            packets.append(cur)
        end = t + 11 * BIT
        if end > n:
            errors.append(f"truncated slot at {t}")
            break
        if trace[t + BIT // 2]:
            errors.append(f"start bit not low at its centre ({t})")
        byte = sum(trace[t + (k + 1) * BIT + BIT // 2] << k for k in range(8))
        # all edges inside the slot must be on the bit grid
        for k in range(t + 1, end):
            if trace[k] != trace[k - 1]:
                off = (k - t) % BIT
                if min(off, BIT - off) > TOL:
                    errors.append(f"edge off the 4 us grid at {k} (slot {t})")
                    break
        # both stop bits high (edges within TOL of the frame end are tolerated)
        if not all(trace[t + 9 * BIT + TOL: end - TOL]):
            errors.append(f"stop bits not high for 2 bit times (slot at {t})")
        cur["slots"].append(byte)
        cur["starts"].append(t)
        t = t + 9 * BIT + BIT // 2      # resume the edge search mid stop bit 1
    return packets, errors


PACKETS = [
    (0x00, [0x00, 0xFF, 0x55, 0xAA, 0x01, 0x80, 0x7F, 0xFE]),
    (0x17, [0x48, 0x69]),                                # ASCII text packet
    (0x00, [(37 * i + 11) & 0xFF for i in range(24)]),
]


def evaluate(src, packets=PACKETS, gap_after=(0,)):
    """Returns a list of (name, ok, detail)."""
    res = []
    trace = run(src, packets, gap_after)
    got, errors = decode(trace)
    res.append(("receiver framing (no stray lows, slots on the 4 us grid, 2 stop bits)",
                not errors, "; ".join(errors[:3])))
    res.append(("packet count", len(got) == len(packets), f"{len(got)}"))
    for i, ((sc, slots), p) in enumerate(zip(packets, got)):
        want = [sc] + list(slots)
        res.append((f"packet {i}: start code {sc:#04x} + {len(slots)} slots", p["slots"] == want,
                    f"got {[hex(b) for b in p['slots'][:6]]}..." if p["slots"] != want else ""))
        res.append((f"packet {i}: BREAK >= 92 us", 92 * US <= p["break"] < 1000 * 1000 * US,
                    f"{p['break'] / US:.1f} us"))
        res.append((f"packet {i}: MAB >= 12 us", 12 * US <= p["mab"] < 1000 * 1000 * US,
                    f"{p['mab'] / US:.1f} us"))
        if i == len(packets) - 1:
            d = [b - a for a, b in zip(p["starts"], p["starts"][1:])]
            res.append((f"packet {i}: back-to-back slots 44 us apart (FIFO kept full)",
                        bool(d) and all(x == 11 * BIT for x in d), f"{sorted(set(d))} cycles"))
    res.append(("line idles at mark after the last packet", all(trace[-150 * US:]), ""))
    return res


MUTANTS = {
    "BREAK 32 us": [("    set x, 10       side 0", "    set x, 1        side 0")],
    "MAB 8 us": [("    nop             side 1 [31]  ; MAB", "    nop             side 1 [15]  ; MAB")],
    "one stop bit (8N1)": [("    pull            side 1 [3]", "    pull            side 1    "),
                           ("    out x, 8        side 1 [3]", "    out x, 8        side 1    ")],
    "MSB first": [(".shift  out right", ".shift  out left ")],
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

    short = PACKETS[:2]
    caught = 0
    for name, edits in MUTANTS.items():
        s = src
        for old, new in edits:
            assert s.count(old) == 1, f"mutant anchor not found: {name}"
            s = s.replace(old, new)
        if all(ok for _, ok, _ in evaluate(s, short, ())):
            print(f"  mutant survived: {name}")
        else:
            caught += 1
    check("program mutants caught", caught == len(MUTANTS), f"{caught}/{len(MUTANTS)}")

    print("dmx512_tx:", "all passed" if not fails else f"{fails} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
