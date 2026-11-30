"""SWD host (programs/swd.pga) against an ARM SW-DP target model.

Runs the cycle-accurate Polyglot model (tools/polyglot/sim.py).  SWCLK is
uio2 (driven by the core), SWDIO is uio3: a shared line with a pull-up,
driven by whichever side has it enabled.  The target model follows ADIv5
SW-DP timing:

  - it samples SWDIO on SWCLK rising edges while the host drives it;
  - it changes SWDIO right after a rising edge when it drives it;
  - request: start, APnDP, RnW, A[2:3], parity, stop (0), park (1);
  - one turnaround clock, ACK (3 bits, LSB first), then 32 data bits +
    even parity (read: target drives, then one turnaround clock; write: one
    turnaround clock, then the host drives);
  - after power-up the target ignores requests until a line reset (>= 50
    clocks with SWDIO high) and accepts only a DPIDR read first.

The host side (this file) builds requests, parity and line resets from
two primitives in the program: write n bits, read n bits.

Checks: line reset + DPIDR read returns 0x2BA01477 with good parity;
CTRL/STAT power-up handshake (write 0x50000000, read back 0xF0000000);
a write with bad parity sets WDATAERR (CTRL/STAT bit 7) and is ignored;
before any line reset the target does not answer (ACK reads 0b111).

    python3 test/proto/test_swd.py

SPDX-License-Identifier: Apache-2.0
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))

from polyglot.asm import load_file  # noqa: E402
from polyglot.run import Bus, load  # noqa: E402
from polyglot.sim import Cluster  # noqa: E402

CLK, DIO = 2, 3
DPIDR = 0x2BA01477
ACK_OK = 0b001


def parity(v):
    return bin(v).count("1") & 1


class SwDp:
    """A minimal ARM SW-DP (ADIv5), stepped once per system clock."""

    def __init__(self):
        self.prev_clk = 0
        self.prev_dio = 1
        self.ones = 0
        self.reset_seen = False
        self.dpidr_read = False
        self.state = "idle"
        self.bits = []
        self.drive = None          # None = released, else the bit driven
        self.out_bits = []
        self.req = None
        self.n = 0
        self.ctrl_stat = 0
        self.select = 0
        self.writes = []           # (addr, value) accepted
        self.no_response = 0

    def step(self, clk, dio):
        # Sample the value SWDIO had *before* this cycle: data that changes in
        # the same cycle as the rising edge violates setup and is not seen.
        rising = clk and not self.prev_clk
        self.prev_clk = clk
        dio, self.prev_dio = self.prev_dio, dio
        if not rising:
            return
        # line reset detector: >= 50 rising edges with SWDIO high
        self.ones = self.ones + 1 if dio else 0
        if self.ones >= 50:
            self.reset_seen = True
            self.dpidr_read = False
            self.state, self.drive, self.out_bits = "idle", None, []
            return
        if self.state == "idle":
            if dio == 1 and self.ones < 2:       # start bit (not inside a reset run)
                self.bits = [1]
                self.state = "req"
            return
        if self.state == "req":
            self.bits.append(dio)
            if len(self.bits) < 8:
                return
            start, apndp, rnw, a2, a3, par, stop, park = self.bits
            ok = (start == 1 and stop == 0 and park == 1 and
                  par == (apndp ^ rnw ^ a2 ^ a3))
            addr = (a3 << 3) | (a2 << 2)
            allowed = self.reset_seen and (self.dpidr_read or
                                           (apndp == 0 and rnw == 1 and addr == 0))
            if not ok or not allowed:
                self.no_response += 1
                self.state = "idle"            # protocol error: stay silent
                return
            self.req = (apndp, rnw, addr)
            self.state, self.n = "trn1", 0
            return
        if self.state == "trn1":               # turnaround clock ends here: drive ACK0
            ack = [ACK_OK & 1, (ACK_OK >> 1) & 1, (ACK_OK >> 2) & 1]
            apndp, rnw, addr = self.req
            if rnw:
                v = self.read_reg(apndp, addr)
                data = [(v >> i) & 1 for i in range(32)] + [parity(v)]
                self.out_bits = ack + data + [None]          # then release (trn)
            else:
                self.out_bits = ack + [None]
            self.drive = self.out_bits.pop(0)
            self.state = "drive"
            return
        if self.state == "drive":
            self.drive = self.out_bits.pop(0)
            if self.drive is None:
                self.state = "idle" if self.req[1] else "wdata"
                self.bits = []
            return
        if self.state == "wdata":
            self.bits.append(dio)
            if len(self.bits) == 33:
                v = sum(b << i for i, b in enumerate(self.bits[:32]))
                if self.bits[32] != parity(v):
                    self.ctrl_stat |= 1 << 7     # WDATAERR, write ignored
                else:
                    self.write_reg(self.req[0], self.req[2], v)
                self.state = "idle"

    def read_reg(self, apndp, addr):
        if apndp:
            return 0
        if addr == 0:
            self.dpidr_read = True
            return DPIDR
        if addr == 4:
            v = self.ctrl_stat
            v |= ((v >> 30) & 1) << 31 | ((v >> 28) & 1) << 29   # power-up ACKs follow REQs
            return v
        if addr == 8:
            return self.select
        return 0

    def write_reg(self, apndp, addr, v):
        self.writes.append((apndp, addr, v))
        if apndp:
            return
        if addr == 0:                            # ABORT: bit 3 WDERRCLR
            if v & 8:
                self.ctrl_stat &= ~(1 << 7)
        elif addr == 4:
            self.ctrl_stat = (self.ctrl_stat & (1 << 7)) | (v & 0x50000F00)
        elif addr == 8:
            self.select = v


class Host:
    """Builds the command stream for the program and decodes the replies."""

    def __init__(self):
        self.tx = []
        self.reads = []          # how to interpret each RX word, in order

    def write(self, n, v):
        assert 1 <= n <= 16
        self.tx += [n - 1, v & ((1 << n) - 1)]

    def read(self, n, tag):
        self.tx.append(0x20 | (n - 1))
        self.reads.append(tag)

    def line_reset(self):
        for _ in range(4):
            self.write(16, 0xFFFF)                # 64 clocks high
        self.write(8, 0)                          # idle

    def xfer(self, apndp, rnw, addr, wdata=None, bad_parity=False):
        a2, a3 = (addr >> 2) & 1, (addr >> 3) & 1
        req = 1 | apndp << 1 | rnw << 2 | a2 << 3 | a3 << 4 | (apndp ^ rnw ^ a2 ^ a3) << 5 | 1 << 7
        self.write(8, req)
        self.read(4, "ack")
        if rnw:
            self.read(16, "lo")
            self.read(16, "hi")
            self.read(1, "par")
        else:
            self.write(16, wdata & 0xFFFF)
            self.write(16, wdata >> 16)
            self.write(1, parity(wdata) ^ int(bad_parity))
        self.write(8, 0)                          # idle clocks


def run(host, target, max_cycles=400000):
    m = Cluster(aw=8)
    bus = Bus(m)
    load(bus, load_file(os.path.join(HERE, "..", "..", "programs", "swd.pga")), 0, 0)
    bus.cyc(1, 0, 0xA0, 1 | 1 << 4 | 1 << 8)
    q = list(host.tx)
    rx = []
    idle = 0
    for _ in range(max_cycles):
        clk = (m.pout >> CLK) & 1 if (m.poe >> CLK) & 1 else 0
        host_drives = (m.poe >> DIO) & 1
        if host_drives and target.drive is not None:
            raise AssertionError("SWDIO driven by both sides")
        if host_drives:
            dio = (m.pout >> DIO) & 1
        elif target.drive is not None:
            dio = target.drive
        else:
            dio = 1                                # pull-up
        target.step(clk, dio)
        bus.pins = clk << CLK | dio << DIO
        if q and not m.cores[0].tx.full:
            bus.cyc(1, 0, 0x80 + 5, q.pop(0))
        elif not m.cores[0].rx.empty:
            rx.append(bus.cyc(0, 1, 0x80 + 5) & 0xFFFF)
        else:
            bus.cyc()
        if not q and len(rx) == len(host.reads) and m.cores[0].tx.empty:
            idle += 1
            if idle > 2000:                         # let the last bits finish
                break
    return rx


def decode(host, rx):
    """Group RX words into transactions: list of (ack, value or None, parity_ok)."""
    out = []
    i = 0
    tags = host.reads
    while i < len(tags):
        assert tags[i] == "ack"
        if i + 3 >= len(rx) and tags[i + 1:i + 2] == ["lo"]:
            out.append((None, None, False))        # reply missing
            break
        ack = (rx[i] >> 1) & 7
        if i + 1 < len(tags) and tags[i + 1] == "lo":
            v = rx[i + 1] | rx[i + 2] << 16
            out.append((ack, v, (rx[i + 3] & 1) == parity(v)))
            i += 4
        else:
            out.append((ack, None, True))
            i += 1
    return out


def main():
    fails = 0

    def check(name, ok, detail=""):
        nonlocal fails
        print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))
        fails += 0 if ok else 1

    # 1. no line reset yet: the target ignores the request, ACK reads 0b111
    h, t = Host(), SwDp()
    h.write(8, 0)
    h.xfer(0, 1, 0)
    r = decode(h, run(h, t))
    check("no answer before line reset", r[0][0] == 0b111 and t.no_response == 1, f"{r}")

    # 2. line reset, DPIDR read
    h, t = Host(), SwDp()
    h.line_reset()
    h.xfer(0, 1, 0)
    r = decode(h, run(h, t))
    check("DPIDR read", r == [(ACK_OK, DPIDR, True)], f"{[(a, hex(v) if v else v, p) for a, v, p in r]}")

    # 3. power-up handshake: write CTRL/STAT, read it back with the ACK bits
    h, t = Host(), SwDp()
    h.line_reset()
    h.xfer(0, 1, 0)
    h.xfer(0, 0, 8, 0)                 # SELECT = 0
    h.xfer(0, 0, 4, 0x50000000)        # CSYSPWRUPREQ | CDBGPWRUPREQ
    h.xfer(0, 1, 4)
    r = decode(h, run(h, t))
    check("acks all OK", [a for a, _, _ in r] == [ACK_OK] * 4, f"{[a for a, _, _ in r]}")
    check("CTRL/STAT power-up", r[-1][1] == 0xF0000000 and r[-1][2],
          f"{hex(r[-1][1]) if r[-1][1] is not None else None}")
    check("target saw both writes", t.writes == [(0, 8, 0), (0, 4, 0x50000000)], f"{t.writes}")

    # 4. bad write parity: WDATAERR set, write ignored; ABORT clears it
    h, t = Host(), SwDp()
    h.line_reset()
    h.xfer(0, 1, 0)
    h.xfer(0, 0, 4, 0x50000000, bad_parity=True)
    h.xfer(0, 1, 4)
    h.xfer(0, 0, 0, 1 << 3)            # ABORT.WDERRCLR
    h.xfer(0, 1, 4)
    r = decode(h, run(h, t))
    check("bad parity -> WDATAERR, write dropped", r[2][1] == 1 << 7, f"{hex(r[2][1])}")
    check("ABORT clears WDATAERR", r[4][1] == 0, f"{hex(r[4][1])}")

    print("swd:", "all passed" if not fails else f"{fails} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
