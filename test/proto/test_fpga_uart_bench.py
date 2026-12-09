"""Basys 3 FPGA UART bench, reproduced on the cycle-accurate model.

The board test puts programs/uart_tx.pga on core 0 (TX on uo0 = JC1) and
programs/uart_rx.pga on core 1 (RX on ui0 = JA7), with one jumper JC1 -> JA7.
uo0 comes out of reset low. Before uart_rx waited for an idle line, that low
level was taken as a start bit and the first byte came out shifted with the
framing-error flag set (board, 9 Dec 2026, first run: 0x48 -> 0x90, FLAGS 0x01;
a following run, line already idle, gave [0x55, 0x00, 0xff, 0xa5], FLAGS 0x00).
Expected with the current programs, from the first run on:

  --push "0:0x48,0x69"               core 1 RX [0x48, 0x69], FLAGS 0x00
  --push "0:0x55,0x00,0xFF,0xA5"     core 1 RX [0x55, 0x00, 0xff, 0xa5], FLAGS 0x00

    python3 test/proto/test_fpga_uart_bench.py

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

UO0, UI0 = 8, 16          # model pin numbers (asm.PINS)
FAILS = []


def ok(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


def run(words, rx_prog=None, jumper=True, cycles=60000):
    m = Cluster(aw=8)
    bus = Bus(m)
    load(bus, load_file(os.path.join(ROOT, "programs", "uart_tx.pga")), 0, 0)
    load(bus, rx_prog or load_file(os.path.join(ROOT, "programs", "uart_rx.pga")), 1, 0)
    for w in words:
        bus.cyc(1, 0, 0x80 + 5, w)
    bus.cyc(1, 0, 0xA2, 0)                                # clear flags
    bus.cyc(1, 0, 0xA0, 0b11 | (0b11 << 4) | (0b11 << 8))  # enable cores 0,1, restart, divsync
    rx = []
    for _ in range(cycles):
        line = (m.pout >> UO0) & 1 if jumper else 0       # uo is a plain output
        bus.pins = line << UI0
        if not m.cores[1].rx.empty:
            rx.append(bus.cyc(0, 1, 0x80 + 8 + 5) & 0xFF)
        else:
            bus.cyc()
    return rx, m.flags


def main():
    for words in ([0x48, 0x69], [0x55, 0x00, 0xFF, 0xA5]):
        rx, flags = run(words)
        ok(rx == words and flags & 1 == 0, f"push {[hex(w) for w in words]}: RX {[hex(w) for w in rx]}, flags {flags:#04x}")

    # the board's first-run glitch, reproduced with the old receiver (no idle wait)
    src = open(os.path.join(ROOT, "programs", "uart_rx.pga")).read()
    old = src.replace("    wait 1 pin 0                 ; wait for an idle (high) line first: a line\n"
                      "                                 ; that starts low is not a start bit\n", "")
    ok(old != src, "old receiver built (idle wait removed)")
    rx, flags = run([0x48, 0x69], rx_prog=assemble(old, "uart_rx"))
    ok(rx == [0x90, 0x69] and flags & 1, f"old receiver reproduces the board glitch: RX {[hex(w) for w in rx]}, flags {flags:#04x}")

    rx, _ = run([0x48, 0x69], jumper=False)
    ok(rx != [0x48, 0x69], f"no jumper: no 'Hi' (RX {[hex(w) for w in rx]})")

    print("fpga_uart_bench:", "all passed" if not FAILS else f"{len(FAILS)} FAILED")
    sys.exit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
