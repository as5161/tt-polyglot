"""Protocol cases, part 2: reactive device models (CEC, PHY, EEPROM, SD card,
JTAG TAP, AM2302...) and the programs they check.  Shared helpers come from
cases.py.

SPDX-License-Identifier: Apache-2.0
"""
from cases import *  # noqa: F401,F403


# ------------------------------------------------------------------ reactive device models --
class Edges:
    """Watches the master's pins in the model; calls on_edge(pin, level, t)
    whenever a watched output changes.  Idempotent for repeated or
    look-ahead stim() calls: it reacts only to changes of the model state."""

    def __init__(self, b, pins):
        self.b, self.pins = b, [pin_n(p) for p in pins]
        self.last = None

    def levels(self):
        m = self.b.m
        out = []
        for p in self.pins:
            if p >= 8:
                out.append((m.pout >> p) & 1)
            else:
                out.append((m.pout >> p) & 1 if (m.poe >> p) & 1 else 1)
        return out

    def poll(self, t, on_edge):
        cur = self.levels()
        if self.last is not None:
            for p, a, c in zip(self.pins, self.last, cur):
                if a != c:
                    on_edge(p, c, t, cur)
        self.last = cur
        return cur


def pin_n(p):
    from polyglot.bench import pin
    return pin(p)


# ------------------------------------------------------------------ LIN RX --
def lin_pid(i):
    p0 = (i ^ i >> 1 ^ i >> 2 ^ i >> 4) & 1
    p1 = ~(i >> 1 ^ i >> 3 ^ i >> 4 ^ i >> 5) & 1
    return i | p0 << 6 | p1 << 7


def lin_csum(bs):
    s = 0
    for x in bs:
        s += x
        s = (s & 0xFF) + (s >> 8)
    return ~s & 0xFF


@case("lin_rx", P + "lin_rx.pga", "sigrok:lin on the line + model", "LIN responder: break detection, sync, PID, data")
def _(patch):
    b = Bench(nets=[("uo1", "ui0")])
    b.load(0, P + "lin_tx.pga")
    b.load(1, P + "lin_rx.pga", patch=patch)
    pid = lin_pid(0x23)
    data = [0x12, 0xA5, 0x00, 0xFF]
    cs = lin_csum([pid] + data)
    b.push(0, 0x100 | pid, *data, cs, 0x100 | lin_pid(0x10))
    b.run(int(0.012 * 60e6), record=["uo1"])
    a = ann(b, [("L", "uo1")], "uart:rx=L:baudrate=19200,lin", "lin")
    got = [w & 0x1FF for w in b.rx[1]]
    want = [0x100, 0x55, pid] + data + [cs, 0x100, 0x55, lin_pid(0x10)]
    ok, msg = same(hexs(got), hexs(want), "words")
    return ok and any("Checksum" in x or "checksum" in x for x in a), msg


# ------------------------------------------------------------------ CEC --
class CecFollower:
    """Acknowledges every block: holds the line low for 1.5 ms from the
    falling edge of each block's 10th bit (the ACK bit)."""

    def __init__(self, b):
        self.e = Edges(b, ["uio0"])
        self.n = 0
        self.fall = 0
        self.hold_until = -1

    def __call__(self, t):
        def edge(p, lvl, t0, cur):
            if lvl == 0:
                self.fall = t0
                self.n += 1
                if self.n % 10 == 0:
                    self.hold_until = t0 + int(1.5e-3 * 60e6)
            elif t0 - self.fall > int(3.0e-3 * 60e6):
                self.n = 0                   # that was the start bit
        self.e.poll(t, edge)
        return {0: 0 if t < self.hold_until else 1}


@case("cec_tx", P + "cec_tx.pga", "sigrok:cec + follower model", "HDMI-CEC initiator with ACK sampling")
def _(patch):
    b = Bench(nets=[("uio0",)])
    b.stim = CecFollower(b)
    b.load(0, P + "cec_tx.pga", patch=patch)
    msg = [0x40, 0x04]                       # Playback 1 -> TV: <Image View On>
    words = [1 << 9 | msg[0] << 1 | 0, msg[1] << 1 | 1]
    b.push(0, *words)
    b.run(int(0.065 * 60e6), record=["uio0"])
    a = ann(b, [("C", "uio0")], "cec:cec=C", "cec")
    acks = [w & 1 for w in b.rx[0]]
    txt = " | ".join(a)
    ok = acks == [0, 0] and "IMAGE_VIEW_ON | R: ACK" in txt
    return ok, f"acks {acks}, sigrok: {[x for x in a if 'OPC' in x]}"


# ------------------------------------------------------------------ MDIO --
class Phy:
    """Clause 22 PHY: answers reads, stores writes (registers at one PHYAD)."""

    def __init__(self, b, phyad, regs):
        self.e = Edges(b, ["uio0", "uio1"])
        self.phyad, self.regs = phyad, dict(regs)
        self.ones = 0
        self.bits = None          # header bits being collected
        self.drive = []           # bits to drive, one per rising edge
        self.out = 1
        self.prev, self.t_chg = 1, 0         # clock-to-out: 50 ns after the edge
        self.wr = None

    def __call__(self, t):
        def edge(p, lvl, t0, cur):
            if p != pin_n("uio0") or lvl != 1:
                return
            line = cur[1] & self.out
            self.prev, self.t_chg = self.out, t0 + 3
            if self.drive:                       # reading: next bit after this edge
                self.out = self.drive.pop(0)
                return
            self.out = 1
            if self.wr is not None:
                self.wr.append(line)
                if len(self.wr) == 18:
                    reg, v = self.wr_reg, 0
                    for x in self.wr[2:]:
                        v = v << 1 | x
                    self.regs[reg] = v
                    self.wr = None
                return
            if self.bits is None:
                if line:
                    self.ones += 1
                elif self.ones >= 32:
                    self.bits = [0]
                else:
                    self.ones = 0
                return
            self.bits.append(line)
            if len(self.bits) == 14:
                h = 0
                for x in self.bits:
                    h = h << 1 | x
                op, phy, reg = h >> 10 & 3, h >> 5 & 31, h & 31
                self.bits, self.ones = None, 0
                if phy != self.phyad:
                    return
                if op == 2:
                    v = self.regs.get(reg, 0xFFFF)
                    self.drive = [0] + [(v >> (15 - i)) & 1 for i in range(16)] + [1]
                    self.out = 1                 # TA bit 1: Z
                elif op == 1:
                    self.wr, self.wr_reg = [], reg
        self.e.poll(t, edge)
        return {pin_n("uio1"): self.out if t >= self.t_chg else self.prev}


def mdio_hdr(read, phy, reg):
    return (1 << 15 if read else 0) | 1 << 12 | (2 if read else 1) << 10 | phy << 5 | reg


@case("mdio_master", P + "mdio_master.pga", "sigrok:mdio + PHY model", "Clause 22 MDIO read/write")
def _(patch):
    b = Bench(nets=[("uio1",)])
    phy = Phy(b, 1, {2: 0x0022, 3: 0x1622})
    b.stim = phy
    b.load(0, P + "mdio_master.pga", patch=patch)
    b.push(0, mdio_hdr(1, 1, 2), mdio_hdr(0, 1, 0), 0x1200, mdio_hdr(1, 1, 0), mdio_hdr(1, 1, 3))
    b.run(30000, record=["uio0", "uio1"])
    a = ann(b, [("C", "uio0"), ("D", "uio1")], "mdio:mdc=C:mdio=D", "mdio=decode")
    ok, msg = same(hexs([w & 0xFFFF for w in b.rx[0]]), hexs([0x0022, 0x1200, 0x1622]), "words")
    sig = [x.split()[1] for x in a]
    ok2 = sig == ["0022", "1200", "1200", "1622"]
    return ok and ok2 and phy.regs[0] == 0x1200, msg + f"; sigrok {sig}"


class Lagged:
    """An output that changes `lag` cycles after it is set (clock-to-out)."""

    def __init__(self, v=1, lag=3):
        self.v = self.prev = v
        self.t = 0
        self.lag = lag

    def set(self, v, t):
        self.prev, self.v, self.t = self.at(t), v, t + self.lag

    def at(self, t):
        return self.v if t >= self.t else self.prev


# ------------------------------------------------------------------ Microwire --
class Eeprom93C46:
    """93C46 (64 x 16): READ, WRITE, ERASE, EWEN, EWDS; tWP self-timed cycle."""

    def __init__(self, b, twp_us=500):
        self.e = Edges(b, ["uio0", "uio1", "uio2"])
        self.mem = [0xFFFF] * 64
        self.we = False
        self.do = Lagged(1)
        self.bits = []
        self.rd = None
        self.wdata = None
        self.busy_until = 0
        self.pend = None
        self.status = False
        self.twp = int(twp_us * 60)

    def __call__(self, t):
        def edge(p, lvl, t0, cur):
            sk, cs, di = cur
            if p == pin_n("uio1"):
                self.status = False
                if lvl == 0:                       # CS low: commit a write/erase
                    if self.busy_until and t0 >= self.busy_until:
                        self.busy_until = 0
                    if self.pend is not None and self.we:
                        a, v = self.pend
                        self.mem[a] = v
                        self.busy_until = t0 + self.twp
                    self.pend, self.bits, self.rd, self.wdata = None, [], None, None
                    self.do.set(1, t0)
                elif self.busy_until:              # CS high: status check
                    self.status = True
                return
            if p != pin_n("uio0") or lvl != 1 or not cs:
                return
            if self.busy_until and t0 < self.busy_until:
                return
            if self.rd is not None:                # READ: next data bit
                self.do.set(self.rd.pop(0) if self.rd else 1, t0)
                return
            if self.wdata is not None:
                self.wdata.append(di)
                if len(self.wdata) == 16:
                    self.pend = (self.waddr, int("".join(map(str, self.wdata)), 2))
                return
            if not self.bits and not di:
                return                             # waiting for the start bit
            self.bits.append(di)
            if len(self.bits) == 9:
                op = self.bits[1] << 1 | self.bits[2]
                addr = int("".join(map(str, self.bits[3:])), 2)
                if op == 2:
                    v = self.mem[addr]
                    self.rd = [(v >> (15 - i)) & 1 for i in range(16)]
                    self.do.set(0, t0)             # dummy 0
                elif op == 1:
                    self.wdata, self.waddr = [], addr
                elif op == 3:
                    self.pend = (addr, 0xFFFF)
                elif addr >> 4 == 3:
                    self.we = True
                elif addr >> 4 == 0:
                    self.we = False
        self.e.poll(t, edge)
        if self.status:                            # tSV = 3 cycles after CS rises
            return {pin_n("uio3"): 0 if t < self.busy_until else 1}
        return {pin_n("uio3"): self.do.at(t)}


def mw(op, addr, read=0, data=0, busy=0):
    return ((1 << 8 | op << 6 | addr) << 7) | read << 6 | data << 5 | busy << 4


@case("microwire_master", P + "microwire_master.pga", "sigrok:microwire,eeprom93xx + 93C46 model",
      "Microwire 93C46: EWEN, WRITE with ready polling, READ")
def _(patch):
    b = Bench()
    ee = Eeprom93C46(b)
    b.stim = ee
    b.load(0, P + "microwire_master.pga", patch=patch)
    b.push(0, mw(0, 0x30), mw(1, 5, data=1, busy=1), 0xBEEF, mw(1, 6, data=1, busy=1), 0x1234,
           mw(2, 5, read=1), mw(2, 6, read=1), mw(3, 5, busy=1), mw(2, 5, read=1))
    b.run(int(0.0030 * 60e6), record=["uio1", "uio0", "uio2", "uio3"])
    a = ann(b, [("CS", "uio1"), ("SK", "uio0"), ("SI", "uio2"), ("SO", "uio3")],
            "microwire:cs=CS:sk=SK:si=SI:so=SO,eeprom93xx:addresssize=6:wordsize=16", "eeprom93xx")
    got = [w & 0xFFFF for w in b.rx[0]]
    ok, msg = same(hexs(got), hexs([0xBEEF, 0x1234, 0xFFFF]), "words")
    clean = not any("Not enough" in x for x in a) and a.count("Read word") == 3
    return ok and clean and ee.mem[6] == 0x1234 and ee.mem[5] == 0xFFFF, msg + f"; sigrok {len(a)} lines"


# ------------------------------------------------------------------ SD card (SPI mode) --
def crc7(bs):
    c = 0
    for x in bs:
        for i in range(7, -1, -1):
            fb = ((c >> 6) ^ (x >> i)) & 1
            c = (c << 1) & 0x7F
            if fb:
                c ^= 0x09
    return c


class SdCardSpi:
    """SPI-mode SD card: checks every command's CRC7, answers CMD0/8/55/41/58
    after NCR filler bytes; a CRC error answers R1 = 0x09."""

    def __init__(self, b, ncr=2):
        self.e = Edges(b, ["uio0", "uio1", "uio2"])
        self.ncr = ncr
        self.miso = Lagged(1)
        self.k = 0                    # rising edges since CS fell
        self.cur = 0
        self.frame = []
        self.out = {}                 # byte index -> byte to send
        self.log = []
        self.acmd = False

    def reply(self, f):
        cmd, arg = f[0] & 0x3F, int.from_bytes(bytes(f[1:5]), "big")
        ok = crc7(f[:5]) == f[5] >> 1 and f[5] & 1
        self.log.append((cmd, arg, bool(ok)))
        if not ok:
            return [0x09]
        a, self.acmd = self.acmd, False
        if cmd == 0:
            return [0x01]
        if cmd == 8:
            return [0x01, 0x00, 0x00, 0x01, arg & 0xFF]
        if cmd == 55:
            self.acmd = True
            return [0x01]
        if cmd == 41 and a:
            return [0x00]
        if cmd == 58:
            return [0x00, 0xC0, 0xFF, 0x80, 0x00]
        return [0x05]                  # illegal command

    def bit(self, k):
        return (self.out.get(k // 8, 0xFF) >> (7 - k % 8)) & 1

    def __call__(self, t):
        def edge(p, lvl, t0, cur):
            sck, cs, mosi = cur
            if p == pin_n("uio1"):
                self.k, self.cur, self.frame, self.out = 0, 0, [], {}
                self.miso.set(1 if lvl else self.bit(0), t0)
                return
            if p != pin_n("uio0") or cs:
                return
            if lvl:                                    # rising: sample MOSI
                self.cur = (self.cur << 1 | mosi) & 0xFF
                self.k += 1
                if self.k % 8 == 0:
                    byte, j = self.cur, self.k // 8 - 1
                    if self.frame or (byte & 0xC0) == 0x40:
                        self.frame.append(byte)
                        if len(self.frame) == 6:
                            for i, r in enumerate(self.reply(self.frame)):
                                self.out[j + 1 + self.ncr + i] = r
                            self.frame = []
            else:                                      # falling: next MISO bit
                self.miso.set(self.bit(self.k), t0)
        self.e.poll(t, edge)
        return {pin_n("uio3"): self.miso.at(t)}


def sd_cmd(cmd, arg, n):
    return [(0x40 | cmd) << 8 | arg >> 24, arg >> 8 & 0xFFFF, (arg & 0xFF) << 8 | n]


@case("sdcard_spi_cmd", P + "sdcard_spi_cmd.pga", "sigrok:spi,sdcard_spi + card model (checks CRC7)",
      "SD card SPI-mode command engine, CRC7 in the CRC unit")
def _(patch):
    b = Bench()
    card = SdCardSpi(b)
    b.stim = card
    b.load(0, P + "sdcard_spi_cmd.pga", patch=patch)
    for c in (sd_cmd(0, 0, 0), sd_cmd(8, 0x1AA, 4), sd_cmd(55, 0, 0), sd_cmd(41, 0x40000000, 0),
              sd_cmd(58, 0, 4)):
        b.push(0, *c)
    b.run(int(0.006 * 60e6), record=["uio0", "uio1", "uio2", "uio3"])
    a = ann(b, [("CLK", "uio0"), ("CS", "uio1"), ("MOSI", "uio2"), ("MISO", "uio3")],
            "spi:clk=CLK:cs=CS:mosi=MOSI:miso=MISO,sdcard_spi", "sdcard_spi")
    got = [w & 0xFF for w in b.rx[0]]
    want = [0x01, 0x01, 0x00, 0x00, 0x01, 0xAA, 0x01, 0x00, 0x00, 0xC0, 0xFF, 0x80, 0x00]
    ok, msg = same(hexs(got), hexs(want), "R1/R7/R3")
    crc_ok = [x[2] for x in card.log] == [True] * 5
    tr = list(b.trace)
    sck, cs, mosi = [x & 1 for x in tr], [(x >> 1) & 1 for x in tr], [(x >> 2) & 1 for x in tr]
    st = next(i for i in range(len(tr)) if cs[i] and not sck[i])
    first_low = next(i for i in range(st, len(tr)) if not cs[i])
    pw = sum(1 for i in range(st + 1, first_low) if sck[i] and not sck[i - 1])
    idle_bad = sum(1 for i in range(st + 1, len(tr)) if cs[i] and sck[i] and not sck[i - 1] and not mosi[i])
    ok = ok and pw >= 74 and idle_bad == 0
    ok = ok and [x for x in a if x.startswith("R1:")] == ["R1: 0x01"] * 3 + ["R1: 0x00"] * 2
    return ok and crc_ok and any("CMD0" in x for x in a), msg + f"; card CRC7 ok {crc_ok}; sigrok {[x for x in a if x.startswith('CMD') or x.startswith('ACMD')][:5]}"


# ------------------------------------------------------------------ MAX7219 / TLC5620 --
@case("max7219", P + "max7219.pga", "sigrok:spi,max7219", "MAX7219 LED driver register writes")
def _(patch):
    b = Bench()
    b.load(0, P + "max7219.pga", patch=patch)
    words = [0x0C01, 0x0B07, 0x09FF, 0x0A08, 0x0101, 0x0202, 0x0303, 0x0404]
    b.push(0, *words)
    b.run(4000, record=["uio0", "uio1", "uio2"])
    a = ann(b, [("CLK", "uio0"), ("CS", "uio1"), ("DIN", "uio2")],
            "spi:clk=CLK:cs=CS:mosi=DIN:cs_polarity=active-low,max7219", "max7219")
    want = ["Shutdown: off", "Scan limit: 8", "Decode: 0b11111111", "Intensity: 8",
            "Digit 1: 01", "Digit 2: 02", "Digit 3: 03", "Digit 4: 04"]
    fr = spi_frame_check(b.trace, 0, 16, len(words), per_word=True)
    ok, msg = same(a, want, "sigrok")
    return ok and not fr, msg + f" {fr}"


@case("tlc5620", P + "tlc5620.pga", "sigrok:tlc5620", "TLC5620 quad DAC")
def _(patch):
    b = Bench()
    b.load(0, P + "tlc5620.pga", patch=patch)
    words = [0 << 9 | 0 << 8 | 0x80, 1 << 9 | 1 << 8 | 0xFF, 2 << 9 | 0x10, 3 << 9 | 1 << 8 | 0x01]
    b.push(0, *words)
    b.run(6000, record=["uio0", "uio2", "uio1", "uio3"])
    a = ann(b, [("CLK", "uio0"), ("DATA", "uio2"), ("LOAD", "uio1"), ("LDAC", "uio3")],
            "tlc5620:clk=CLK:data=DATA:load=LOAD:ldac=LDAC", "tlc5620")
    sel = [x.split(": ")[1] for x in a if x.startswith("DAC select")]
    vals = [int(x.split(": ")[1]) for x in a if x.startswith("DAC value")]
    gains = [x.split(": ")[1] for x in a if x.startswith("Gain")]
    ok = sel == ["DACA", "DACB", "DACC", "DACD"] and vals == [0x80, 0xFF, 0x10, 0x01] and \
        gains == ["x1", "x2", "x1", "x2"]
    k = [x & 1 for x in b.trace]
    ld = [(x >> 2) & 1 for x in b.trace]
    ldac = [(x >> 3) & 1 for x in b.trace]
    lf = [i for i in range(1, len(ld)) if ld[i - 1] and not ld[i]]
    st = next(i for i in range(len(k)) if not ldac[i])          # pins driven from here
    per = [sum(1 for i in range(a + 1, z) if k[i - 1] and not k[i]) for a, z in zip([st] + lf, lf)]
    ok = ok and per == [11] * 4 and not any(ldac[st:]) and not any(k[i] for i in range(st, len(k)) if not ld[i])
    return ok, f"sigrok {list(zip(sel, gains, vals))}, CLK falls per LOAD {per}"



# ------------------------------------------------------------------ ARINC 429 --
def arinc_decode(trace):
    """Independent ARINC 429 bipolar-RZ decoder: (words, bit periods, gaps, half widths)."""
    hi = [x & 1 for x in trace]
    lo = [x >> 1 & 1 for x in trace]
    bits, starts, widths = [], [], []
    i = 1
    while i < len(trace):
        if (hi[i] or lo[i]) and not (hi[i - 1] or lo[i - 1]):
            j = i
            while j < len(trace) and (hi[j] or lo[j]):
                j += 1
            bits.append(1 if hi[i] else 0)
            starts.append(i)
            widths.append(j - i)
            i = j
        else:
            i += 1
    words, periods, gaps = [], [], []
    k = 0
    while k + 32 <= len(bits):
        st = starts[k:k + 32]
        periods += [st[n + 1] - st[n] for n in range(31)]
        if k + 32 < len(starts):
            gaps.append(starts[k + 32] - st[31])
        w = sum(bt << n for n, bt in enumerate(bits[k:k + 32]))
        words.append(w)
        k += 32
    return words, set(periods), gaps, set(widths)


@case("arinc429_tx", P + "arinc429_tx.pga", "model (independent bipolar-RZ decoder)", "ARINC 429 100 kbit/s, parity in the CRC unit")
def _(patch):
    b = Bench()
    b.load(0, P + "arinc429_tx.pga", patch=patch)
    words = [0x0000_00A1, 0x6123_4502, 0x7FFF_FF03, 0x0000_0004]  # bits 1-31 (bit 32 = parity, computed)
    for w in words:
        b.push(0, w & 0xFFFF, w >> 16 & 0x7FFF)
    b.run(int(4 * 40e-5 * 60e6), record=["uo0", "uo1"])
    got, per, gaps, widths = arinc_decode(b.trace)
    want = []
    for w in words:
        w &= 0x7FFFFFFF
        want.append(w | (0 if bin(w).count("1") % 2 else 1) << 31)
    ok = got == want and per == {600} and widths == {300} and all(g >= 36 * 75 for g in gaps)
    return ok, f"words {[hex(x) for x in got]}, bit {per} clk, half {widths}, gap {gaps}"


# ------------------------------------------------------------------ AX.25 / HDLC --
def crc_x25(data):
    c = 0xFFFF
    for x in data:
        c ^= x
        for _ in range(8):
            c = (c >> 1) ^ 0x8408 if c & 1 else c >> 1
    return c ^ 0xFFFF


def ax25_addr(call, ssid, last):
    call = call.ljust(6)
    return [ord(ch) << 1 for ch in call] + [0x60 | ssid << 1 | (1 if last else 0)]


def hdlc_decode(trace, bit_clk):
    """Independent NRZI + HDLC decoder.  Returns (frames with good FCS,
    set of edge intervals in bit times, any interval not a whole bit)."""
    v = [x & 1 for x in trace]
    edges = [i for i in range(1, len(v)) if v[i] != v[i - 1]]
    ivs = [b - a for a, b in zip(edges, edges[1:])]
    bad = [x for x in ivs if x % bit_clk]
    bits = []
    for k in ivs:
        bits += [0] + [1] * (k // bit_clk - 1)
    if edges:                                   # the last edge, then the idle line
        bits += [0] + [1] * ((len(v) - edges[-1]) // bit_clk)
    s = "".join(map(str, bits))
    frames = []
    for chunk in s.split("01111110"):
        if len(chunk) < 32:
            continue
        out, ones = [], 0
        for c in chunk:
            if ones == 5:
                ones = 0
                if c == "0":
                    continue                     # stuffed zero
                out = [0]                        # six ones and no flag: abort or idle line
                break
            out.append(int(c))
            ones = ones + 1 if c == "1" else 0
        if len(out) % 8:
            continue
        by = [sum(out[i + k] << k for k in range(8)) for i in range(0, len(out), 8)]
        if len(by) > 2 and crc_x25(by[:-2]) == by[-2] | by[-1] << 8:
            frames.append(by[:-2])
    return frames, sorted({x // bit_clk for x in ivs}), bad


@case("ax25_hdlc_tx", P + "ax25_hdlc_tx.pga", "model (independent NRZI/HDLC decoder, CRC-16/X.25)",
      "AX.25 HDLC: NRZI + zero insertion + FCS in hardware")
def _(patch):
    hdr = ax25_addr("APRS", 0, False) + ax25_addr("N0CALL", 7, True) + [0x03, 0xF0]
    f1 = hdr + list(b"Polyglot \xff\xff\x7e \xf8\x1f\xf8\xf8\x00 test")      # zeros stuffed inside and between bytes
    f2 = hdr + list(b"stuff before the flag")
    for x in range(256):                        # FCS ending in five 1s: stuffed 0 before the flag
        if crc_x25(f2 + [x]) & 0xF800 == 0xF800:
            f2.append(x)
            break
    b2 = Bench()
    b2.load(0, P + "ax25_hdlc_tx.pga", patch=patch)
    b2.push(0, 2 << 1 | 1)                      # TXDELAY: 3 flags
    for f in (f1, f2):
        b2.push(0, (len(f) - 1) << 1)
        for x in f:
            bits = 0
            while len(b2.q[0]) >= 4:
                b2.run(50000, record=["uo0"])
                bits += 1
                if bits > 100:
                    return False, "takes no more bytes"
            b2.push(0, x)
    nbits = 3 * 8 + sum(8 * (len(f) + 6) for f in (f1, f2)) + 40
    b2.run(nbits * 50000, record=["uo0"])
    frames, runs, bad = hdlc_decode(b2.trace, 50000)
    ok = frames == [f1, f2] and not bad and max(runs) == 7      # a flag: 0 + six 1s
    return ok, f"{len(frames)} frames with good FCS, NRZI runs {runs} bits, off-grid edges {len(bad)}"


# ------------------------------------------------------------------ AM2302 --
class Am2302:
    """Sensor: after the host releases a >= 800 us start pulse, answers
    20-40 us later with 80 us low, 80 us high, 40 bits, 50 us end low."""

    def __init__(self, b, rh, temp):
        self.e = Edges(b, ["uio4"])
        self.fall = None
        self.wave = None                     # (t0, [(level, dur_us)...]) after the start
        hi, lo = rh & 0xFFFF, temp & 0xFFFF
        by = [hi >> 8, hi & 0xFF, lo >> 8, lo & 0xFF]
        by.append(sum(by) & 0xFF)
        self.bytes = by
        seq = [(1, 30), (0, 80), (1, 80)]
        for x in by:
            for i in range(7, -1, -1):
                seq += [(0, 50), (1, 70 if x >> i & 1 else 27)]
        seq += [(0, 50)]
        self.seq = seq
        self.starts = []

    def __call__(self, t):
        def edge(p, lvl, t0, cur):
            if lvl == 0:
                self.fall = t0
            elif self.fall is not None and t0 - self.fall >= 800 * 60:
                self.wave, acc = [], t0
                for lv, us in self.seq:
                    self.wave.append((acc, lv))
                    acc += us * 60
                self.wave.append((acc, 1))
                self.starts.append(t0)
        self.e.poll(t, edge)
        if not self.wave or t < self.wave[0][0]:
            return {pin_n("uio4"): 1}
        lv = 1
        for t0, l in self.wave:
            if t0 > t:
                break
            lv = l
        return {pin_n("uio4"): lv}


@case("am2302_rx", P + "am2302_rx.pga", "sigrok:am230x + sensor model", "AM2302/DHT22 reader")
def _(patch):
    b = Bench(nets=[("uio4",)])
    sens = Am2302(b, 652, 0x8000 | 101)         # 65.2 %RH, -10.1 C
    b.stim = sens
    b.load(0, P + "am2302_rx.pga", patch=patch)
    b.push(0, 1)
    b.run(int(0.008 * 60e6), record=["uio4"])
    a = ann(b, [("SDA", "uio4")], "am230x:sda=SDA", "am230x")
    got = [w & 0xFFFF for w in b.rx[0]]
    ok, msg = same(hexs(got), hexs([652, 0x8000 | 101, sens.bytes[4]]), "words")
    return ok and any("65.2" in x for x in a) and any("-10.1" in x for x in a), \
        msg + f"; sigrok {[x for x in a if '%' in x or 'C' in x][:2]}"


# ------------------------------------------------------------------ JTAG --
class Tap:
    """IEEE 1149.1 TAP: IR 4 bits (IDCODE = 0xE, BYPASS = 0xF), IDCODE DR."""
    NEXT = {"TLR": ("RTI", "TLR"), "RTI": ("RTI", "SDR"), "SDR": ("CDR", "SIR"),
            "CDR": ("SHDR", "E1DR"), "SHDR": ("SHDR", "E1DR"), "E1DR": ("PDR", "UDR"),
            "PDR": ("PDR", "E2DR"), "E2DR": ("SHDR", "UDR"), "UDR": ("RTI", "SDR"),
            "SIR": ("CIR", "TLR"), "CIR": ("SHIR", "E1IR"), "SHIR": ("SHIR", "E1IR"),
            "E1IR": ("PIR", "UIR"), "PIR": ("PIR", "E2IR"), "E2IR": ("SHIR", "UIR"),
            "UIR": ("RTI", "SDR")}

    def __init__(self, b, idcode):
        self.e = Edges(b, ["uio0", "uio1", "uio2"])
        self.st, self.ir, self.idcode = "TLR", 0xE, idcode
        self.sh = 0
        self.n = 0
        self.tdo = Lagged(1)
        self.irs = []

    def __call__(self, t):
        def edge(p, lvl, t0, cur):
            if p != pin_n("uio0"):
                return
            tck, tms, tdi = cur
            if lvl:                                  # rising: shift, then move
                if self.st == "SHDR":
                    w = 32 if self.ir == 0xE else 1
                    self.sh = (self.sh >> 1) | tdi << (w - 1)
                elif self.st == "SHIR":
                    self.sh = (self.sh >> 1) | tdi << 3
                nxt = self.NEXT[self.st][tms]
                if nxt == "CDR":
                    self.sh = self.idcode if self.ir == 0xE else 0
                elif nxt == "CIR":
                    self.sh = 0b0001
                elif self.st == "E1IR" or (self.st == "SHIR" and nxt == "E1IR"):
                    pass
                if nxt == "UIR":
                    self.ir = self.sh & 0xF
                    self.irs.append(self.ir)
                if nxt == "TLR":
                    self.ir = 0xE
                self.st = nxt
            else:                                    # falling: TDO
                self.tdo.set(self.sh & 1 if self.st in ("SHDR", "SHIR") else 1, t0)
        self.e.poll(t, edge)
        return {pin_n("uio3"): self.tdo.at(t)}


@case("jtag_master", P + "jtag_master.pga", "sigrok:jtag + TAP model", "JTAG: reset, IR/DR scans, IDCODE, BYPASS")
def _(patch):
    b = Bench()
    tap = Tap(b, 0x4BA00477)
    b.stim = tap
    b.load(0, P + "jtag_master.pga", patch=patch)
    b.push(0, 0x0000,                     # reset (IDCODE selected)
           0x8000 | 31, 0, 0,             # DR 32: IDCODE
           0x4000 | 3, 0xF,               # IR <- BYPASS
           0x8000 | 8, 0xA5)              # DR 9 through BYPASS: TDO = TDI delayed one bit
    b.run(20000, record=["uio2", "uio3", "uio0", "uio1"])
    a = ann(b, [("TDI", "uio2"), ("TDO", "uio3"), ("TCK", "uio0"), ("TMS", "uio1")],
            "jtag:tdi=TDI:tdo=TDO:tck=TCK:tms=TMS", "jtag=bitstring-tdo")
    got = [w & 0xFFFF for w in b.rx[0]]
    want = [0x0477, 0x4BA0, 0x0000, 0b0001, 0xA5 << 1 & 0x1FF]   # IR capture = 0001 (1149.1)
    ok, msg = same(hexs(got), hexs(want), "TDO words")
    return ok and tap.irs == [0xF] and tap.st == "RTI", msg + f"; IR writes {tap.irs}; sigrok {a[:3]}"


# ------------------------------------------------------------------ 7-segment mux --
SEG = {0: 0x3F, 1: 0x06, 2: 0x5B, 3: 0x4F, 4: 0x66, 5: 0x6D, 6: 0x7D, 7: 0x07, 8: 0x7F, 9: 0x6F}


class Watch:
    """Records (t, value) whenever the watched output pins change."""

    def __init__(self, b, pins):
        self.e = Edges(b, pins)
        self.log = []

    def __call__(self, t):
        self.e.poll(t, lambda p, l, t0, cur: (self.log.append((t0, tuple(cur)))
                                              if not self.log or self.log[-1][0] != t0
                                              else self.log.__setitem__(-1, (t0, tuple(cur)))))
        return {}


@case("seven_seg_mux", P + "seven_seg_mux.pga", "sigrok:seven_segment + model (ghosting check)",
      "4-digit multiplexed 7-segment display")
def _(patch):
    b = Bench()
    w = Watch(b, [f"uio{i}" for i in range(8)] + [f"uo{i}" for i in range(4)])
    b.stim = w
    b.load(0, P + "seven_seg_mux.pga", patch=patch)
    b.push(0, SEG[2] << 8 | SEG[1], SEG[4] << 8 | SEG[3])
    b.run(int(0.012 * 60e6), record=[f"uio{i}" for i in range(7)])
    a = ann(b, [(c, f"uio{i}") for i, c in enumerate("ABCDEFG")],
            "seven_segment:a=A:b=B:c=C:d=D:e=E:f=F:g=G", "seven_segment")
    if b.trace[0] & 0x7F == 0x7F:                 # the pull-ups on the bus before the core drives it
        a = a[1:]
    shown, ghost = [], 0
    for (t0, cur), nxt in zip(w.log, w.log[1:] + [(b.t, None)]):
        seg = sum(v << i for i, v in enumerate(cur[:8]))
        en = [i for i in range(4) if not cur[8 + i]]
        if len(en) > 1:
            ghost += 1
        if len(en) == 1:
            shown.append((en[0], seg, round((nxt[0] - t0) / 60)))
    want = {0: SEG[1], 1: SEG[2], 2: SEG[3], 3: SEG[4]}
    dig = "".join(x for x in a if x.strip())[:8]
    ons = {us for d, _, us in shown[1:-1]}
    ok = all(want[d] == s for d, s, _ in shown) and ghost == 0 and \
        {d for d, _, _ in shown} == {0, 1, 2, 3} and dig == "12341234" and ons == {1000}
    return ok, f"digits {dig}, on-times {sorted(ons)} us, ghosting {ghost}"


# ------------------------------------------------------------------ quadrature --
@case("quadrature_tx", P + "quadrature_tx.pga", "sigrok:graycode + quadrature_rx loopback", "Quadrature encoder emulator")
def _(patch):
    b = Bench(nets=[("uo0", "ui0"), ("uo1", "ui1")])
    b.load(0, P + "quadrature_tx.pga", patch=patch)
    b.load(1, P + "quadrature_rx.pga")
    b.push(0, 10, 0x8000 | 4)                   # +10, -4
    b.run(15 * 6000, record=["uo0", "uo1"])
    b.push(1, 0)                                 # read the position
    b.run(2000, record=["uo0", "uo1"])
    a = ann(b, [("A", "uo0"), ("B", "uo1")], "graycode:d0=A:d1=B", "graycode=phase")
    pos = [w & 0xFFFF for w in b.rx[1]]
    want = [str(p % 4) for p in list(range(11)) + list(range(9, 5, -1))]
    v = list(b.trace)
    steps = [i for i in range(1, len(v)) if v[i] != v[i - 1]]
    dt = {y - x for x, y in zip(steps[0:9], steps[1:10])}
    return pos == [6] and len(a) >= len(want) - 1 and a == want[:len(a)] and dt == {6000}, \
        f"quadrature_rx position {pos}, sigrok phases {''.join(a)}, step {dt} clk"


@case("quadrature_rx", P + "quadrature_rx.pga", "model (independent quadrature stimulus)", "4x quadrature decoder (jump table)")
def _(patch):
    seq = [0, 1, 3, 2]                          # B A states, forward
    moves = [+1] * 37 + [-1] * 50 + [+1] * 5    # net -8
    t, st, ev = 300, 0, []
    for k, m in enumerate(moves):
        st = (st + m) % 4
        ev.append((t, seq[st]))
        t += 61 + (t % 7)                       # ~1 us steps, irregular
        if k + 1 in (20, 37, 60) and Bench.HOST > 100:
            t += 4 * Bench.HOST                 # stand still while a real host reads the position
    stim = Steps([(t0, {pin_n("ui0"): s0 & 1, pin_n("ui1"): s0 >> 1}) for t0, s0 in ev],
                 {pin_n("ui0"): 0, pin_n("ui1"): 0})
    b = Bench(stim=stim)
    b.load(0, P + "quadrature_rx.pga", patch=patch)
    want = []
    for k, (t0, _) in enumerate(ev):             # read after steps 20, 37, 60 (mid-motion on the model)
        if k + 1 in (20, 37, 60):
            b.run(t0 + 30 - b.t)
            b.push(0, 0)
            want.append(sum(moves[:k + 1]))
    b.run(t + 500 - b.t)
    b.push(0, 0)
    want.append(-8)
    b.run(300)
    pos = [w & 0xFFFF for w in b.rx[0]]
    got = [p - 65536 if p & 0x8000 else p for p in pos]
    return got == want, f"positions {got} (want {want})"


# ------------------------------------------------------------------ PWM capture / servo --
@case("pwm_capture", P + "pwm_capture.pga", "model (known PWM stimulus)", "Pulse/PWM capture, 2-cycle resolution")
def _(patch):
    periods = [(1234, 4321), (77, 91), (2000, 2000), (501, 1500), (100, 101), (101, 100), (33, 34)]
    if Bench.HOST > 100:                          # two words a period: no faster than the host port empties
        periods = [(1234, 4321), (77, 1900), (2000, 2000), (501, 1500), (1100, 1101), (1901, 100), (33, 1934)]
    ev, t = [], 100
    for hi, lo in periods * 2:
        ev += [(t, 1), (t + hi, 0)]
        t += hi + lo
    stim = Steps([(t0, {pin_n("ui0"): lv}) for t0, lv in ev], {pin_n("ui0"): 0})
    b = Bench(stim=stim)
    b.load(0, P + "pwm_capture.pga", patch=patch)
    b.run(t + 100)
    w = [x & 0xFFFF for x in b.rx[0]]
    meas = list(zip(w[0::2], w[1::2]))
    want = periods * 2
    err = [max(abs(2 * h + 4 - wh), abs(2 * l + 4 - wl)) for (h, l), (wh, wl) in zip(meas[1:], want[1:])]
    ok = len(meas) >= 13 and max(err) <= 1
    return ok, f"high = 2H+4, low = 2L+4 cycles within +-{max(err) if err else None}, {len(meas)} periods"


@case("servo_pwm", P + "servo_pwm.pga", "sigrok:pwm + exact widths", "Servo PWM, 20.000 ms frame")
def _(patch):
    b = Bench()
    b.load(0, P + "servo_pwm.pga", patch=patch)
    b.push(0, 1500)
    b.run(int(0.0605 * 60e6), record=["uo0"], every=60)
    b.push(0, 1000)
    b.run(int(0.0405 * 60e6), record=["uo0"], every=60)
    v = [x & 1 for x in b.trace]
    rises = [i for i in range(1, len(v)) if v[i] and not v[i - 1]]
    falls = [i for i in range(1, len(v)) if not v[i] and v[i - 1]]
    widths = [f - r for r, f in zip(rises, [f for f in falls if f > rises[0]])]
    per = {b2 - a2 for a2, b2 in zip(rises, rises[1:])}
    a = ann(b, [("D", "uo0")], "pwm:data=D", "pwm=period")
    ok = widths[:3] == [1500] * 3 and 1000 in widths[3:] and per == {20000}
    return ok, f"widths {widths} us, periods {per} us, sigrok {a[:1]}"


# ------------------------------------------------------------------ Wiegand RX / WS2812 RX --
@case("wiegand_rx", P + "wiegand_rx.pga", "sigrok:wiegand + wiegand_tx loopback", "Wiegand receiver (wait match on two lines)")
def _(patch):
    b = Bench(nets=[("uo0", "ui0"), ("uo1", "ui1")])
    b.load(0, P + "wiegand_tx.pga")
    b.load(1, P + "wiegand_rx.pga", patch=patch)
    v = 0x2A5A5A5 & 0x3FFFFFF                    # 26 bits
    b.push(0, 25, v >> 16 << 6 | (v >> 10 & 0x3F), (v & 0x3FF) << 6)
    b.run(int(0.030 * 60e6), record=["uo0", "uo1"])
    bits = [w & 1 for w in b.rx[1]]
    got = int("".join(map(str, bits)), 2) if bits else -1
    return len(bits) == 26 and got == v, f"{len(bits)} bits = {got:#x} (want {v:#x})"


@case("ws2812_rx", P + "ws2812_rx.pga", "sigrok:rgb_led_ws281x + ws2812 loopback", "WS2812 stream receiver")
def _(patch):
    b = Bench(nets=[("uo1", "ui0")])
    b.load(0, P + "ws2812.pga")
    b.load(1, P + "ws2812_rx.pga", patch=patch)
    b.push(0, 0xFF00, 0x8012, 0x3456, 0x0000, 0xFFAA, 0x5501)
    b.run(10000)
    got = [w & 0xFF for w in b.rx[1]]
    return same(hexs(got), hexs([0xFF, 0x00, 0x80, 0x12, 0x34, 0x56, 0, 0, 0xFF, 0xAA, 0x55, 0x01]), "bytes")


# ------------------------------------------------------------------ PT2262 --
def pt2262_words(code):
    """12 tri-state symbols ('0', '1', 'F') -> three words of 8 halves."""
    halves = "".join({"0": "00", "1": "11", "F": "01"}[c] for c in code)
    return [int(halves[i:i + 8], 2) << 8 for i in range(0, 24, 8)]


@case("pt2262_tx", P + "pt2262_tx.pga", "sigrok:rc_encode", "PT2262 433 MHz remote encoder")
def _(patch):
    b = Bench()
    b.load(0, P + "pt2262_tx.pga", patch=patch)
    code = "0F1F0F1F0011"
    b.push(0, *(pt2262_words(code) * 4))
    b.run(int(4 * 0.0512 * 60e6), record=["uo0"], every=60)
    a = ann(b, [("D", "uo0")], "rc_encode:data=D", "rc_encode")
    v = [x & 1 for x in b.trace]
    rises = [i for i in range(1, len(v)) if v[i] and not v[i - 1]]
    per = [y - x for x, y in zip(rises, rises[1:])]
    f = [i for i in range(1, len(v)) if not v[i] and v[i - 1]]
    widths = {y - x for x, y in zip(rises, [z for z in f if z > rises[0]])}
    codes = [x for x in a if len(x) == 1]
    got = "".join(codes[:12]).upper()
    return got == code and set(per) == {1600, 12800} and widths == {400, 1200}, f"sigrok code {got}, bit periods {sorted(set(per))} us"


# ------------------------------------------------------------------ J1850 VPW --
def crc_j1850(bs):
    c = 0xFF
    for x in bs:
        c ^= x
        for _ in range(8):
            c = ((c << 1) ^ 0x1D) & 0xFF if c & 0x80 else (c << 1) & 0xFF
    return c ^ 0xFF


def vpw_decode(trace, us):
    """Independent VPW decoder: symbol widths in us -> bytes (after SOF)."""
    v = [x & 1 for x in trace]
    ed = [i for i in range(1, len(v)) if v[i] != v[i - 1]]
    syms = [(v[a], (b2 - a) / us) for a, b2 in zip(ed, ed[1:])]
    out, frames, widths = [], [], []
    for lvl, w in syms:
        widths.append(round(w))
        if lvl == 1 and w > 163:                 # SOF
            out = []
            continue
        if lvl == 0 and w > 163:                 # EOD
            frames.append(out)
            out = []
            continue
        short = w < 96
        out.append((0 if short else 1) if lvl == 0 else (1 if short else 0))
    if out:
        frames.append(out)
    res = []
    for f in frames:
        if len(f) % 8 == 0 and f:
            res.append([int("".join(map(str, f[i:i + 8])), 2) for i in range(0, len(f), 8)])
    return res, sorted(set(widths))


@case("j1850_vpw_tx", P + "j1850_vpw_tx.pga", "model (independent VPW decoder, CRC-8 SAE J1850)",
      "SAE J1850 VPW, CRC-8 in the CRC unit")
def _(patch):
    b = Bench()
    b.load(0, P + "j1850_vpw_tx.pga", patch=patch)
    f1 = [0x68, 0x6A, 0xF1, 0x01, 0x00]          # OBD-II: mode 1 PID 0 request
    f2 = [0x48, 0x6B, 0x10, 0x41, 0x00, 0xBE, 0x1F, 0xB8, 0x10]
    for f in (f1, f2):
        b.push(0, (len(f) - 1) << 8, *[x << 8 for x in f])
    b.run(int(0.025 * 60e6), record=["uo0"], every=60)
    frames, widths = vpw_decode(b.trace, 1)
    want = [f1 + [crc_j1850(f1)], f2 + [crc_j1850(f2)]]
    ok = frames == want and crc_j1850(f1) == 0x17 and {64, 128, 200} <= set(widths)
    return ok, f"frames {[[hex(x) for x in f] for f in frames]}, symbol widths {widths[:4]} us"


# ------------------------------------------------------------------ Qi --
@case("qi_tx", P + "qi_tx.pga", "sigrok:qi", "Qi wireless-power packets (BMC, parity in the CRC unit)")
def _(patch):
    b = Bench()
    b.load(0, P + "qi_tx.pga", patch=patch)
    pk = [0x01, 0x80]                            # Signal Strength = 128
    pk.append(pk[0] ^ pk[1])
    pk2 = [0x03, 0x05]                           # Control Error = +5
    pk2.append(pk2[0] ^ pk2[1])
    for p in (pk, pk2):
        b.push(0, len(p) - 1, *[x << 1 for x in p])
    b.run(int(0.090 * 60e6), record=["uo0"], every=60)
    a = ann(b, [("Q", "uo0")], "qi:qi=Q", "qi")
    txt = " | ".join(a)
    ok = "Signal Strength" in txt and "Control Error" in txt and "rror" not in txt.replace("Control Error", "")
    return ok, f"sigrok {[x for x in a if 'Strength' in x or 'Control' in x or 'Checksum' in x][:6]}"


# ------------------------------------------------------------------ TDM --
@case("tdm_tx", P + "tdm_tx.pga", "sigrok:tdm_audio", "TDM8 audio, 6.144 MHz BCLK from the fractional divider")
def _(patch):
    b = Bench()
    b.stream = True                              # 24 slots: a burst the host port can keep up with
    b.load(0, P + "tdm_tx.pga", patch=patch)
    s = [0x1111 * (i + 1) & 0xFFFF for i in range(8)] + [0x8000 | i for i in range(8)] + [0] * 8
    b.push(0, *s)
    b.run(int(3 * 128 * 9.766) + 200, record=["uio0", "uio1", "uio2"])
    a = ann(b, [("C", "uio0"), ("F", "uio1"), ("D", "uio2")],
            "tdm_audio:clock=C:frame=F:data=D:bps=16:channels=8", "tdm_audio")
    vals = [int(x.split(": ")[1], 16) if ": " in x else None for x in a]
    v = [x & 1 for x in b.trace]
    r = [i for i in range(1, len(v)) if v[i] and not v[i - 1]]
    bclk = 60e6 * (len(r) - 21) / (r[-1] - r[20]) if len(r) > 40 else 0
    ok = [x for x in vals if x is not None][:16] == s[:16] and abs(bclk - 6.144e6) < 20e3
    return ok, f"sigrok slots {a[:4]}..., BCLK {bclk / 1e6:.4f} MHz"
