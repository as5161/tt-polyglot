"""10BASE-T Ethernet (IEEE 802.3) 10 Mbit/s TX + hardware CRC-32 verification (Roadmap #8).

Independent IEEE 802.3 Manchester decoder & zlib.crc32 FCS checker at 60 MHz:
  1. Transmits a complete 60-byte Ethernet II + IPv4 + ICMP Echo Request (ping)
     frame (64 bytes on wire with 4-byte hardware CRC-32 FCS).
  2. Verifies exact 6-cycle/bit (10.000 Mbit/s) differential IEEE 802.3 Manchester
     encoding, 7-byte 0x55 preamble + 0xD5 SFD, byte-exact frame payload, and
     hardware-computed CRC-32 matching Python's zlib.crc32.
  3. Kills 4 program mutants (wrong Manchester polarity, wrong CRC poly, missing
     CRC init, wrong bit timing).

    python3 test/proto/test_eth_10baset.py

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

UO4, UO5 = 12, 13
HALF = 3  # 3 cycles/half-bit at 60 MHz -> 10.000 Mbit/s


def decode_10baset(samples):
    """Independent IEEE 802.3 Manchester decoder from {TD-, TD+} samples."""
    i, n = 0, len(samples)
    while i < n and samples[i] == 0:
        i += 1
    if i >= n:
        return None, "no signal"

    bits = []
    pos = i
    while pos + 2 * HALF <= n:
        s0 = samples[pos + HALF // 2]
        s1 = samples[pos + HALF + HALF // 2]
        if s0 == 1 and s1 == 2:
            bits.append(0)  # IEEE 802.3: 0 = H->L
        elif s0 == 2 and s1 == 1:
            bits.append(1)  # IEEE 802.3: 1 = L->H
        else:
            break  # TP_IDL or idle
        pos += 2 * HALF

    if len(bits) < 64 or len(bits) % 8 != 0:
        return None, f"bad bit count {len(bits)}"
    raw = bytes(sum(bits[k + j] << j for j in range(8)) for k in range(0, len(bits), 8))
    if raw[:8] != b"\x55" * 7 + b"\xd5":
        return None, f"bad preamble/SFD {raw[:8].hex()}"
    frame_and_fcs = raw[8:]
    if len(frame_and_fcs) < 8:
        return None, "frame too short"
    body, fcs_bytes = frame_and_fcs[:-4], frame_and_fcs[-4:]
    got_fcs = int.from_bytes(fcs_bytes, "little")
    exp_fcs = zlib.crc32(body) & 0xFFFFFFFF
    if got_fcs != exp_fcs:
        return None, f"CRC-32 mismatch: got 0x{got_fcs:08x} != exp 0x{exp_fcs:08x}"
    return (body, got_fcs), "ok"


def run_tx(prog, frame_bytes):
    m = Cluster(aw=8, nc=1)
    bus = Bus(m)
    load(bus, prog, 0, 0)
    bus.cyc(1, 0, 0xA0, 1 | (1 << 4) | (1 << 8))
    for _ in range(10):
        bus.cyc()

    wire_bytes = bytes([0x55] * 7 + [0xD5]) + bytes(frame_bytes)
    if len(wire_bytes) & 1:
        wire_bytes += b"\x00"
    q = [len(frame_bytes) * 8 - 1] + [wire_bytes[i] | (wire_bytes[i + 1] << 8) for i in range(0, len(wire_bytes), 2)]
    samples = []
    bus.cyc(1, 0, 0xA2, 0)
    for _ in range(len(q) * 120 + 200):
        if q and not m.cores[0].tx.full:
            bus.cyc(1, 0, 0x80 + 5, q.pop(0))
        else:
            bus.cyc()
        tdp = (m.pout >> UO4) & 1
        tdm = (m.pout >> UO5) & 1
        samples.append(tdp | (tdm << 1))
        if (m.flags & 2) and not q:
            break
    return decode_10baset(samples), bool(m.flags & 2)


def main():
    fails = 0

    def check(name, ok, detail=""):
        nonlocal fails
        print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))
        fails += 0 if ok else 1

    path = os.path.join(ROOT, "programs", "eth_10baset_tx.pga")
    src = open(path, encoding="utf-8").read()
    prog = load_file(path)

    # 60-byte Ethernet II + IPv4 + ICMP Echo Request (ping) frame
    eth_hdr = bytes.fromhex("ffffffffffff 02005e005301 0800")
    ip_hdr = bytes.fromhex("4500 002e 1234 0000 40 01 0000 c0a80102 c0a80101")
    icmp_echo = bytes.fromhex("0800 f7ff 0001 0001") + b"POLYGLOT-10BASET-PING!"
    ping_frame = (eth_hdr + ip_hdr + icmp_echo).ljust(60, b"\x00")

    (dec, msg), done = run_tx(prog, ping_frame)
    ok = done and dec is not None and dec[0] == ping_frame
    check("10BASE-T 10 Mbit/s ICMP ping frame + hardware CRC-32 FCS",
          ok, f"{len(ping_frame)+4}B on wire, fcs=0x{dec[1]:08x}" if ok else msg)

    # 4 program mutants
    mutants = [
        ("wrong Manchester polarity (Thomas instead of IEEE 802.3)", src.replace("ieee", "thomas")),
        ("wrong CRC-32 polynomial", src.replace("0xEDB88320", "0xEDB88321")),
        ("missing CRC-32 init (!null)", src.replace("mov crc, !null", "nop")),
        ("wrong bit timing (7 ticks/bit)", src.replace("out pins, 1     [2]", "out pins, 1     [3]", 1)),
    ]
    for mname, msrc in mutants:
        mp = assemble(msrc, "m_eth")
        (mdec, _), mdone = run_tx(mp, ping_frame)
        check(f"Mutant killed: {mname}", not (mdone and mdec is not None and mdec[0] == ping_frame))

    print("eth_10baset:", "all passed" if not fails else f"{fails} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
