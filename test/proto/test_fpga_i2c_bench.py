"""Basys 3 FPGA I2C bench, reproduced on the cycle-accurate model.

The board test puts i2c_master on core 0 (uio4 SCL / uio5 SDA) and
fpga/basys3/i2c_target_uio67.pga on core 1 (uio6 SCL / uio7 SDA), with two
jumpers on the Pmod (uio4<->uio6, uio5<->uio7) and pull-ups on both nets.
Pull-up plus open-drain drivers make each net a wired-AND of both cores,
which the model reproduces here. Expected words are the ones seen on the
board (fpga_run.py output):

  write      --push "0:0xA120,0x77A0"
             core 0 RX [0x108, 0x1bc] (address ACK, data ACK)
             core 1 RX [0xde]         (byte received by the target)
  write+read --push "1:0x5A" --push "0:0xA120,0x77A0,0xA160,0x7FE0"
             core 0 RX [0x108, 0x1bc, 0x10a, 0xb5] (read byte 0x5A, NACK)
  stretch    same read with nothing in the target's TX FIFO: the target holds
             SCL low, the master stops after the read address
             core 0 RX [0x108, 0x1bc, 0x10a], core 1 RX [0xde], PINS uio = 0xaf
  four cores the write+read above plus uart_tx (core 2) -> uart_rx (core 3) over
             a uo0 -> ui0 jumper, all four at once (board, 9 Dec 2026):
             core 0 RX [0x108, 0x1bc, 0x10a, 0xb5], core 1 [0xde], core 3 [0x48, 0x69]

    python3 test/proto/test_fpga_i2c_bench.py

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

M_SCL, M_SDA, T_SCL, T_SDA = 4, 5, 6, 7


def run(master_words, target_words=(), cycles=60000, uart_words=None, state=None):
    """uart_words: also run uart_tx (core 2) -> uart_rx (core 3) over uo0 -> ui0."""
    m = Cluster(aw=8)
    bus = Bus(m)
    load(bus, load_file(os.path.join(ROOT, "programs", "i2c_master.pga")), 0, 0)
    load(bus, load_file(os.path.join(ROOT, "fpga", "basys3", "i2c_target_uio67.pga")), 1, 0)
    ncores = 2
    if uart_words is not None:
        load(bus, load_file(os.path.join(ROOT, "programs", "uart_tx.pga")), 2, 0)
        load(bus, load_file(os.path.join(ROOT, "programs", "uart_rx.pga")), 3, 0)
        for w in uart_words:
            bus.cyc(1, 0, 0x80 + 16 + 5, w)
        ncores = 4
    for w in master_words:
        bus.cyc(1, 0, 0x80 + 5, w)
    for w in target_words:
        bus.cyc(1, 0, 0x80 + 8 + 5, w)
    mask = (1 << ncores) - 1

    def pins():
        def low(b):
            return (m.poe >> b) & 1 and not (m.pout >> b) & 1
        scl = 0 if low(M_SCL) or low(T_SCL) else 1
        sda = 0 if low(M_SDA) or low(T_SDA) else 1
        uart = ((m.pout >> 8) & 1) << 16 if uart_words is not None else 0
        return (scl << M_SCL) | (sda << M_SDA) | (scl << T_SCL) | (sda << T_SDA) | uart

    bus.pins = pins()
    bus.cyc(1, 0, 0xA0, mask | (mask << 4) | (mask << 8))  # enable, restart, divsync
    rx = [[] for _ in range(ncores)]
    for _ in range(cycles):
        bus.pins = pins()
        popped = False
        for c in range(ncores):
            if not m.cores[c].rx.empty:
                rx[c].append(bus.cyc(0, 1, 0x80 + 8 * c + 5) & 0x1FF)
                popped = True
                break
        if not popped:
            bus.cyc()
    if state is not None:
        state["uio"] = bus.pins & 0xFF
        state["flags"] = m.flags
    return rx


def check(name, got, want):
    ok = got == want
    print(f"{'PASS' if ok else 'FAIL'}  {name}: got {[hex(x) for x in got]} want {[hex(x) for x in want]}")
    return ok


def main():
    ok = True
    rx0, rx1 = run([0xA120, 0x77A0])
    ok &= check("write: master RX", rx0, [0x108, 0x1BC])
    ok &= check("write: target RX", rx1, [0xDE])
    rx0, rx1 = run([0xA120, 0x77A0, 0xA160, 0x7FE0], [0x5A], cycles=120000)
    ok &= check("write+read: master RX", rx0, [0x108, 0x1BC, 0x10A, 0xB5])
    ok &= check("write+read: target RX", rx1, [0xDE])
    st = {}
    rx0, rx1 = run([0xA120, 0x77A0, 0xA160, 0x7FE0], cycles=120000, state=st)
    ok &= check("stretch: master RX", rx0, [0x108, 0x1BC, 0x10A])
    ok &= check("stretch: target RX", rx1, [0xDE])
    # uio7..4 = SDA, SCL, SDA, SCL = 1010 (board PINS low byte 0xaf; uio3..0 are unused)
    ok &= check("stretch: uio7..4 (SCL held low)", [st["uio"] & 0xF0], [0xA0])
    st = {}
    rx = run([0xA120, 0x77A0, 0xA160, 0x7FE0], [0x5A], cycles=120000, uart_words=[0x48, 0x69], state=st)
    ok &= check("four cores: I2C master RX", rx[0], [0x108, 0x1BC, 0x10A, 0xB5])
    ok &= check("four cores: I2C target RX", rx[1], [0xDE])
    ok &= check("four cores: UART RX", [w & 0xFF for w in rx[3]], [0x48, 0x69])
    ok &= check("four cores: flags", [st["flags"]], [0])
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
