"""All 4 cores running concurrently + 256-word bank page-crossing test.

Runs 4 independent workloads simultaneously on one Polyglot Cluster (aw=8):
  Core 0 (uio0..3): SPI master (programs/spi_master.pga) vs SPI slave model
  Core 1 (uio4..5): I2C target (programs/i2c_target.pga) vs I2C master model
  Core 2 (uio6):    1-Wire master (programs/onewire.pga) vs 1-Wire device model
  Core 3 (bank 3):  256-word page-crossing program (Page 0 <-> Page 1 via mov pc)

    python3 test/proto/test_four_cores.py

SPDX-License-Identifier: Apache-2.0
"""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))
sys.path.insert(0, HERE)

from polyglot.asm import load_file  # noqa: E402
from polyglot.run import Bus, load  # noqa: E402
from polyglot.sim import Cluster  # noqa: E402
from test_onewire import Device as OneWireDevice, US  # noqa: E402

PAGE0_SRC = """
.program page0
.clkdiv 4
.shift in left
    pull block
    mov x, osr
    set y, 0x80
    mov pc, y
"""

PAGE1_SRC = """
.program page1
.clkdiv 4
.shift in left
    set y, 3
loop:
    add x, 1
    jmp y-- loop
    mov isr, x
    push block
    set y, 0
    mov pc, y
"""


class SpiSlave:
    """Mode-0 SPI slave on uio0=SCK, uio1=CS_n, uio2=MOSI, uio3=MISO."""

    def __init__(self, reply):
        self.reply = list(reply)
        self.got = []
        self.prev_cs = 1
        self.prev_sck = 0
        self.tx_byte = 0
        self.rx_byte = 0
        self.bit_idx = 0
        self.miso = 0

    def _load_next(self):
        self.tx_byte = self.reply.pop(0) if self.reply else 0x00
        self.bit_idx = 0
        self.rx_byte = 0
        self.miso = (self.tx_byte >> 7) & 1

    def step(self, m):
        sck = (m.pout >> 0) & 1 if (m.poe >> 0) & 1 else 0
        cs_n = (m.pout >> 1) & 1 if (m.poe >> 1) & 1 else 1
        mosi = (m.pout >> 2) & 1 if (m.poe >> 2) & 1 else 0

        if self.prev_cs == 1 and cs_n == 0:
            self._load_next()
        elif cs_n == 0:
            if self.prev_sck == 0 and sck == 1:
                self.rx_byte = ((self.rx_byte << 1) | mosi) & 0xFF
                self.bit_idx += 1
            elif self.prev_sck == 1 and sck == 0:
                if self.bit_idx == 8:
                    self.got.append(self.rx_byte)
                    self._load_next()
                else:
                    self.miso = (self.tx_byte >> (7 - self.bit_idx)) & 1

        self.prev_cs = cs_n
        self.prev_sck = sck
        return self.miso


class I2cMasterFSM:
    """Non-blocking I2C master driver on uio4=SCL, uio5=SDA."""

    def __init__(self, quarter=20):
        self.q = quarter
        self.m_scl = 1
        self.m_sda = 1
        self.ops = []
        self.idx = 0
        self.wait = 0
        self.waiting_scl = False
        self.acks = []
        self.read_bytes = []
        self._cur_byte = 0
        self._cur_bits = 0
        self.done = False

    def _add(self, scl, sda, ticks, wait_scl=False, tag=None):
        self.ops.append((scl, sda, ticks, wait_scl, tag))

    def queue_start(self):
        self._add(self.m_scl, 1, self.q)
        self._add(1, 1, self.q, wait_scl=True)
        self._add(1, 0, self.q)
        self._add(0, 0, self.q)

    def queue_stop(self):
        self._add(0, 0, self.q)
        self._add(1, 0, self.q, wait_scl=True)
        self._add(1, 1, self.q * 2)

    def queue_write(self, b):
        for i in range(7, -1, -1):
            bit = (b >> i) & 1
            self._add(0, bit, self.q)
            self._add(1, bit, self.q * 2, wait_scl=True)
            self._add(0, bit, self.q)
        self._add(0, 1, self.q)
        self._add(1, 1, self.q, wait_scl=True)
        self._add(1, 1, self.q, tag="ack")
        self._add(0, 1, self.q)

    def queue_read(self, send_ack):
        for _ in range(8):
            self._add(0, 1, self.q)
            self._add(1, 1, self.q, wait_scl=True)
            self._add(1, 1, self.q, tag="rbit")
            self._add(0, 1, self.q)
        ack_bit = 0 if send_ack else 1
        self._add(0, ack_bit, self.q)
        self._add(1, ack_bit, self.q * 2, wait_scl=True)
        self._add(0, ack_bit, self.q)
        self._add(0, 1, 1)

    def step(self, m):
        t_scl_low = ((m.poe >> 4) & 1) and not ((m.pout >> 4) & 1)
        t_sda_low = ((m.poe >> 5) & 1) and not ((m.pout >> 5) & 1)
        scl = 0 if (not self.m_scl or t_scl_low) else 1
        sda = 0 if (not self.m_sda or t_sda_low) else 1

        if not self.done:
            if self.waiting_scl:
                if scl == 1:
                    self.waiting_scl = False
            elif self.wait > 0:
                self.wait -= 1
            elif self.idx < len(self.ops):
                nscl, nsda, ticks, wscl, tag = self.ops[self.idx]
                self.idx += 1
                self.m_scl, self.m_sda = nscl, nsda
                if tag == "ack":
                    self.acks.append(sda == 0)
                elif tag == "rbit":
                    self._cur_byte = (self._cur_byte << 1) | sda
                    self._cur_bits += 1
                    if self._cur_bits == 8:
                        self.read_bytes.append(self._cur_byte)
                        self._cur_byte = 0
                        self._cur_bits = 0
                self.waiting_scl = wscl
                self.wait = max(0, ticks - 1)
            else:
                self.done = True

        scl = 0 if (not self.m_scl or t_scl_low) else 1
        sda = 0 if (not self.m_sda or t_sda_low) else 1
        return scl, sda


def load_inline(src):
    with tempfile.NamedTemporaryFile("w", suffix=".pga", delete=False) as f:
        f.write(src)
        path = f.name
    try:
        return load_file(path)
    finally:
        os.unlink(path)


def main():
    fails = 0

    def check(name, ok, detail=""):
        nonlocal fails
        print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))
        fails += 0 if ok else 1

    m = Cluster(aw=8)
    bus = Bus(m)

    # Load all 4 cores with independent programs
    p_spi = load_file(os.path.join(HERE, "..", "..", "programs", "spi_master.pga"))
    p_i2c = load_file(os.path.join(HERE, "..", "..", "programs", "i2c_target.pga"))
    p_1w = load_file(os.path.join(HERE, "..", "..", "programs", "onewire.pga"))
    p_pg0 = load_inline(PAGE0_SRC)
    p_pg1 = load_inline(PAGE1_SRC)

    load(bus, p_spi, 0, 0)
    load(bus, p_i2c, 1, 0)
    load(bus, p_1w, 2, 0)
    load(bus, p_pg0, 3, 0)          # Page 0 of Core 3's 256-word bank
    load(bus, p_pg1, 3, 128)        # Page 1 (sets WRAP_TOP=6 so Page 1 doesn't wrap early)
    bus.cyc(1, 0, 0x80 + 8 * 3 + 6, 0)  # start Core 3 at PC = 0x00

    # External models
    spi_slave = SpiSlave([0xFE, 0xDC, 0xBA, 0x98])
    i2c_master = I2cMasterFSM(quarter=20)
    i2c_master._add(1, 1, 200)  # let i2c_target enter idle first
    i2c_master.queue_start()
    i2c_master.queue_write(0x84)  # 0x42 write
    i2c_master.queue_write(0x2A)
    i2c_master.queue_start()      # Repeated START
    i2c_master.queue_write(0x85)  # 0x42 read
    i2c_master.queue_read(send_ack=True)
    i2c_master.queue_read(send_ack=False)
    i2c_master.queue_stop()
    ow_dev = OneWireDevice(present=True, reply=[0xFF, 0xA5])

    tx_q = [
        [0x01, 0x23, 0x45, 0x67],        # Core 0: SPI master
        [0x5A, 0xC3],                     # Core 1: I2C target read replies
        [1, 0xCC << 1, 0xFF << 1],        # Core 2: 1-Wire reset + write 0xCC + read
        [0x10, 0x20, 0x30, 0x40],         # Core 3: Page 0 -> Page 1 (+4) -> Page 0
    ]
    rx_got = [[], [], [], []]

    # Idle pin state before starting all 4 cores simultaneously
    bus.pins = (1 << 4) | (1 << 5) | (1 << 6)
    bus.cyc(1, 0, 0xA0, 0x0F | (0x0F << 4) | (0x0F << 8))

    core3_hit_page1 = False
    total_cycles = 1100 * US + 2 * 8 * 70 * US + 200 * US

    for _ in range(total_cycles):
        miso = spi_slave.step(m)
        scl, sda = i2c_master.step(m)
        ow_low = ((m.poe >> 6) & 1) and not ((m.pout >> 6) & 1)
        ow_lvl = 0 if (ow_low or ow_dev.pull()) else 1
        ow_dev.step(ow_lvl)
        bus.pins = (miso << 3) | (scl << 4) | (sda << 5) | (ow_lvl << 6)

        if m.cores[3].pc >= 128:
            core3_hit_page1 = True

        # Service at most one FIFO op per cycle across the 4 cores
        acted = False
        for c in range(4):
            if tx_q[c] and not m.cores[c].tx.full:
                bus.cyc(1, 0, 0x80 + 8 * c + 5, tx_q[c].pop(0))
                acted = True
                break
            if not m.cores[c].rx.empty:
                rx_got[c].append(bus.cyc(0, 1, 0x80 + 8 * c + 5) & 0xFFFF)
                acted = True
                break
        if not acted:
            bus.cyc()

    check("Core 0: SPI master full-duplex",
          [x & 0xFF for x in rx_got[0]] == [0xFE, 0xDC, 0xBA, 0x98]
          and spi_slave.got == [0x01, 0x23, 0x45, 0x67],
          f"rx={[hex(x) for x in rx_got[0]]} slave_got={[hex(x) for x in spi_slave.got]}")

    check("Core 1: I2C target write + ReSTART + 2-byte read",
          all(i2c_master.acks) and len(i2c_master.acks) == 3
          and [x & 0xFF for x in rx_got[1]] == [0x2A]
          and i2c_master.read_bytes == [0x5A, 0xC3],
          f"acks={i2c_master.acks} rx={[hex(x) for x in rx_got[1]]} read={[hex(x) for x in i2c_master.read_bytes]}")

    check("Core 2: 1-Wire reset + write 0xCC + read 0xA5",
          ow_dev.resets == 1 and len(rx_got[2]) == 3
          and (rx_got[2][0] & 1) == 0
          and ow_dev.got_bytes()[:1] == [0xCC]
          and (rx_got[2][2] & 0xFF) == 0xA5,
          f"resets={ow_dev.resets} rx={[hex(x) for x in rx_got[2]]} dev_got={[hex(x) for x in ow_dev.got_bytes()]}")

    check("Core 3: 256-word bank Page 0 <-> Page 1 crossing",
          core3_hit_page1 and rx_got[3] == [0x14, 0x24, 0x34, 0x44],
          f"hit_page1={core3_hit_page1} rx={[hex(x) for x in rx_got[3]]}")

    print("four_cores:", "all passed" if not fails else f"{fails} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())