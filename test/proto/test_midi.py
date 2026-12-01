"""MIDI IN receiver (programs/midi_rx.pga) against a MIDI sender model.

Runs the cycle-accurate Polyglot model (tools/polyglot/sim.py) at 60 MHz.
The sender and the host-side parser are written from the MIDI 1.0
specification, not from the ISA:

  - serial: 31.25 kbaud +-1 %, 1 start bit (low), 8 data bits LSB first,
    1 stop bit (high); the opto-isolator output idles high
  - running status: a data byte (0x00..0x7F) without a status byte reuses
    the last channel-voice status
  - real-time bytes (0xF8..0xFF) may appear anywhere, even between the data
    bytes of a message, and do not cancel running status

Checks: a stream with running status for Note On, Control Change and Program
Change, a clock byte inside a message, pitch bend and active sensing is
received byte-exact in the RX FIFO and parses to the right messages, with
the sender at nominal, +1 % and -1 % baud, bytes back to back or with idle
gaps; a byte with a low stop bit sets the framing-error flag (1) and the
receiver resynchronises; program mutants (wrong baud, sampling at the bit
edge, no stop-bit check, MSB first) are caught.

    python3 test/proto/test_midi.py

SPDX-License-Identifier: Apache-2.0
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))

from polyglot.asm import assemble  # noqa: E402
from polyglot.run import Bus, load  # noqa: E402
from polyglot.sim import Cluster  # noqa: E402

SRC_PATH = os.path.join(HERE, "..", "..", "programs", "midi_rx.pga")
PIN = 16 + 1           # ui1
BIT = 60_000_000 / 31250   # 1920 cycles nominal

# (bytes, idle bit times after the group)
STREAM = [
    ([0x90, 0x3C, 0x64], 0),          # Note On ch 1, C4, velocity 100
    ([0x40, 0x64], 3),                # running status: Note On E4
    ([0x43, 0xF8, 0x64], 0),          # running status, timing clock inside it
    ([0x3C, 0x00], 1),                # running status, velocity 0 (= note off)
    ([0xB0, 0x07, 0x7F, 0x0A, 0x40], 0),   # CC volume, running status CC pan
    ([0xC5, 0x10, 0x11], 7),          # Program Change ch 6, running status
    ([0xE0, 0x00, 0x40, 0xFE], 0),    # pitch bend centre, active sensing
]
MESSAGES = [(0x90, 0x3C, 0x64), (0x90, 0x40, 0x64), (0xF8,), (0x90, 0x43, 0x64),
            (0x90, 0x3C, 0x00), (0xB0, 0x07, 0x7F), (0xB0, 0x0A, 0x40), (0xC5, 0x10),
            (0xC5, 0x11), (0xE0, 0x00, 0x40), (0xFE,)]


def waveform(groups, bit, lead=10):
    """[(start_cycle, end_cycle, level)] segments of the sender's line.
    groups: [(bytes, idle_bits, stop_level)]."""
    seg, t = [], lead * bit
    for byts, idle, stop in groups:
        for b in byts:
            bits = [0] + [(b >> k) & 1 for k in range(8)] + [stop]
            for v in bits:
                seg.append((round(t), round(t + bit), v))
                t += bit
        t += idle * bit
    return seg, round(t + 2 * bit)


def run(src, groups, skew=0.0):
    """Returns (rx bytes, flags)."""
    m = Cluster(aw=8, nc=1)
    bus = Bus(m)
    load(bus, assemble(src, "midi_rx"), 0, 0)
    bus.pins = 1 << PIN
    bus.cyc(1, 0, 0xA0, 1 | 1 << 4 | 1 << 8)
    seg, end = waveform(groups, BIT * (1 + skew))
    rx = []
    si = 0
    core = m.cores[0]
    for t in range(end):
        while si < len(seg) and t >= seg[si][1]:
            si += 1
        lvl = seg[si][2] if si < len(seg) and t >= seg[si][0] else 1
        bus.pins = lvl << PIN
        if not core.rx.empty:
            rx.append(bus.cyc(0, 1, 0x80 + 5) & 0xFF)
        else:
            m.cycle(0, 0, 0, 0, bus.pins)
    for _ in range(4):
        if not core.rx.empty:
            rx.append(bus.cyc(0, 1, 0x80 + 5) & 0xFF)
    flags = m.read(0xA2, bus.pins)
    return rx, flags


def parse(byts):
    """MIDI 1.0 byte-stream parser with running status."""
    n_data = {0x80: 2, 0x90: 2, 0xA0: 2, 0xB0: 2, 0xC0: 1, 0xD0: 1, 0xE0: 2}
    out, status, data = [], None, []
    for b in byts:
        if b >= 0xF8:                       # real-time: anywhere, keeps state
            out.append((b,))
        elif b >= 0x80:
            status, data = (b if b < 0xF0 else None), []
        elif status is not None:
            data.append(b)
            if len(data) == n_data[status & 0xF0]:
                out.append((status,) + tuple(data))
                data = []
    return out


def evaluate(src, skews=(0.0, 0.01, -0.01)):
    res = []
    want = [b for g, _ in STREAM for b in g]
    for sk in skews:
        groups = [(g, idle, 1) for g, idle in STREAM]
        rx, flags = run(src, groups, sk)
        lab = f"sender {sk * 100:+.0f} % ({31250 * (1 + sk):.0f} baud)"
        res.append((f"{lab}: RX FIFO holds the {len(want)} bytes in order", rx == want,
                    "" if rx == want else f"got {[hex(b) for b in rx]}"))
        msgs = parse(rx)
        res.append((f"{lab}: running status / real-time parse", msgs == MESSAGES,
                    "" if msgs == MESSAGES else f"{msgs}"))
        res.append((f"{lab}: no framing error flagged", not flags & 2, f"flags={flags:#04x}"))
    # framing error: a byte whose stop bit is low, then valid bytes again
    rx, flags = run(src, [([0x90], 0, 1), ([0x3C], 0, 0), ([], 2, 1), ([0x90, 0x3E, 0x50], 0, 1)])
    res.append(("low stop bit sets flag 1", bool(flags & 2), f"flags={flags:#04x}"))
    res.append(("receiver resynchronises after the framing error", rx[-3:] == [0x90, 0x3E, 0x50],
                f"got {[hex(b) for b in rx]}"))
    return res


MUTANTS = {
    "28.4 kbaud (.clkdiv 264)": [("\n.clkdiv 240\n", "\n.clkdiv 264\n")],
    "samples at the bit edge": [("    set x, 7        [10]", "    set x, 7        [6] ")],
    "no stop-bit check": [("    jmp !pin bad", "    nop         ")],
    "MSB first": [(".shift   in right", ".shift   in left ")],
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

    caught = 0
    for name, edits in MUTANTS.items():
        s = src
        for old, new in edits:
            assert s.count(old) == 1, f"mutant anchor not found: {name}"
            s = s.replace(old, new)
        if all(ok for _, ok, _ in evaluate(s)):
            print(f"  mutant survived: {name}")
        else:
            caught += 1
    check("program mutants caught", caught == len(MUTANTS), f"{caught}/{len(MUTANTS)}")

    print("midi_rx:", "all passed" if not fails else f"{fails} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
