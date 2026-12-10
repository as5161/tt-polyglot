"""Basys 3 FPGA SPI bench (master and target on one chip), on the model.

Board (9 Dec 2026): fpga/basys3/spi_master_div8.pga on core 0 (uio0 SCK,
uio1 CS_n, uio2 MOSI, uio3 MISO) and fpga/basys3/spi_target_uio47.pga on core 1
(uio4 MOSI, uio5 SCK, uio6 CS_n, uio7 MISO), jumpers JB1->JB8, JB2->JB9,
JB3->JB7, JB4->JB10:

  --push "1:0x5A,0x3C" --push "0:0xA5,0x0F"
      core 0 RX [0x5a, 0x3c]   core 1 RX [0xa5, 0x0f]

With programs/spi_master.pga (clkdiv 4) the board gave core 0 RX [0x6d, 0x1e]:
the target's MISO arrives one bit late. tt_um_polyglot passes every input through
two flops (src/project.v), and an asynchronous edge can wait up to one more
clock to be sampled, so a pin seen by the other core is 2-3 clocks old. The
cluster model has no synchronisers, so this test adds them as an input delay of
`lat` clocks: clkdiv 4 works at 2 and fails from 3; clkdiv 8 works up to 6.

    python3 test/proto/test_fpga_spi_bench.py

SPDX-License-Identifier: Apache-2.0
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..", "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))

from polyglot.asm import load_file  # noqa: E402
from polyglot.run import Bus, load  # noqa: E402
from polyglot.sim import Cluster  # noqa: E402

NETS = ((0, 5), (1, 6), (2, 4), (3, 7))   # master pin <-> target pin (Pmod jumpers)
FAILS = []


def ok(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


def run(master, lat, mw=(0xA5, 0x0F), tw=(0x5A, 0x3C), cycles=30000):
    m = Cluster(aw=8)
    bus = Bus(m)
    load(bus, load_file(os.path.join(ROOT, master)), 0, 0)
    load(bus, load_file(os.path.join(ROOT, "fpga", "basys3", "spi_target_uio47.pga")), 1, 0)
    for w in mw:
        bus.cyc(1, 0, 0x80 + 5, w)
    for w in tw:
        bus.cyc(1, 0, 0x80 + 8 + 5, w)

    def pad():
        v = 0
        for i in range(8):
            v |= ((m.pout >> i) & 1 if (m.poe >> i) & 1 else 1) << i
        for net in NETS:
            a = 1
            for i in net:
                a &= (m.pout >> i) & 1 if (m.poe >> i) & 1 else 1
            for i in net:
                v = (v & ~(1 << i)) | (a << i)
        return v

    hist = [pad()] * (lat + 1)
    bus.pins = hist[0]
    bus.cyc(1, 0, 0xA0, 0b11 | (0b11 << 4) | (0b11 << 8))
    for _ in range(cycles):
        hist.append(pad())
        hist.pop(0)
        bus.pins = hist[0]          # what the cores see: the pads `lat` clocks ago
        bus.cyc()
    bus.cyc(1, 0, 0xA0, 0)
    rx = []
    for c in (0, 1):
        r = []
        while not m.cores[c].rx.empty:
            r.append(bus.cyc(0, 1, 0x80 + 8 * c + 5) & 0xFF)
        rx.append(r)
    return rx


def main():
    want = [[0x5A, 0x3C], [0xA5, 0x0F]]
    div8 = "fpga/basys3/spi_master_div8.pga"
    div4 = "programs/spi_master.pga"
    for lat in range(2, 7):
        rx = run(div8, lat)
        ok(rx == want, f"clkdiv 8, input latency {lat}: master RX {[hex(x) for x in rx[0]]}, target RX {[hex(x) for x in rx[1]]}")
    ok(run(div4, 2) == want, "clkdiv 4, latency 2 (no slack): passes")
    rx = run(div4, 3)
    ok(rx[1] == [0xA5, 0x0F] and rx[0] != [0x5A, 0x3C],
       f"clkdiv 4, latency 3: target still right, master one bit late ({[hex(x) for x in rx[0]]}; board 0x6d, 0x1e)")
    print("fpga_spi_bench:", "all passed" if not FAILS else f"{len(FAILS)} FAILED")
    sys.exit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
