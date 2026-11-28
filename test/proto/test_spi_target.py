"""SPI target (programs/spi_target.pga) against an independent SPI master model.

Runs the cycle-accurate Polyglot model (tools/polyglot/sim.py) with:
  uio0 = MOSI (driven by master)
  uio1 = SCK  (driven by master)
  uio2 = CS_n (driven by master)
  uio3 = MISO (driven by target when CS_n is low, tri-stated when high)

Checks:
  1. Single-byte full-duplex transfer + MISO tri-state when idle.
  2. Multi-byte burst under a single CS_n assertion.
  3. Back-to-back separate frames with pre-queued TX data (no dropped byte).
  4. Empty TX FIFO returns 0x00 dummy byte without corrupting the next frame.

    python3 test/proto/test_spi_target.py

SPDX-License-Identifier: Apache-2.0
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))

from polyglot.asm import load_file  # noqa: E402
from polyglot.run import Bus, load  # noqa: E402
from polyglot.sim import Cluster  # noqa: E402

MOSI = 0
SCK = 1
CS_N = 2
MISO = 3


class SpiTargetHarness:
    def __init__(self, half_period=16):
        self.half = half_period
        self.m = Cluster(aw=8)
        self.bus = Bus(self.m)
        prog = load_file(os.path.join(HERE, "..", "..", "programs", "spi_target.pga"))
        load(self.bus, prog, 0, 0)
        self.bus.pins = 1 << CS_N  # idle: CS_n high, SCK low, MOSI low
        self.bus.cyc(1, 0, 0xA0, 1 | (1 << 4) | (1 << 8))
        self.rx = []
        self._tick(10)

    def _tick(self, n=1):
        for _ in range(n):
            if not self.m.cores[0].rx.empty:
                self.rx.append(self.bus.cyc(0, 1, 0x80 + 5) & 0xFF)
            else:
                self.bus.cyc()

    def push_tx(self, data):
        for b in data:
            self.bus.cyc(1, 0, 0x80 + 5, b & 0xFF)

    def miso_oe(self):
        return (self.m.poe >> MISO) & 1

    def miso_val(self):
        return (self.m.pout >> MISO) & 1

    def transfer(self, tx_bytes):
        """Run one SPI Mode-0 frame (CS_n low -> bytes -> CS_n high)."""
        got = []
        self.bus.pins = 0  # CS_n low, SCK low, MOSI 0
        self._tick(self.half)
        for b in tx_bytes:
            rx_b = 0
            for i in range(7, -1, -1):
                bit = (b >> i) & 1
                self.bus.pins = bit << MOSI  # SCK low, CS_n low
                self._tick(self.half)
                self.bus.pins = (bit << MOSI) | (1 << SCK)  # SCK rising edge
                rx_b = (rx_b << 1) | self.miso_val()
                self._tick(self.half)
            got.append(rx_b)
        self.bus.pins = 0  # SCK low, CS_n still low briefly
        self._tick(self.half)
        self.bus.pins = 1 << CS_N  # CS_n high (deselect)
        self._tick(self.half)
        return got


def main():
    fails = 0

    def check(name, ok, detail=""):
        nonlocal fails
        print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))
        fails += 0 if ok else 1

    # 1. Single-byte full duplex + MISO tri-state check
    h = SpiTargetHarness()
    check("MISO tri-stated while idle", h.miso_oe() == 0, f"oe={h.miso_oe()}")
    h.push_tx([0x5A])
    miso = h.transfer([0xA5])
    check("single-byte full duplex", miso == [0x5A] and h.rx == [0xA5],
          f"miso={[hex(x) for x in miso]} rx={[hex(x) for x in h.rx]}")
    check("MISO released after CS_n high", h.miso_oe() == 0, f"oe={h.miso_oe()}")

    # 2. Multi-byte burst under one CS_n
    h = SpiTargetHarness()
    h.push_tx([0xFE, 0xDC, 0xBA, 0x98])
    miso = h.transfer([0x01, 0x23, 0x45, 0x67])
    check("4-byte burst full duplex",
          miso == [0xFE, 0xDC, 0xBA, 0x98] and h.rx == [0x01, 0x23, 0x45, 0x67],
          f"miso={[hex(x) for x in miso]} rx={[hex(x) for x in h.rx]}")

    # 3. Two separate frames with pre-queued TX bytes (no dropped byte)
    h = SpiTargetHarness()
    h.push_tx([0x11, 0x22])
    m1 = h.transfer([0xAA])
    m2 = h.transfer([0xBB])
    check("two frames preserve pre-queued TX",
          m1 == [0x11] and m2 == [0x22] and h.rx == [0xAA, 0xBB],
          f"m1={[hex(x) for x in m1]} m2={[hex(x) for x in m2]} rx={[hex(x) for x in h.rx]}")

    # 4. Empty TX FIFO returns 0x00, then newly pushed byte works on next frame
    h = SpiTargetHarness()
    m1 = h.transfer([0xCC])
    h.push_tx([0x77])
    m2 = h.transfer([0xDD])
    check("empty TX fallback + next frame",
          m1 == [0x00] and m2 == [0x77] and h.rx == [0xCC, 0xDD],
          f"m1={[hex(x) for x in m1]} m2={[hex(x) for x in m2]} rx={[hex(x) for x in h.rx]}")

    print("spi_target:", "all passed" if not fails else f"{fails} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())