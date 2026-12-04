"""USB-PD 300 kbit/s BMC TX (programs/usb_pd_bmc_tx.pga) verification (Roadmap #9).

Independent USB-PD 3.0 BMC + 4B5B + CRC-32 decoder at 60 MHz (200 cycles/UI):
  1. Transmits a USB-PD GoodCRC control message (preamble + SOP + 4B5B(hdr+CRC32) + EOP).
  2. Transmits a USB-PD Source_Capabilities message (5V/3A Fixed Supply PDO).
  3. Verifies every BMC bit-boundary transition, mid-bit transition, 64-bit preamble,
     SOP K-codes, 4B5B decoding, EOP K-code, and CRC-32 match.
  4. Kills 4 program mutants (wrong clkdiv, NRZ instead of BMC, MSB-first, wrong timing).

    python3 test/proto/test_usb_pd_bmc.py

SPDX-License-Identifier: Apache-2.0
"""
import os
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..", "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))

from polyglot.asm import assemble, load_file  # noqa: E402
from polyglot.run import Bus, load  # noqa: E402
from polyglot.sim import Cluster  # noqa: E402

UO4 = 12
UI = 200  # 200 cycles at 60 MHz = 3.333 us = 300.000 kbit/s

ENC_4B5B = {
    0x0: 0b11110, 0x1: 0b01001, 0x2: 0b10100, 0x3: 0b10101,
    0x4: 0b01010, 0x5: 0b01011, 0x6: 0b01110, 0x7: 0b01111,
    0x8: 0b10010, 0x9: 0b10011, 0xA: 0b10110, 0xB: 0b10111,
    0xC: 0b11010, 0xD: 0b11011, 0xE: 0b11100, 0xF: 0b11101,
}
DEC_4B5B = {v: k for k, v in ENC_4B5B.items()}
K_SYNC1, K_SYNC2, K_EOP = 0b11000, 0b10001, 0b01101


def push_bits_lsb(bits, val, nbits):
    for i in range(nbits):
        bits.append((val >> i) & 1)


def build_usb_pd_packet(raw_bytes):
    """Build full USB-PD wire bitstream: 64b preamble + SOP + 4B5B(raw+CRC32) + EOP."""
    crc = zlib.crc32(raw_bytes) & 0xFFFFFFFF
    body = bytes(raw_bytes) + crc.to_bytes(4, "little")
    bits = [i & 1 for i in range(64)]  # 64-bit alternating 0,1,0,1... preamble
    for k in (K_SYNC1, K_SYNC1, K_SYNC1, K_SYNC2):
        push_bits_lsb(bits, k, 5)
    for b in body:
        push_bits_lsb(bits, ENC_4B5B[b & 0xF], 5)
        push_bits_lsb(bits, ENC_4B5B[(b >> 4) & 0xF], 5)
    push_bits_lsb(bits, K_EOP, 5)
    return bits


def decode_bmc(samples, n_bits):
    """Independent USB-PD BMC decoder from per-cycle CC samples."""
    i, n = 0, len(samples)
    while i < n and samples[i] == 0:
        i += 1
    if i >= n:
        return None, "no signal"

    bits = []
    prev_end = 0
    for k in range(n_bits):
        p0 = i + k * UI + UI // 4
        p1 = i + k * UI + (3 * UI) // 4
        if p1 >= n:
            return None, f"truncated at bit {k}"
        s0, s1 = samples[p0], samples[p1]
        if s0 == prev_end:
            return None, f"BMC boundary violation at bit {k}"
        bits.append(1 if s1 != s0 else 0)
        prev_end = s1

    # Verify 64-bit preamble
    if bits[:64] != [idx & 1 for idx in range(64)]:
        return None, "bad preamble"
    rem = bits[64:]
    if len(rem) < 25 or len(rem) % 5 != 0:
        return None, f"bad symbol length {len(rem)}"
    syms = [sum(rem[j + b] << b for b in range(5)) for j in range(0, len(rem), 5)]
    if tuple(syms[:4]) != (K_SYNC1, K_SYNC1, K_SYNC1, K_SYNC2):
        return None, f"bad SOP {syms[:4]}"
    if syms[-1] != K_EOP:
        return None, f"bad EOP {syms[-1]}"
    nibbles = []
    for s in syms[4:-1]:
        if s not in DEC_4B5B:
            return None, f"invalid 5B symbol {bin(s)}"
        nibbles.append(DEC_4B5B[s])
    if len(nibbles) % 2 != 0:
        return None, "odd nibble count"
    raw = bytes(nibbles[j] | (nibbles[j + 1] << 4) for j in range(0, len(nibbles), 2))
    payload, fcs = raw[:-4], int.from_bytes(raw[-4:], "little")
    if fcs != (zlib.crc32(payload) & 0xFFFFFFFF):
        return None, f"CRC-32 mismatch: 0x{fcs:08x}"
    return (payload, fcs), "ok"


def run_tx(prog, raw_bytes):
    bits = build_usb_pd_packet(raw_bytes)
    words = [len(bits) - 1]
    for i in range(0, len(bits), 16):
        chunk = bits[i:i + 16]
        w = sum(b << j for j, b in enumerate(chunk))
        words.append(w)

    m = Cluster(aw=8, nc=1)
    bus = Bus(m)
    load(bus, prog, 0, 0)
    bus.cyc(1, 0, 0xA0, 1 | (1 << 4) | (1 << 8))
    for _ in range(100):
        bus.cyc()

    q = list(words)
    samples = []
    bus.cyc(1, 0, 0xA2, 0)
    for _ in range(len(bits) * UI + 2000):
        if q and not m.cores[0].tx.full:
            bus.cyc(1, 0, 0x80 + 5, q.pop(0))
        else:
            bus.cyc()
        samples.append((m.pout >> UO4) & 1)
        if (m.flags & 2) and not q:
            break
    return decode_bmc(samples, len(bits)), bool(m.flags & 2)


def main():
    fails = 0

    def check(name, ok, detail=""):
        nonlocal fails
        print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))
        fails += 0 if ok else 1

    path = os.path.join(ROOT, "programs", "usb_pd_bmc_tx.pga")
    src = open(path, encoding="utf-8").read()
    prog = load_file(path)

    # 1. USB-PD GoodCRC (2-byte header: msg_type=1, rev=2.0, msg_id=3)
    goodcrc = bytes([0x41, 0x06])
    (dec1, msg1), done1 = run_tx(prog, goodcrc)
    ok1 = done1 and dec1 is not None and dec1[0] == goodcrc
    check("USB-PD 300 kbit/s BMC: GoodCRC message + 4B5B + CRC-32",
          ok1, f"fcs=0x{dec1[1]:08x}" if ok1 else msg1)

    # 2. USB-PD Source_Capabilities (2B header + 4B 5V/3A Fixed Supply PDO)
    src_cap = bytes([0xA1, 0x11]) + (0x0801912C).to_bytes(4, "little")
    (dec2, msg2), done2 = run_tx(prog, src_cap)
    ok2 = done2 and dec2 is not None and dec2[0] == src_cap
    check("USB-PD 300 kbit/s BMC: Source_Capabilities (5V/3A PDO) + CRC-32",
          ok2, f"fcs=0x{dec2[1]:08x}" if ok2 else msg2)

    # 3. 4 program mutants
    mutants = [
        ("wrong clkdiv (55 instead of 50)", src.replace(".clkdiv 50", ".clkdiv 55")),
        ("NRZ instead of BMC", src.replace(".linecode bmc", ".linecode nrz")),
        ("MSB-first instead of LSB-first", src.replace(".shift  out right", ".shift  out left")),
        ("wrong bit timing (5 ticks/bit)", src.replace("out pins, 1     [1]", "out pins, 1     [2]")),
    ]
    for mname, msrc in mutants:
        mp = assemble(msrc, "m_pd")
        (mdec, _), mdone = run_tx(mp, goodcrc)
        check(f"Mutant killed: {mname}", not (mdone and mdec is not None and mdec[0] == goodcrc))

    print("usb_pd_bmc:", "all passed" if not fails else f"{fails} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
