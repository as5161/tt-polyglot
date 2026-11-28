"""USB 1.1 low-speed RX (programs/usb_ls_rx.pga) verification.

Tests both:
  1. On-chip loopback: Core 0 (usb_ls_tx.pga on uo4/uo5) wired directly into
     Core 1 (usb_ls_rx.pga on ui0/ui1), including heavy bit-stuffing (0xFF, 0xFF)
     and back-to-back packets.
  2. Independent Python USB-LS transmitter driving ui0/ui1 directly:
     - 1-byte ACK handshake (PID 0xD2)
     - 3-byte IN token
     - DATA0 packet with bit-stuffing and real CRC-16/USB check

    python3 test/proto/test_usb_ls_rx.py

SPDX-License-Identifier: Apache-2.0
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))

from polyglot.asm import load_file  # noqa: E402
from polyglot.run import Bus, load  # noqa: E402
from polyglot.sim import Cluster  # noqa: E402

B = 40          # cycles per bit at 60 MHz (1.5 Mbit/s)
UI0 = 16        # D+ input
UI1 = 17        # D- input
UO4 = 12        # D+ output from usb_ls_tx
UO5 = 13        # D- output from usb_ls_tx


def crc16_usb(data):
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if (crc & 1) else (crc >> 1)
    return (~crc) & 0xFFFF


def encode_usb_ls(payload_bytes):
    """Encode SYNC (0x80) + payload_bytes into NRZI symbols (2=J, 1=K, 0=SE0)."""
    bits = []
    for b in [0x80] + list(payload_bytes):
        for i in range(8):
            bits.append((b >> i) & 1)

    state = 2  # idle J (D+=0, D-=1)
    ones = 0
    syms = []
    for bit in bits:
        if bit == 0:
            state = 1 if state == 2 else 2
            ones = 0
            syms.append(state)
        else:
            syms.append(state)
            ones += 1
            if ones == 6:
                state = 1 if state == 2 else 2
                ones = 0
                syms.append(state)
    syms += [0, 0, 2, 2]  # EOP: SE0, SE0, J, J
    return syms


def run_python_tx(packets):
    """Drive usb_ls_rx (Core 0) from an independent Python USB-LS encoder."""
    m = Cluster(aw=8)
    bus = Bus(m)
    prog = load_file(os.path.join(HERE, "..", "..", "programs", "usb_ls_rx.pga"))
    load(bus, prog, 0, 0)
    bus.pins = 2 << UI0  # idle J
    bus.cyc(1, 0, 0xA0, 1 | (1 << 4) | (1 << 8))

    for _ in range(20):
        bus.cyc()

    results = []
    for pkt in packets:
        rx = []
        eop_seen = False
        bus.cyc(1, 0, 0xA2, 0)  # clear flags
        for sym in encode_usb_ls(pkt):
            bus.pins = sym << UI0
            for _ in range(B):
                if not m.cores[0].rx.empty:
                    rx.append(bus.cyc(0, 1, 0x80 + 5) & 0xFF)
                else:
                    bus.cyc()
        bus.pins = 2 << UI0
        for _ in range(B * 2):
            if not m.cores[0].rx.empty:
                rx.append(bus.cyc(0, 1, 0x80 + 5) & 0xFF)
            else:
                bus.cyc()
        flags = bus.cyc(0, 1, 0xA2) & 0xFF
        eop_seen = bool(flags & (1 << 2))
        results.append((rx, eop_seen))
    return results


def run_loopback(packet_words_list):
    """Core 0 (usb_ls_tx on uo4/uo5) wired straight to Core 1 (usb_ls_rx on ui0/ui1)."""
    m = Cluster(aw=8)
    bus = Bus(m)
    p_tx = load_file(os.path.join(HERE, "..", "..", "programs", "usb_ls_tx.pga"))
    p_rx = load_file(os.path.join(HERE, "..", "..", "programs", "usb_ls_rx.pga"))
    load(bus, p_tx, 0, 0)
    load(bus, p_rx, 1, 0)

    bus.pins = 2 << UI0
    bus.cyc(1, 0, 0xA0, 0x03 | (0x03 << 4) | (0x03 << 8))

    def step_loopback():
        dp = (m.pout >> UO4) & 1
        dm = (m.pout >> UO5) & 1
        bus.pins = (m.pout & 0x7F00) | (dp << UI0) | (dm << UI1)

    for _ in range(30):
        step_loopback()
        bus.cyc()

    results = []
    for words in packet_words_list:
        q = list(words)
        rx = []
        bus.cyc(1, 0, 0xA2, 0)  # clear flags
        for _ in range(len(words) * 20 * B + 12 * B):
            step_loopback()
            if q and not m.cores[0].tx.full:
                bus.cyc(1, 0, 0x80 + 5, q.pop(0))
            elif not m.cores[1].rx.empty:
                rx.append(bus.cyc(0, 1, 0x80 + 8 + 5) & 0xFF)
            else:
                bus.cyc()
        flags = bus.cyc(0, 1, 0xA2) & 0xFF
        results.append((rx, bool(flags & (1 << 1)), bool(flags & (1 << 2))))
    return results


def main():
    fails = 0

    def check(name, ok, detail=""):
        nonlocal fails
        print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))
        fails += 0 if ok else 1

    # 1. Independent Python USB-LS TX -> usb_ls_rx
    data_payload = [0xFF, 0xFF, 0x7E, 0x00, 0x55, 0xAA]
    crc = crc16_usb(data_payload)
    data0_pkt = [0xC3] + data_payload + [crc & 0xFF, (crc >> 8) & 0xFF]
    py_pkts = [
        [0xD2],                   # ACK handshake (1 byte)
        [0x69, 0x00, 0x10],       # IN token (3 bytes)
        data0_pkt,                # DATA0 with heavy bit-stuffing + CRC-16/USB
    ]
    res = run_python_tx(py_pkts)
    check("Python TX -> RX: ACK handshake (0xD2)",
          res[0][0] == [0xD2] and res[0][1],
          f"rx={[hex(x) for x in res[0][0]]} eop={res[0][1]}")
    check("Python TX -> RX: IN token",
          res[1][0] == [0x69, 0x00, 0x10] and res[1][1],
          f"rx={[hex(x) for x in res[1][0]]} eop={res[1][1]}")
    got_crc = (res[2][0][-1] << 8) | res[2][0][-2] if len(res[2][0]) >= 2 else -1
    check("Python TX -> RX: DATA0 bit-unstuffing + CRC-16/USB",
          res[2][0] == data0_pkt and res[2][1] and got_crc == crc,
          f"rx={[hex(x) for x in res[2][0]]} eop={res[2][1]} crc={hex(got_crc)}")

    # 2. On-chip loopback: Core 0 (usb_ls_tx) -> Core 1 (usb_ls_rx)
    lb_pkts = [
        [0x2D80, 0x1000],                      # SYNC + SETUP token
        [0xC380, 0xFFFF, 0x007E, 0x55AA],      # SYNC + DATA0 with stuffed 0xFF, 0xFF
    ]
    lb = run_loopback(lb_pkts)
    check("Loopback Core 0 TX -> Core 1 RX: SETUP token",
          lb[0][0] == [0x2D, 0x00, 0x10] and lb[0][1] and lb[0][2],
          f"rx={[hex(x) for x in lb[0][0]]} tx_done={lb[0][1]} rx_eop={lb[0][2]}")
    check("Loopback Core 0 TX -> Core 1 RX: DATA0 with bit-stuffing",
          lb[1][0] == [0xC3, 0xFF, 0xFF, 0x7E, 0x00, 0xAA, 0x55] and lb[1][1] and lb[1][2],
          f"rx={[hex(x) for x in lb[1][0]]} tx_done={lb[1][1]} rx_eop={lb[1][2]}")

    print("usb_ls_rx:", "all passed" if not fails else f"{fails} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())