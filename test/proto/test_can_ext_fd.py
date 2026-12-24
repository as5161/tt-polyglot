"""CAN 2.0B Extended (29-bit ID) & CAN FD (BRS 500k -> 2M) verification (Roadmap #7).

Tests:
  1. CAN 2.0B Extended (29-bit ID) data frame on programs/can_tx.pga with
     independent bit-destuffing & CRC-15 verification + ACK.
  2. CAN 2.0B Extended bitwise arbitration (two 29-bit IDs contending; lower ID
     wins, higher ID sets flag 3 and releases bus).
  3. CAN FD (ISO 11898-1:2015) 12-byte frame on programs/can_fd_tx.pga with
     500 kbit/s arbitration -> 2.000 Mbit/s BRS data phase + CRC-17 + ACK.
  4. 3 program mutants (wrong BRS timing, wrong clkdiv, missing ACK check).

    python3 test/proto/test_can_ext_fd.py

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

BUS_PIN = 7       # uio7
NOM_CYC = 120     # 24 ticks * clkdiv 5 = 120 cycles (500 kbit/s at 60 MHz)
FAST_CYC = 30     # 6 ticks * clkdiv 5  =  30 cycles (2.000 Mbit/s at 60 MHz)


def crc15_can(bits):
    crc = 0
    for b in bits:
        fb = ((crc >> 14) & 1) ^ b
        crc = ((crc << 1) & 0x7FFF) ^ (0x4599 if fb else 0)
    return crc


def crc17_canfd(bits):
    """CRC-17 of ISO 11898-1:2015: the register starts with its top bit set."""
    crc = 1 << 16
    for b in bits:
        fb = ((crc >> 16) & 1) ^ b
        crc = ((crc << 1) & 0x1FFFF) ^ (0x1685B if fb else 0)
    return crc


def pack_msb16(bits):
    pad = (-len(bits)) % 16
    b = list(bits) + [0] * pad
    return [sum(b[i + j] << (15 - j) for j in range(16)) for i in range(0, len(b), 16)]


def can_stuff(bits):
    out, last, run, count = [], None, 0, 0
    for b in bits:
        out.append(b)
        if b == last:
            run += 1
        else:
            last, run = b, 1
        if run == 5:
            out.append(1 - b)
            last, run = 1 - b, 1
            count += 1
    return out, count


def build_can20b_ext(ext_id, payload, rtr=0):
    """Build CAN 2.0B Extended (29-bit ID) bit list after SOF."""
    base_id = (ext_id >> 18) & 0x7FF
    sub_id = ext_id & 0x3FFFF
    bits = []
    for i in range(10, -1, -1):
        bits.append((base_id >> i) & 1)
    bits += [1, 1]  # SRR=1, IDE=1
    for i in range(17, -1, -1):
        bits.append((sub_id >> i) & 1)
    bits += [rtr & 1, 0, 0]  # RTR, r1, r0
    dlc = len(payload)
    for i in range(3, -1, -1):
        bits.append((dlc >> i) & 1)
    for byte in payload:
        for i in range(7, -1, -1):
            bits.append((byte >> i) & 1)
    return bits


def run_can20b_ext(prog, ext_id, payload):
    m = Cluster(aw=8, nc=1)
    bus = Bus(m)
    load(bus, prog, 0, 0)
    bus.pins = 1 << BUS_PIN
    bus.cyc(1, 0, 0xA0, 1 | (1 << 4) | (1 << 8))
    for _ in range(40):
        bus.cyc()

    body = build_can20b_ext(ext_id, payload)
    q = [len(body) - 1] + pack_msb16(body)
    expected_stuffed, _ = can_stuff([0] + body + [(crc15_can([0] + body) >> i) & 1 for i in range(14, -1, -1)])
    ack_bit_idx = len(expected_stuffed) + 1  # after CRC delimiter

    samples = []
    sof_cyc = None
    bus.cyc(1, 0, 0xA2, 0)
    for cyc in range((ack_bit_idx + 15) * NOM_CYC + 500):
        # Open-drain wired-AND: drive ACK dominant during ACK slot
        ext_pull = 1
        if sof_cyc is not None:
            bit_idx = (cyc - sof_cyc) // NOM_CYC
            if bit_idx == ack_bit_idx:
                ext_pull = 0
        tx_dom = ((m.poe >> BUS_PIN) & 1) and not ((m.pout >> BUS_PIN) & 1)
        bus_lvl = 0 if (tx_dom or ext_pull == 0) else 1
        bus.pins = bus_lvl << BUS_PIN

        if q and not m.cores[0].tx.full:
            bus.cyc(1, 0, 0x80 + 5, q.pop(0))
        else:
            bus.cyc()
        if sof_cyc is None and bus_lvl == 0:
            sof_cyc = cyc
        samples.append(bus_lvl)
        if (m.flags & 2) and not q and sof_cyc is not None and cyc > sof_cyc + (ack_bit_idx + 9) * NOM_CYC:
            break

    if sof_cyc is None:
        return False, "no SOF"
    got_bits = [samples[sof_cyc + k * NOM_CYC + NOM_CYC // 2] for k in range(len(expected_stuffed))]
    return (got_bits == expected_stuffed) and bool(m.flags & 2), f"{len(got_bits)} stuffed bits, flags=0x{m.flags:x}"


def run_can20b_arb(prog, id_win, id_lose):
    """Two cores contend with 29-bit extended IDs (same 11-bit base, differ in ext ID)."""
    m = Cluster(aw=8, nc=2)
    bus = Bus(m)
    load(bus, prog, 0, 0)
    load(bus, prog, 1, 0)
    bus.pins = 1 << BUS_PIN
    bus.cyc(1, 0, 0xA0, 0x03 | (0x03 << 4) | (0x03 << 8))
    for _ in range(40):
        bus.cyc()

    b0 = build_can20b_ext(id_win, b"\xDE\xAD")
    b1 = build_can20b_ext(id_lose, b"\xBE\xEF")
    q0 = [len(b0) - 1] + pack_msb16(b0)
    q1 = [len(b1) - 1] + pack_msb16(b1)
    bus.cyc(1, 0, 0xA2, 0)
    for _ in range(15000):
        dom = ((m.poe >> BUS_PIN) & 1) and not ((m.pout >> BUS_PIN) & 1)
        bus.pins = (0 if dom else 1) << BUS_PIN
        if q0 and not m.cores[0].tx.full:
            bus.cyc(1, 0, 0x80 + 5, q0.pop(0))
        elif q1 and not m.cores[1].tx.full:
            bus.cyc(1, 0, 0x80 + 8 + 5, q1.pop(0))
        else:
            bus.cyc()
        if (m.flags & 8) and (m.flags & 6):  # arb lost on one + done on other
            break
    return bool(m.flags & 8) and bool(m.flags & 6), f"flags=0x{m.flags:x}"


def build_canfd_frame(std_id, payload):
    """Bits of an ISO 11898-1:2015 CAN FD frame (DLC=9, BRS=1): the ones sent at
    the nominal rate, the ones sent at the data rate, and the CRC-17.

    ISO rules that the pre-ISO "Bosch" format does not have: the CRC register
    starts at 1 << 16, and the CRC field opens with the number of dynamic stuff
    bits (modulo 8, Gray coded, with even parity), which the CRC also covers.
    The dynamic stuff bits are covered, the fixed ones are not. A run of five
    that ends on the last data bit gets the fixed stuff bit only."""
    assert len(payload) == 12
    head = [0] + [(std_id >> i) & 1 for i in range(10, -1, -1)] + [0, 0, 1, 0, 1]  # SOF, ID, RRS, IDE, FDF=1, res, BRS=1
    data = [0, 1, 0, 0, 1]                                                         # ESI, DLC=9 (12 bytes)
    data += [(byte >> i) & 1 for byte in payload for i in range(7, -1, -1)]
    arb, n_arb = can_stuff(head)                 # BRS=1 and ESI=0 differ, so no run crosses the rate switch
    fast, n_data = can_stuff(data)
    if len(can_stuff(data[:-1])[0]) + 2 == len(fast):   # a stuff bit was added after the last data bit
        fast, n_data = fast[:-1], n_data - 1
    count = (n_arb + n_data) & 7
    gray = count ^ (count >> 1)
    sbc = [(gray >> 2) & 1, (gray >> 1) & 1, gray & 1, bin(gray).count("1") & 1]
    crc17 = crc17_canfd(arb + fast + sbc)
    field, prev = [], fast[-1]
    for idx, b in enumerate(sbc + [(crc17 >> i) & 1 for i in range(16, -1, -1)]):
        if idx % 4 == 0:                         # fixed stuff bit: the opposite of the bit before it
            field.append(1 - prev)
        field.append(b)
        prev = b
    return arb, fast + field, crc17


def run_canfd_tx(prog, std_id, payload):
    arb_bits, fast_bits, exp_crc17 = build_canfd_frame(std_id, payload)
    m = Cluster(aw=8, nc=1)
    bus = Bus(m)
    load(bus, prog, 0, 0)
    bus.pins = 1 << BUS_PIN
    bus.cyc(1, 0, 0xA0, 1 | (1 << 4) | (1 << 8))
    for _ in range(40):
        bus.cyc()

    q = [len(arb_bits) - 1, len(fast_bits) - 1] + pack_msb16(arb_bits + fast_bits)
    arb_end_off = len(arb_bits) * NOM_CYC
    fast_end_off = arb_end_off + len(fast_bits) * FAST_CYC
    ack_start_off = fast_end_off + NOM_CYC
    ack_end_off = ack_start_off + NOM_CYC

    samples = []
    sof_cyc = None
    bus.cyc(1, 0, 0xA2, 0)
    for cyc in range(ack_end_off + 12 * NOM_CYC + 500):
        ext_pull = 1
        if sof_cyc is not None:
            dt = cyc - sof_cyc
            if ack_start_off <= dt < ack_end_off:
                ext_pull = 0
        tx_dom = ((m.poe >> BUS_PIN) & 1) and not ((m.pout >> BUS_PIN) & 1)
        bus_lvl = 0 if (tx_dom or ext_pull == 0) else 1
        bus.pins = bus_lvl << BUS_PIN

        if q and not m.cores[0].tx.full:
            bus.cyc(1, 0, 0x80 + 5, q.pop(0))
        else:
            bus.cyc()
        if sof_cyc is None and bus_lvl == 0:
            sof_cyc = cyc
        samples.append(bus_lvl)
        if (m.flags & 2) and not q and sof_cyc is not None and cyc > sof_cyc + ack_end_off + 8 * NOM_CYC:
            break

    if sof_cyc is None:
        return False, "no SOF"
    got_arb = [samples[sof_cyc + k * NOM_CYC + NOM_CYC // 2] for k in range(len(arb_bits))]
    got_fast = [samples[sof_cyc + arb_end_off + k * FAST_CYC + FAST_CYC // 2] for k in range(len(fast_bits))]
    ok = (got_arb == arb_bits) and (got_fast == fast_bits) and bool(m.flags & 2)
    return ok, f"arb={len(got_arb)}b@500k + fast={len(got_fast)}b@2M, crc17=0x{exp_crc17:05x}"


def main():
    fails = 0

    def check(name, ok, detail=""):
        nonlocal fails
        print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))
        fails += 0 if ok else 1

    p_can = load_file(os.path.join(ROOT, "programs", "can_tx.pga"))
    fd_path = os.path.join(ROOT, "programs", "can_fd_tx.pga")
    fd_src = open(fd_path, encoding="utf-8").read()
    p_fd = load_file(fd_path)

    # 1. CAN 2.0B Extended 29-bit ID frame
    ok1, det1 = run_can20b_ext(p_can, 0x18DAF110, b"\x02\x01\x0C\x55\xAA\x12")
    check("CAN 2.0B Extended (29-bit ID 0x18DAF110, 6B payload + CRC-15 + ACK)", ok1, det1)

    # 2. CAN 2.0B Extended bitwise arbitration (same 11-bit base, differ in lower 18 bits)
    ok2, det2 = run_can20b_arb(p_can, 0x18DAF110, 0x18DAF111)
    check("CAN 2.0B Extended bitwise arbitration (0x18DAF110 beats 0x18DAF111)", ok2, det2)

    # 3. CAN FD dual-rate BRS (500 kbit/s -> 2.000 Mbit/s, 12B payload + CRC-17 + ACK)
    ok3, det3 = run_canfd_tx(p_fd, 0x123, b"POLYGLOT-FD!")
    check("CAN FD BRS (500 kbit/s -> 2.000 Mbit/s, 12B payload + CRC-17 + ACK)", ok3, det3)

    # 4. 3 program mutants on CAN FD
    mutants = [
        ("wrong BRS fast bit timing (7 ticks/bit)", fd_src.replace("out pins, 1     [4]", "out pins, 1     [5]")),
        ("wrong clkdiv (6 instead of 5)", fd_src.replace(".clkdiv 5", ".clkdiv 6")),
        ("missing ACK flag", fd_src.replace("flag set 1      [6]", "nop             [6]")),
    ]
    for mname, msrc in mutants:
        mp = assemble(msrc, "m_fd")
        mok, _ = run_canfd_tx(mp, 0x123, b"POLYGLOT-FD!")
        check(f"Mutant killed: {mname}", not mok)

    print("can_ext_fd:", "all passed" if not fails else f"{fails} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
