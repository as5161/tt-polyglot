"""MIL-STD-1553B Remote Terminal (programs/mil1553_rt.pga) verification (Roadmap #7).

Independent Bus Controller (BC) model at 60 MHz (1 Mbit/s Manchester II):
  1. BC transmits Command Words (1.5 us H / 1.5 us L sync + 16-bit CMD + odd parity)
     for RT address 5 (Receive & Transmit subaddresses) -> verifies RT RX decode & parity.
  2. Host queues Status Word response -> verifies RT TX 1.5 us H / 1.5 us L Status Sync,
     differential Manchester II waveform, 16-bit Status Word, and odd parity.
  3. 4 program mutants (wrong clkdiv, wrong Manchester polarity, short sync, LSB-first)
     must all be caught.

    python3 test/proto/test_mil1553.py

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

UI0 = 16
UO4, UO5 = 12, 13
HALF_BIT = 30   # 0.5 us at 60 MHz
SYNC_HALF = 90  # 1.5 us at 60 MHz


def odd_parity(word16):
    return 1 ^ (bin(word16 & 0xFFFF).count("1") & 1)


def encode_1553_cmd(word16):
    """Return list of (bus_p, cycles) for Command Sync + 16 bits + odd parity."""
    segs = [(1, SYNC_HALF), (0, SYNC_HALF)]
    par = odd_parity(word16)
    bits = [(word16 >> i) & 1 for i in range(15, -1, -1)] + [par]
    for b in bits:
        # Manchester II: 1 = H->L, 0 = L->H
        segs.append((1 if b else 0, HALF_BIT))
        segs.append((0 if b else 1, HALF_BIT))
    segs.append((0, HALF_BIT * 2))
    return segs


def decode_1553_tx(samples):
    """Independent MIL-STD-1553B decoder from per-cycle {Bus-, Bus+} samples."""
    i, n = 0, len(samples)
    while i < n and samples[i] == 0:
        i += 1
    if i >= n:
        return None, "no signal"
    # Check 1.5 us HIGH (1) followed by 1.5 us LOW (2)
    h_start = i
    while i < n and samples[i] == 1:
        i += 1
    h_len = i - h_start
    l_start = i
    while i < n and samples[i] == 2:
        i += 1
    l_len = i - l_start
    if abs(h_len - SYNC_HALF) > 16 or (abs(l_len - SYNC_HALF) > 16 and abs(l_len - (SYNC_HALF + HALF_BIT)) > 16):
        return None, f"bad sync ({h_len}, {l_len})"

    # Sample 17 bits (34 half-bits) starting at sync end
    t0 = h_start + SYNC_HALF * 2
    bits = []
    for k in range(17):
        p0 = t0 + (2 * k) * HALF_BIT + HALF_BIT // 2
        p1 = t0 + (2 * k + 1) * HALF_BIT + HALF_BIT // 2
        if p1 >= n:
            return None, "truncated"
        s0, s1 = samples[p0], samples[p1]
        if s0 == 1 and s1 == 2:
            bits.append(1)
        elif s0 == 2 and s1 == 1:
            bits.append(0)
        else:
            return None, f"manchester violation at bit {k}: ({s0},{s1})"

    word16 = 0
    for b in bits[:16]:
        word16 = (word16 << 1) | b
    par = bits[16]
    if par != odd_parity(word16):
        return None, f"parity error: word=0x{word16:04x} par={par}"
    return (word16, par), "ok"


def run_bc_transaction(prog, cmd_word, status_word):
    m = Cluster(aw=8, nc=1)
    bus = Bus(m)
    load(bus, prog, 0, 0)
    bus.pins = 0
    bus.cyc(1, 0, 0xA0, 1 | (1 << 4) | (1 << 8))
    for _ in range(60):
        bus.cyc()

    # 1. BC sends Command Word -> RT receives
    rx = []
    bus.cyc(1, 0, 0xA2, 0)
    for level, dur in encode_1553_cmd(cmd_word):
        bus.pins = (level << UI0)
        for _ in range(dur):
            if not m.cores[0].rx.empty:
                rx.append(bus.cyc(0, 1, 0x80 + 5) & 0xFFFF)
            else:
                bus.cyc()
    for _ in range(120):
        if not m.cores[0].rx.empty:
            rx.append(bus.cyc(0, 1, 0x80 + 5) & 0xFFFF)
        else:
            bus.cyc()
    rx_ok = (rx == [cmd_word, odd_parity(cmd_word)]) and bool(m.flags & 4)

    # 2. RT host queues Status Word -> RT transmits back to BC
    bus.cyc(1, 0, 0xA2, 0)
    bus.cyc(1, 0, 0x80 + 5, status_word)
    bus.cyc(1, 0, 0x80 + 5, odd_parity(status_word) << 15)
    samples = []
    for _ in range(1600):
        bus.cyc()
        bp = (m.pout >> UO4) & 1
        bm = (m.pout >> UO5) & 1
        samples.append(bp | (bm << 1))
        if m.flags & 2:
            break
    dec, msg = decode_1553_tx(samples)
    tx_ok = (dec == (status_word, odd_parity(status_word))) and bool(m.flags & 2)
    return rx_ok, tx_ok, rx, dec, msg


def main():
    fails = 0

    def check(name, ok, detail=""):
        nonlocal fails
        print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))
        fails += 0 if ok else 1

    path = os.path.join(ROOT, "programs", "mil1553_rt.pga")
    src = open(path, encoding="utf-8").read()
    prog = load_file(path)

    # RT=5, T/R=1 (TX), SA=2, WC=4 -> 0x2C44; Status RT=5 -> 0x2800
    cmd1, stat1 = 0x2C44, 0x2800
    rx_ok, tx_ok, rx, dec, msg = run_bc_transaction(prog, cmd1, stat1)
    check("BC -> RT Command Word RX (0x2C44 + odd parity)", rx_ok, f"rx={[hex(x) for x in rx]}")
    check("RT -> BC Status Word TX (0x2800 + odd parity)", tx_ok, f"dec={dec} ({msg})")

    # Second transaction with alternating bits: CMD=0xAAAA, Status=0x5555
    cmd2, stat2 = 0xAAAA, 0x5555
    rx_ok2, tx_ok2, rx2, dec2, msg2 = run_bc_transaction(prog, cmd2, stat2)
    check("BC <-> RT alternating-bit transaction (0xAAAA / 0x5555)",
          rx_ok2 and tx_ok2, f"rx={[hex(x) for x in rx2]} tx={dec2}")

    # 4 program mutants
    mutants = [
        ("wrong clkdiv (18 instead of 15)", src.replace(".clkdiv 15", ".clkdiv 18")),
        ("wrong Manchester polarity (IEEE instead of Thomas)", src.replace("thomas", "ieee")),
        ("short Status Sync (0.5 us instead of 1.5 us)", src.replace("set pins, 1     [5]", "set pins, 1     [1]")),
        ("LSB-first shift instead of MSB-first", src.replace(".shift  out left", ".shift  out right")),
    ]
    for mname, msrc in mutants:
        mp = assemble(msrc, "m_1553")
        r_ok, t_ok, _, _, _ = run_bc_transaction(mp, cmd1, stat1)
        check(f"Mutant killed: {mname}", not (r_ok and t_ok))

    print("mil1553:", "all passed" if not fails else f"{fails} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
