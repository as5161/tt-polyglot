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


def run(master_words, target_words=(), cycles=60000):
    m = Cluster(aw=8)
    bus = Bus(m)
    load(bus, load_file(os.path.join(ROOT, "programs", "i2c_master.pga")), 0, 0)
    load(bus, load_file(os.path.join(ROOT, "fpga", "basys3", "i2c_target_uio67.pga")), 1, 0)
    for w in master_words:
        bus.cyc(1, 0, 0x80 + 5, w)
    for w in target_words:
        bus.cyc(1, 0, 0x80 + 8 + 5, w)
    bus.pins = (1 << M_SCL) | (1 << M_SDA) | (1 << T_SCL) | (1 << T_SDA)
    bus.cyc(1, 0, 0xA0, 0b11 | (1 << 4) | (1 << 8))  # enable cores 0,1, restart, divsync
    rx = ([], [])
    for _ in range(cycles):
        def low(b):
            return (m.poe >> b) & 1 and not (m.pout >> b) & 1
        scl = 0 if low(M_SCL) or low(T_SCL) else 1
        sda = 0 if low(M_SDA) or low(T_SDA) else 1
        bus.pins = (scl << M_SCL) | (sda << M_SDA) | (scl << T_SCL) | (sda << T_SDA)
        popped = False
        for c in (0, 1):
            if not m.cores[c].rx.empty:
                rx[c].append(bus.cyc(0, 1, 0x80 + 8 * c + 5) & 0x1FF)
                popped = True
                break
        if not popped:
            bus.cyc()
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
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
