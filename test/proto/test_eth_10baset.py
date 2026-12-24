"""10BASE-T Ethernet (IEEE 802.3), 10 Mbit/s: programs/eth_10baset_tx.pga
against an independent Manchester decoder and zlib's CRC-32.

The host pushes a frame without preamble, padding or FCS; the wire must carry
7 x 0x55, 0xD5, the frame padded to 60 bytes and the right CRC-32, at exactly
6 clocks a bit.  Program mutants must all be caught.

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


def host_words(frame):
    """What the host pushes for a frame of 14 to 59 bytes: the chip adds the
    preamble, the zero padding to 60 bytes and the CRC-32."""
    f = bytes(frame)
    pad = f + b"\0" * (len(f) & 1)
    return [len(f) * 8 - 1, (60 - len(f)) * 8 - 1] + [pad[i] | pad[i + 1] << 8 for i in range(0, len(pad), 2)]


def run_tx(prog, frame_bytes):
    m = Cluster(aw=8, nc=1)
    bus = Bus(m)
    load(bus, prog, 0, 0)
    bus.cyc(1, 0, 0xA0, 1 | (1 << 4) | (1 << 8))
    for _ in range(10):
        bus.cyc()

    q = host_words(frame_bytes)
    samples = []
    bus.cyc(1, 0, 0xA2, 0)
    for _ in range(72 * 48 + 1500):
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

    # Ethernet II + IPv4 + ICMP echo request with 6 bytes of payload: 48 bytes,
    # padded to 60 on the chip
    eth_hdr = bytes.fromhex("ffffffffffff 02005e005301 0800")
    ip_hdr = bytes.fromhex("4500 0022 1234 0000 40 01 0000 c0a80102 c0a80101")
    icmp_echo = bytes.fromhex("0800 f7ff 0001 0001") + b"PG-10B"
    ping = eth_hdr + ip_hdr + icmp_echo
    for frame in (ping, ping[:47], eth_hdr, ping + b"\xff" * 11):
        (dec, msg), done = run_tx(prog, frame)
        ok = done and dec is not None and dec[0] == frame.ljust(60, b"\0")
        check(f"{len(frame)} bytes from the host: a legal 64-byte frame on the wire",
              ok, f"FCS 0x{dec[1]:08x}" if ok else msg)

    mutants = [
        ("wrong Manchester polarity (Thomas instead of IEEE 802.3)", "ieee", "thomas"),
        ("wrong CRC-32 polynomial", "0xEDB88320", "0xEDB88321"),
        ("CRC-32 starts at 0", "mov crc, !null", "mov crc, null"),
        ("wrong bit timing (7 ticks/bit)", "mov y, isr      [1]", "mov y, isr      [2]"),
        ("padding of ones", "mov osr, null ", "mov osr, !null "),
        ("no 1 1 at the end of the start delimiter", "set pins, 1     [2]         ; ... 1 1", "set pins, 1     [5]         ; ... 1 1"),
    ]
    for mname, a, c in mutants:
        assert a in src, a
        mp = assemble(src.replace(a, c), "m_eth")
        (mdec, _), mdone = run_tx(mp, ping)
        check(f"Mutant killed: {mname}", not (mdone and mdec is not None and mdec[0] == ping.ljust(60, b"\0")))

    print("eth_10baset:", "all passed" if not fails else f"{fails} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
