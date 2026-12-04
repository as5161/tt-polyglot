"""S/PDIF (IEC 60958) BMC audio TX (programs/spdif_tx.pga) verification (Roadmap #9).

Independent IEC 60958 B-preamble + BMC + even-parity decoder at 60 MHz (10 cycles/cell):
  1. Transmits a 24-bit PCM audio subframe (0xA55A3C) + V/U/C + even parity.
  2. Transmits a full-scale negative PCM subframe (0x800001) + channel status bit.
  3. Kills 4 program mutants (wrong clkdiv, NRZ instead of BMC, bad preamble, MSB-first).

    python3 test/proto/test_spdif.py

SPDX-License-Identifier: Apache-2.0
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..", "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))

from polyglot.asm import assemble, load_file  # noqa: E402
from polyglot.run import Bus, load  # noqa: E402
from polyglot.sim import Cluster  # noqa: E402

UO4 = 12
CELL = 10  # 10 cycles at 60 MHz = 2 ticks at .clkdiv 5
B_PREAMBLE = [1, 1, 1, 0, 1, 0, 0, 0]


def build_subframe_words(sample24, v=0, u=0, c=0):
    """Pack 28-bit payload (24-bit audio + V, U, C, P even parity) into 2x 16-bit words."""
    val27 = (sample24 & 0xFFFFFF) | ((v & 1) << 24) | ((u & 1) << 25) | ((c & 1) << 26)
    p = bin(val27).count("1") & 1  # even parity over bits 4..31
    val28 = val27 | (p << 27)
    return [val28 & 0xFFFF, (val28 >> 16) & 0xFFF], val28


def decode_spdif(samples):
    """Independent IEC 60958 B-preamble + 28-bit BMC + even-parity decoder."""
    i, n = 0, len(samples)
    while i < n and samples[i] == 0:
        i += 1
    if i >= n:
        return None, "no signal"

    # 1. Check 8-cell B-preamble
    pre = []
    for k in range(8):
        pos = i + k * CELL + CELL // 2
        if pos >= n:
            return None, "truncated preamble"
        pre.append(samples[pos])
    if pre != B_PREAMBLE:
        return None, f"bad B-preamble {pre}"

    # 2. Decode 28 BMC bits (56 cells)
    t0 = i + 8 * CELL
    prev_end = pre[-1]
    val28 = 0
    for b in range(28):
        p0 = t0 + (2 * b) * CELL + CELL // 2
        p1 = t0 + (2 * b + 1) * CELL + CELL // 2
        if p1 >= n:
            return None, f"truncated at bit {b}"
        s0, s1 = samples[p0], samples[p1]
        if s0 == prev_end:
            return None, f"BMC boundary violation at bit {b}"
        bit = 1 if s1 != s0 else 0
        val28 |= bit << b
        prev_end = s1

    if bin(val28).count("1") & 1:
        return None, f"even parity error on 0x{val28:07x}"
    sample24 = val28 & 0xFFFFFF
    flags = (val28 >> 24) & 0xF
    return (sample24, flags, val28), "ok"


def run_tx(prog, sample24, v=0, u=0, c=0):
    words, exp28 = build_subframe_words(sample24, v, u, c)
    m = Cluster(aw=8, nc=1)
    bus = Bus(m)
    load(bus, prog, 0, 0)
    bus.cyc(1, 0, 0xA0, 1 | (1 << 4) | (1 << 8))
    for _ in range(30):
        bus.cyc()

    q = list(words)
    samples = []
    bus.cyc(1, 0, 0xA2, 0)
    for _ in range(1000):
        if q and not m.cores[0].tx.full:
            bus.cyc(1, 0, 0x80 + 5, q.pop(0))
        else:
            bus.cyc()
        samples.append((m.pout >> UO4) & 1)
        if (m.flags & 2) and not q:
            break
    return decode_spdif(samples), exp28, bool(m.flags & 2)


def main():
    fails = 0

    def check(name, ok, detail=""):
        nonlocal fails
        print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))
        fails += 0 if ok else 1

    path = os.path.join(ROOT, "programs", "spdif_tx.pga")
    src = open(path, encoding="utf-8").read()
    prog = load_file(path)

    (dec1, msg1), exp1, done1 = run_tx(prog, 0xA55A3C, v=0, u=0, c=1)
    ok1 = done1 and dec1 is not None and dec1[2] == exp1
    check("S/PDIF 3.000 Mbit/s BMC: 24-bit PCM (0xA55A3C) + B-preamble + even parity",
          ok1, f"sample=0x{dec1[0]:06x}" if ok1 else msg1)

    (dec2, msg2), exp2, done2 = run_tx(prog, 0x800001, v=1, u=0, c=0)
    ok2 = done2 and dec2 is not None and dec2[2] == exp2
    check("S/PDIF 3.000 Mbit/s BMC: 24-bit PCM (0x800001) + validity flag",
          ok2, f"sample=0x{dec2[0]:06x}" if ok2 else msg2)

    mutants = [
        ("wrong clkdiv (7 instead of 5)", src.replace(".clkdiv 5", ".clkdiv 7")),
        ("NRZ instead of BMC", src.replace(".linecode bmc", ".linecode nrz")),
        ("bad B-preamble timing", src.replace("set pins, 1     [5]", "set pins, 1     [3]")),
        ("MSB-first instead of LSB-first", src.replace(".shift  out right", ".shift  out left")),
    ]
    for mname, msrc in mutants:
        mp = assemble(msrc, "m_spdif")
        (mdec, _), mexp, mdone = run_tx(mp, 0xA55A3C, v=0, u=0, c=1)
        check(f"Mutant killed: {mname}", not (mdone and mdec is not None and mdec[2] == mexp))

    print("spdif:", "all passed" if not fails else f"{fails} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
