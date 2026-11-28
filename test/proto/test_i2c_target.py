"""I2C target (programs/i2c_target.pga) against an independent I2C master model.

Runs the cycle-accurate Polyglot model (tools/polyglot/sim.py) with wired-AND
open-drain lines on uio4 (SCL) and uio5 (SDA).

Checks:
  1. Multi-byte write to address 0x42 (ACKed, bytes arrive in RX FIFO).
  2. Wrong address (0x50) is NACKed and target recovers cleanly.
  3. Write + Repeated START + 2-byte Read (ACK then NACK + STOP).
  4. Live hardware clock stretching: master starts a Read while TX FIFO is
     empty; target holds SCL low until host pushes the reply byte, then
     releases SCL and shifts out the byte cleanly.

    python3 test/proto/test_i2c_target.py

SPDX-License-Identifier: Apache-2.0
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))

from polyglot.asm import load_file  # noqa: E402
from polyglot.run import Bus, load  # noqa: E402
from polyglot.sim import Cluster  # noqa: E402

SCL = 4
SDA = 5
ADDR = 0x42


class I2cTargetHarness:
    def __init__(self, quarter=20):
        self.q = quarter
        self.m = Cluster(aw=8)
        self.bus = Bus(self.m)
        prog = load_file(os.path.join(HERE, "..", "..", "programs", "i2c_target.pga"))
        load(self.bus, prog, 0, 0)
        self.m_scl = 1
        self.m_sda = 1
        self.rx = []
        self.stretch_cycles = 0
        self.bus.pins = (1 << SCL) | (1 << SDA)
        self.bus.cyc(1, 0, 0xA0, 1 | (1 << 4) | (1 << 8))
        self._step(12)

    def _bus_levels(self):
        t_scl_low = ((self.m.poe >> SCL) & 1) and not ((self.m.pout >> SCL) & 1)
        t_sda_low = ((self.m.poe >> SDA) & 1) and not ((self.m.pout >> SDA) & 1)
        scl = 0 if (not self.m_scl or t_scl_low) else 1
        sda = 0 if (not self.m_sda or t_sda_low) else 1
        return scl, sda

    def _step(self, n=1, on_cycle=None):
        for _ in range(n):
            scl, sda = self._bus_levels()
            self.bus.pins = (scl << SCL) | (sda << SDA)
            if not self.m.cores[0].rx.empty:
                self.rx.append(self.bus.cyc(0, 1, 0x80 + 5) & 0xFF)
            else:
                self.bus.cyc()
            if on_cycle is not None:
                on_cycle()

    def _release_scl_and_wait(self, on_cycle=None, timeout=2000):
        self.m_scl = 1
        for _ in range(timeout):
            scl, _ = self._bus_levels()
            if scl == 1:
                return
            self.stretch_cycles += 1
            self._step(1, on_cycle=on_cycle)
        raise RuntimeError("Timeout waiting for target to release SCL (clock stretch)")

    def push_tx(self, data):
        for b in data:
            self.bus.cyc(1, 0, 0x80 + 5, b & 0xFF)

    def start(self):
        self.m_sda = 1
        self._step(self.q)
        self._release_scl_and_wait()
        self._step(self.q)
        self.m_sda = 0
        self._step(self.q)
        self.m_scl = 0
        self._step(self.q)

    def stop(self):
        self.m_sda = 0
        self._step(self.q)
        self._release_scl_and_wait()
        self._step(self.q)
        self.m_sda = 1
        self._step(self.q * 2)

    def write_byte(self, b):
        for i in range(7, -1, -1):
            self.m_sda = (b >> i) & 1
            self._step(self.q)
            self._release_scl_and_wait()
            self._step(self.q * 2)
            self.m_scl = 0
            self._step(self.q)
        # 9th clock: read target ACK (0 = ACK, 1 = NACK)
        self.m_sda = 1
        self._step(self.q)
        self._release_scl_and_wait()
        self._step(self.q)
        _, ack = self._bus_levels()
        self._step(self.q)
        self.m_scl = 0
        self._step(self.q)
        return ack == 0

    def read_byte(self, send_ack=True, on_cycle=None):
        val = 0
        self.m_sda = 1
        for _ in range(8):
            self._step(self.q, on_cycle=on_cycle)
            self._release_scl_and_wait(on_cycle=on_cycle)
            self._step(self.q, on_cycle=on_cycle)
            _, sda = self._bus_levels()
            val = (val << 1) | sda
            self._step(self.q, on_cycle=on_cycle)
            self.m_scl = 0
            self._step(self.q, on_cycle=on_cycle)
        # 9th clock: master drives ACK (0) or NACK (1)
        self.m_sda = 0 if send_ack else 1
        self._step(self.q, on_cycle=on_cycle)
        self._release_scl_and_wait(on_cycle=on_cycle)
        self._step(self.q * 2, on_cycle=on_cycle)
        self.m_scl = 0
        self._step(self.q, on_cycle=on_cycle)
        self.m_sda = 1
        return val


def main():
    fails = 0

    def check(name, ok, detail=""):
        nonlocal fails
        print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))
        fails += 0 if ok else 1

    # 1. Multi-byte write to 0x42
    h = I2cTargetHarness()
    h.start()
    acks = [h.write_byte(ADDR << 1)]
    for b in [0xDE, 0xAD, 0xBE, 0xEF]:
        acks.append(h.write_byte(b))
    h.stop()
    h._step(20)
    check("multi-byte write ACKed & received",
          all(acks) and h.rx == [0xDE, 0xAD, 0xBE, 0xEF],
          f"acks={acks} rx={[hex(x) for x in h.rx]}")

    # 2. Wrong address is NACKed, then valid address still works
    h = I2cTargetHarness()
    h.start()
    wrong_ack = h.write_byte(0x50 << 1)
    h.stop()
    h.start()
    good_ack = h.write_byte(ADDR << 1)
    b_ack = h.write_byte(0x77)
    h.stop()
    h._step(20)
    check("wrong address NACKed + recovery",
          (not wrong_ack) and good_ack and b_ack and h.rx == [0x77],
          f"wrong_ack={wrong_ack} good_ack={good_ack} rx={[hex(x) for x in h.rx]}")

    # 3. Write register address + Repeated START + 2-byte Read
    h = I2cTargetHarness()
    h.push_tx([0x5A, 0xC3])
    h.start()
    a1 = h.write_byte(ADDR << 1)
    a2 = h.write_byte(0x10)
    h.start()  # Repeated START
    a3 = h.write_byte((ADDR << 1) | 1)
    r1 = h.read_byte(send_ack=True)
    r2 = h.read_byte(send_ack=False)
    h.stop()
    h._step(20)
    check("write + repeated START + 2-byte read",
          a1 and a2 and a3 and h.rx == [0x10] and [r1, r2] == [0x5A, 0xC3],
          f"acks={[a1, a2, a3]} rx={[hex(x) for x in h.rx]} read={[hex(r1), hex(r2)]}")

    # 4. Live clock stretching: TX FIFO empty when Read begins, host pushes late
    h = I2cTargetHarness()
    h.start()
    a_rd = h.write_byte((ADDR << 1) | 1)
    h.stretch_cycles = 0
    pushed = [False]

    def delayed_push():
        if not pushed[0] and h.stretch_cycles >= 150:
            h.push_tx([0x99])
            pushed[0] = True

    val = h.read_byte(send_ack=False, on_cycle=delayed_push)
    h.stop()
    check("live hardware clock stretching on empty TX",
          a_rd and pushed[0] and h.stretch_cycles >= 150 and val == 0x99,
          f"stretched={h.stretch_cycles}cyc val={hex(val)}")

    print("i2c_target:", "all passed" if not fails else f"{fails} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())