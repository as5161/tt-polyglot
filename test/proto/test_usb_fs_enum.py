"""USB 1.1 Full-Speed (12 Mbit/s) enumeration & loopback verification.

Tests programs/usb_fs_tx.pga and programs/usb_fs_rx.pga at 60 MHz (5 ticks/bit):
  1. On-chip loopback (Core 0 TX -> Core 1 RX) with heavy bit-stuffing & CRC-16.
  2. Full USB 1.1 Full-Speed control-transfer enumeration driven by an
     independent Python USB 1.1 host stack:
       - GET_DESCRIPTOR (Device, 18 bytes) at addr 0
       - SET_ADDRESS (addr = 5) at addr 0
       - GET_DESCRIPTOR (Configuration, 18 bytes) at addr 5
       - SET_CONFIGURATION (cfg = 1) at addr 5
  3. 4 program mutants (timing, stuffing, NRZI mode, EOP SE0) must fail.

    python3 test/proto/test_usb_fs_enum.py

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

B = 5           # 5 cycles/bit at 60 MHz = 12.0 Mbit/s (USB 1.1 Full-Speed)
HOST = 100      # the host delivers a word every so many clocks: slower than the wire (80)
UI0, UI1 = 16, 17   # RX D+, D-
UO4, UO5 = 12, 13   # TX D+, D-
J_FS, K_FS, SE0 = 1, 2, 0  # Full-Speed: J=(D+=1,D-=0), K=(D+=0,D-=1)

PID_OUT, PID_IN, PID_SETUP = 0xE1, 0x69, 0x2D
PID_DATA0, PID_DATA1, PID_ACK = 0xC3, 0x4B, 0xD2

DEVICE_DESC = bytes([
    18, 0x01, 0x10, 0x01, 0x00, 0x00, 0x00, 8,
    0x09, 0x12, 0x01, 0x00, 0x00, 0x03, 0x00, 0x00, 0x00, 0x01,
])
CONFIG_DESC = bytes([
    9, 0x02, 18, 0x00, 1, 1, 0, 0x80, 50,
    9, 0x04, 0, 0, 0, 0xFF, 0x00, 0x00, 0,
])


def crc5_usb(val11):
    crc = 0x1F
    for i in range(11):
        b = (val11 >> i) & 1
        fb = (crc & 1) ^ b
        crc >>= 1
        if fb:
            crc ^= 0x14
    return (~crc) & 0x1F


def crc16_usb(data):
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if (crc & 1) else (crc >> 1)
    return (~crc) & 0xFFFF


def make_token(pid, addr, ep=0):
    val11 = (addr & 0x7F) | ((ep & 0x0F) << 7)
    w16 = val11 | (crc5_usb(val11) << 11)
    return [pid, w16 & 0xFF, (w16 >> 8) & 0xFF]


def make_data(pid, payload):
    crc = crc16_usb(payload)
    return [pid] + list(payload) + [crc & 0xFF, (crc >> 8) & 0xFF]


def encode_fs(pkt_bytes):
    """Independent USB 1.1 FS NRZI + 6-bit stuff encoder -> list of (J/K/SE0)."""
    state, ones, syms = J_FS, 0, []
    for b in [0x80] + list(pkt_bytes):
        for i in range(8):
            bit = (b >> i) & 1
            if bit == 0:
                state = K_FS if state == J_FS else J_FS
                ones = 0
                syms.append(state)
            else:
                syms.append(state)
                ones += 1
                if ones == 6:
                    state = K_FS if state == J_FS else J_FS
                    ones = 0
                    syms.append(state)
    syms += [SE0, SE0, J_FS, J_FS]
    return syms


def decode_fs(samples):
    """Independent USB 1.1 FS decoder from per-cycle {D-, D+} samples."""
    i, n = 0, len(samples)
    while i < n and samples[i] != K_FS:
        i += 1
    if i >= n:
        return None, False
    # sample center of each 5-cycle bit
    syms = []
    pos = i + B // 2
    while pos < n:
        s = samples[pos]
        syms.append(s)
        if len(syms) >= 2 and syms[-1] == SE0 and syms[-2] == SE0:
            break
        pos += B
    eop_ok = len(syms) >= 2 and syms[-1] == SE0 and syms[-2] == SE0
    data_syms = syms[:-2] if eop_ok else syms
    prev, ones, bits = J_FS, 0, []
    for s in data_syms:
        if s not in (J_FS, K_FS):
            return None, False
        if ones == 6:
            if s == prev:
                return None, False  # stuff error
            prev, ones = s, 0
            continue
        if s == prev:
            bits.append(1)
            ones += 1
        else:
            bits.append(0)
            ones = 0
            prev = s
    if len(bits) < 8 or len(bits) % 8 != 0:
        return None, eop_ok
    out = [sum(bits[k + j] << j for j in range(8)) for k in range(0, len(bits), 8)]
    if out[0] != 0x80:
        return None, eop_ok
    return out[1:], eop_ok


def stuffed_end(pkt):
    """1 if six ones end the packet: the stuffed zero then comes before the EOP."""
    ones = 0
    for b in [0x80] + list(pkt):
        for i in range(8):
            ones = 0 if ones == 6 or not (b >> i) & 1 else ones + 1
            ones = 1 if ones == 0 and (b >> i) & 1 else ones
    return int(ones == 6)


def host_words(pkt):
    """What the host pushes for a packet (PID to CRC): header, then SYNC and
    the packet, two bytes a word."""
    raw = [0x80] + list(pkt)
    odd = len(raw) & 1
    if odd:
        raw = [0] + raw
    w = [raw[i] | raw[i + 1] << 8 for i in range(0, len(raw), 2)]
    return [min(len(w), 7) - 1 | odd << 3 | stuffed_end(pkt) << 4] + w


def unpack(words, n=None):
    """Bytes from the receiver's 16-bit words; an odd last byte comes as 0x00BB."""
    b = [x for w in words for x in (w & 0xFF, w >> 8)]
    return b[:-1] if (n is not None and n & 1) else b


def run_loopback(p_tx, p_rx, pkt_list):
    m = Cluster(aw=8)
    bus = Bus(m)
    load(bus, p_tx, 0, 0)
    load(bus, p_rx, 1, 0)
    bus.pins = J_FS << UI0
    bus.cyc(1, 0, 0xA0, 0x03 | (0x03 << 4) | (0x03 << 8))

    def wire():
        dp, dm = (m.pout >> UO4) & 1, (m.pout >> UO5) & 1
        bus.pins = (m.pout & 0x7F00) | (dp << UI0) | (dm << UI1)

    for _ in range(15):
        wire()
        bus.cyc()

    res = []
    for pkt in pkt_list:
        q = host_words(pkt)
        rx = []
        bus.cyc(1, 0, 0xA2, 0)
        for t in range((len(pkt) + 1) * 10 * B + 32 * B + HOST * len(q)):
            wire()
            if q and t % HOST == 0 and not m.cores[0].tx.full:
                bus.cyc(1, 0, 0x80 + 5, q.pop(0))
            elif not m.cores[1].rx.empty:
                rx.append(bus.cyc(0, 1, 0x80 + 8 + 5) & 0xFFFF)
            else:
                bus.cyc()
        fl = bus.cyc(0, 1, 0xA2) & 0xFF
        res.append((unpack(rx, len(pkt)), bool(fl & 2), bool(fl & 4)))
    return res


class UsbFsHarness:
    """Drives Core 0 (TX) and Core 1 (RX) from an independent USB 1.1 host."""

    def __init__(self, p_tx, p_rx):
        self.m = Cluster(aw=8)
        self.bus = Bus(self.m)
        load(self.bus, p_tx, 0, 0)
        load(self.bus, p_rx, 1, 0)
        self.bus.pins = J_FS << UI0
        self.bus.cyc(1, 0, 0xA0, 0x03 | (0x03 << 4) | (0x03 << 8))
        for _ in range(15):
            self.bus.cyc()

    def host_send(self, pkt_bytes):
        rx = []
        self.bus.cyc(1, 0, 0xA2, 0)
        for sym in encode_fs(pkt_bytes):
            self.bus.pins = sym << UI0
            for _ in range(B):
                if not self.m.cores[1].rx.empty:
                    rx.append(self.bus.cyc(0, 1, 0x80 + 8 + 5) & 0xFFFF)
                else:
                    self.bus.cyc()
        self.bus.pins = J_FS << UI0
        for _ in range(B * 5):
            if not self.m.cores[1].rx.empty:
                rx.append(self.bus.cyc(0, 1, 0x80 + 8 + 5) & 0xFFFF)
            else:
                self.bus.cyc()
        fl = self.bus.cyc(0, 1, 0xA2) & 0xFF
        return unpack(rx, len(pkt_bytes)), bool(fl & 4)

    def dev_send(self, pkt_bytes):
        q = host_words(pkt_bytes)
        samples = []
        self.bus.cyc(1, 0, 0xA2, 0)
        for t in range((len(pkt_bytes) + 1) * 10 * B + 32 * B + HOST * len(q)):
            if q and t % HOST == 0 and not self.m.cores[0].tx.full:
                self.bus.cyc(1, 0, 0x80 + 5, q.pop(0))
            else:
                self.bus.cyc()
            dp, dm = (self.m.pout >> UO4) & 1, (self.m.pout >> UO5) & 1
            samples.append(dp | (dm << 1))
            if (self.m.flags & 2) and not q:
                break
        return decode_fs(samples)


def run_enumeration(p_tx, p_rx):
    """Full USB 1.1 FS enumeration: GET_DESC(Dev), SET_ADDR(5), GET_DESC(Cfg), SET_CFG(1)."""
    h = UsbFsHarness(p_tx, p_rx)
    dev_addr = 0
    dev_cfg = 0
    in_queue = []
    pending_addr = None

    def dev_handle_setup(setup):
        nonlocal pending_addr, dev_cfg, in_queue
        bmReq, bReq, wVal, _wIdx, wLen = (
            setup[0], setup[1], setup[2] | (setup[3] << 8),
            setup[4] | (setup[5] << 8), setup[6] | (setup[7] << 8),
        )
        in_queue = []
        if bmReq == 0x80 and bReq == 0x06:  # GET_DESCRIPTOR
            desc = DEVICE_DESC if (wVal >> 8) == 1 else CONFIG_DESC
            data = desc[:wLen]
            pid = PID_DATA1
            for off in range(0, len(data), 8):
                in_queue.append((pid, data[off:off + 8]))
                pid = PID_DATA0 if pid == PID_DATA1 else PID_DATA1
        elif bmReq == 0x00 and bReq == 0x05:  # SET_ADDRESS
            pending_addr = wVal & 0x7F
            in_queue.append((PID_DATA1, b""))
        elif bmReq == 0x00 and bReq == 0x09:  # SET_CONFIGURATION
            dev_cfg = wVal & 0xFF
            in_queue.append((PID_DATA1, b""))

    def control_transfer(addr, setup_bytes, expect_in=0):
        nonlocal dev_addr, pending_addr
        # 1. SETUP stage
        tok_rx, eop = h.host_send(make_token(PID_SETUP, addr, 0))
        if not eop or tok_rx != make_token(PID_SETUP, addr, 0):
            return False, b""
        dat_rx, eop = h.host_send(make_data(PID_DATA0, setup_bytes))
        if not eop or dat_rx[0] != PID_DATA0:
            return False, b""
        payload = bytes(dat_rx[1:-2])
        got_crc = dat_rx[-2] | (dat_rx[-1] << 8)
        if got_crc != crc16_usb(payload):
            return False, b""
        dev_handle_setup(payload)
        ack, eop = h.dev_send([PID_ACK])
        if not eop or ack != [PID_ACK]:
            return False, b""

        # 2. DATA stage (if IN)
        collected = bytearray()
        if expect_in > 0:
            while in_queue:
                tok_rx, eop = h.host_send(make_token(PID_IN, addr, 0))
                if not eop or tok_rx[0] != PID_IN:
                    return False, b""
                pid, chunk = in_queue.pop(0)
                pkt, eop = h.dev_send(make_data(pid, chunk))
                if not eop or pkt is None or pkt[0] != pid:
                    return False, b""
                body = bytes(pkt[1:-2])
                if (pkt[-2] | (pkt[-1] << 8)) != crc16_usb(body):
                    return False, b""
                collected.extend(body)
                ack_rx, eop = h.host_send([PID_ACK])
                if not eop or ack_rx != [PID_ACK]:
                    return False, b""
            # 3. STATUS stage (OUT ZLP)
            tok_rx, eop = h.host_send(make_token(PID_OUT, addr, 0))
            dat_rx, eop2 = h.host_send(make_data(PID_DATA1, b""))
            ack, eop3 = h.dev_send([PID_ACK])
            if not (eop and eop2 and eop3 and ack == [PID_ACK]):
                return False, b""
            return True, bytes(collected)

        # 3. STATUS stage (IN ZLP for no-data control write)
        tok_rx, eop = h.host_send(make_token(PID_IN, addr, 0))
        pid, chunk = in_queue.pop(0)
        pkt, eop2 = h.dev_send(make_data(pid, chunk))
        ack_rx, eop3 = h.host_send([PID_ACK])
        if not (eop and eop2 and eop3 and pkt == make_data(PID_DATA1, b"") and ack_rx == [PID_ACK]):
            return False, b""
        if pending_addr is not None:
            dev_addr, pending_addr = pending_addr, None
        return True, b""

    ok1, ddesc = control_transfer(0, bytes([0x80, 0x06, 0x00, 0x01, 0x00, 0x00, 18, 0]), expect_in=18)
    ok2, _ = control_transfer(0, bytes([0x00, 0x05, 5, 0, 0, 0, 0, 0]), expect_in=0)
    ok3, cdesc = control_transfer(5, bytes([0x80, 0x06, 0x00, 0x02, 0x00, 0x00, 18, 0]), expect_in=18)
    ok4, _ = control_transfer(5, bytes([0x00, 0x09, 1, 0, 0, 0, 0, 0]), expect_in=0)
    return (ok1 and ddesc == DEVICE_DESC and ok2 and dev_addr == 5 and
            ok3 and cdesc == CONFIG_DESC and ok4 and dev_cfg == 1)


def main():
    fails = 0

    def check(name, ok, detail=""):
        nonlocal fails
        print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))
        fails += 0 if ok else 1

    tx_path = os.path.join(ROOT, "programs", "usb_fs_tx.pga")
    rx_path = os.path.join(ROOT, "programs", "usb_fs_rx.pga")
    tx_src = open(tx_path, encoding="utf-8").read()
    rx_src = open(rx_path, encoding="utf-8").read()
    p_tx, p_rx = load_file(tx_path), load_file(rx_path)

    # 1. On-chip 12 Mbit/s loopback with heavy bit-stuffing
    payload = [0xFF, 0xFF, 0x7E, 0x00, 0x55, 0xAA]
    pkt_setup = make_token(PID_SETUP, 0, 0)
    pkt_data0 = make_data(PID_DATA0, payload)
    lb = run_loopback(p_tx, p_rx, [pkt_setup, pkt_data0])
    check("12 Mbit/s loopback: SETUP token",
          lb[0][0] == pkt_setup and lb[0][1] and lb[0][2],
          f"rx={[hex(x) for x in lb[0][0]]}")
    check("12 Mbit/s loopback: DATA0 (0xFF, 0xFF stuffing + CRC-16/USB)",
          lb[1][0] == pkt_data0 and lb[1][1] and lb[1][2],
          f"rx={[hex(x) for x in lb[1][0]]}")

    # 2. Full USB 1.1 FS Enumeration
    enum_ok = run_enumeration(p_tx, p_rx)
    check("USB 1.1 FS enumeration (GET_DESC Dev -> SET_ADDR 5 -> GET_DESC Cfg -> SET_CFG 1)", enum_ok)

    # 3. Program mutants (must all be killed)
    mutants = [
        ("TX wrong bit timing (6 ticks/bit)",
         tx_src.replace("nop             [1]", "nop             [2]"), rx_src),
        ("TX starts before the packet is in the FIFO",
         tx_src.replace("jmp level ", "jmp cmp1 "), rx_src),
        ("TX bit-stuffing disabled",
         tx_src.replace("stuff 6", "stuff 0"), rx_src),
        ("TX NRZ instead of NRZI",
         tx_src.replace(".linecode nrzi", ".linecode nrz"), rx_src),
        ("TX missing EOP SE0",
         tx_src.replace("set pins, 0     [4]", "set pins, 1     [4]"), rx_src),
    ]
    for mname, mtx, mrx in mutants:
        pt, pr = assemble(mtx, "m_tx"), assemble(mrx, "m_rx")
        m_lb = run_loopback(pt, pr, [pkt_data0])
        killed = (m_lb[0][0] != pkt_data0) or (not m_lb[0][2]) or (not run_enumeration(pt, pr))
        check(f"Mutant killed: {mname}", killed)

    print("usb_fs_enum:", "all passed" if not fails else f"{fails} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
