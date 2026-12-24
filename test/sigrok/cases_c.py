"""Protocol cases, part 3: SD native bus, HD44780, IR receivers, DCF77, S.BUS,
IrDA, 8080, 1-Wire overdrive, PPM, TM1637, HX711, Manchester, PDM, VGA,
APA102, QSPI, PS/2 host, MIL-STD-1553 BC.

SPDX-License-Identifier: Apache-2.0
"""
from cases import *  # noqa: F401,F403
from cases_b import *  # noqa: F401,F403


# ------------------------------------------------------------------ SD native bus --
def crc7_bits(bits):
    c = 0
    for b_ in bits:
        fb = ((c >> 6) ^ b_) & 1
        c = (c << 1) & 0x7F
        if fb:
            c ^= 0x09
    return c


def bits_of(v, n):
    return [(v >> (n - 1 - i)) & 1 for i in range(n)]


class SdCardNative:
    """SD card CMD line: checks command CRC7s, answers after NCR = 2 clocks."""

    CID = 0x035344534433324780123456789A0168   # 128-bit CID (with its own CRC7 in bits 7:1)

    def __init__(self, b):
        self.e = Edges(b, ["uio0", "uio1"])
        self.cmd = Lagged(1)
        self.bits = None
        self.out = []
        self.wait = 0
        self.log = []
        self.sent = []
        self.acmd = False

    def response(self, idx, arg):
        a, self.acmd = self.acmd, False
        if idx == 0:
            return []
        if idx == 8:
            body = [0, 0] + bits_of(8, 6) + bits_of(arg & 0xFFF, 32)
        elif idx == 55:
            self.acmd = True
            body = [0, 0] + bits_of(55, 6) + bits_of(0x120, 32)
        elif idx == 41 and a:
            return [0, 0] + [1] * 6 + bits_of(0xC0FF8000, 32) + [1] * 7 + [1]
        elif idx == 2:
            return [0, 0] + [1] * 6 + bits_of(self.CID >> 1, 127) + [1]
        else:
            return []
        return body + bits_of(crc7_bits(body), 7) + [1]

    def __call__(self, t):
        def edge(p, lvl, t0, cur):
            if p != pin_n("uio0"):
                return
            clk, cmdline = cur
            line = cmdline & self.cmd.at(t0)
            if lvl:                                  # rising: sample
                if self.bits is None:
                    if line == 0 and not self.out and not self.wait:
                        self.bits = [0]
                    return
                self.bits.append(line)
                if len(self.bits) == 48:
                    f = self.bits
                    idx = int("".join(map(str, f[2:8])), 2)
                    arg = int("".join(map(str, f[8:40])), 2)
                    ok = crc7_bits(f[:40]) == int("".join(map(str, f[40:47])), 2) and f[47] == 1
                    self.log.append((idx, arg, ok))
                    r = self.response(idx, arg) if ok else []
                    self.sent.append(r)
                    self.bits = None
                    if r:
                        self.out, self.wait = list(r), 2
            else:                                    # falling: drive the next bit
                if self.wait:
                    self.wait -= 1
                    if self.wait == 0:
                        self.cmd.set(self.out.pop(0), t0)
                elif self.out:
                    self.cmd.set(self.out.pop(0), t0)
                else:
                    self.cmd.set(1, t0)
        self.e.poll(t, edge)
        return {pin_n("uio1"): self.cmd.at(t)}


@case("sdcard_sd_cmd", P + "sdcard_sd_cmd.pga", "sigrok:sdcard_sd + card model (CRC7 both ways)",
      "SD native-bus commands and R1/R2/R3/R7 responses")
def _(patch):
    b = Bench(nets=[("uio1",)])
    card = SdCardNative(b)
    b.stim = card
    b.load(0, P + "sdcard_sd_cmd.pga", patch=patch)
    cmds = [(0, 0, 0), (8, 0x1AA, 47), (55, 0, 47), (41, 0x40FF8000, 47), (2, 0, 135)]
    for c, arg, n in cmds:
        b.push(0, *sd_cmd(c, arg, n))
    b.run(int(0.006 * 60e6), record=["uio1", "uio0"])
    a = ann(b, [("CMD", "uio1"), ("CLK", "uio0")], "sdcard_sd:cmd=CMD:clk=CLK", "sdcard_sd")
    want = []
    for r in card.sent:
        if not r:
            continue
        for i in range(0, len(r) - len(r) % 16, 16):
            want.append(int("".join(map(str, r[i:i + 16])), 2))
        rem = r[len(r) - len(r) % 16:]
        want.append(int("".join(map(str, rem)), 2) if rem else 0)
    got = [w & 0xFFFF for w in b.rx[0]]
    crc_ok = [x[2] for x in card.log] == [True] * 5
    r7 = card.sent[1]
    r7_crc = crc7_bits(r7[:40]) == int("".join(map(str, r7[40:47])), 2)
    ok = got == want and crc_ok and len(want) == 4 * 3 + 9 and r7_crc
    cmdsig = [x for x in a if x.startswith("CMD") or x.startswith("ACMD")]
    return ok, f"{len(got)} response words match the card, card saw CRC7 ok {crc_ok}; sigrok {cmdsig[:5]}"


# ------------------------------------------------------------------ HD44780 --
class Hd44780:
    """4-bit HD44780: latches on E falling; checks PW_EH, setup and busy times."""

    def __init__(self, b):
        self.e = Edges(b, ["uo0", "uo1", "uo2", "uo3", "uo4", "uo5"])
        self.mode8 = True
        self.half = None
        self.busy_until = 0
        self.e_rise = 0
        self.data_t = 0
        self.ddram = [0x20] * 80
        self.addr = 0
        self.viol = []
        self.ops = []

    def execute(self, rs, v, t0):
        if t0 < self.busy_until:
            self.viol.append((t0, "busy", rs, hex(v)))
        if rs:
            self.ddram[self.addr % 80] = v
            self.addr += 1
            self.busy_until = t0 + 37 * 60
        else:
            if v == 0x01:
                self.ddram = [0x20] * 80
                self.addr = 0
                self.busy_until = t0 + 1520 * 60
            elif v & 0x80:
                self.addr = v & 0x7F
                self.busy_until = t0 + 37 * 60
            elif v & 0x20:
                self.mode8 = bool(v & 0x10)
                self.busy_until = t0 + 37 * 60
            else:
                self.busy_until = t0 + 37 * 60
        self.ops.append((rs, v))

    def __call__(self, t):
        def edge(p, lvl, t0, cur):
            d = cur[0] | cur[1] << 1 | cur[2] << 2 | cur[3] << 3
            rs, e = cur[4], cur[5]
            if p == pin_n("uo5"):
                if lvl:
                    self.e_rise = t0
                    return
                if t0 - self.e_rise < 27:
                    self.viol.append((t0, "PW_EH"))
                if t0 - self.data_t < 12:
                    self.viol.append((t0, "tDSW"))
                if self.mode8:
                    self.execute(rs, d << 4, t0)
                elif self.half is None:
                    self.half = (rs, d)
                else:
                    self.execute(rs, self.half[1] << 4 | d, t0)
                    self.half = None
            else:
                self.data_t = t0
                if e:
                    self.viol.append((t0, "data changed while E high"))
        self.e.poll(t, edge)
        return {}


def lcd_word(byte, rs=0, long=0, nib=0):
    return rs << 15 | long << 14 | nib << 13 | byte << 5


@case("hd44780_4bit", P + "hd44780_4bit.pga", "model (HD44780 timing checker)", "HD44780 LCD, 4-bit, timed waits")
def _(patch):
    b = Bench()
    lcd = Hd44780(b)
    b.stim = lcd
    b.load(0, P + "hd44780_4bit.pga", patch=patch)
    init = [lcd_word(0x30, long=1, nib=1)] * 3 + [lcd_word(0x20, long=1, nib=1)]
    cmds = [lcd_word(0x28), lcd_word(0x0C), lcd_word(0x01, long=1), lcd_word(0x06)]
    text = [lcd_word(c, rs=1) for c in b"Hi!"] + [lcd_word(0xC0)] + [lcd_word(c, rs=1) for c in b"Polyglot"]
    b.push(0, *(init + cmds + text))
    b.run(int(0.030 * 60e6))
    l1 = bytes(lcd.ddram[0:3]).decode()
    l2 = bytes(lcd.ddram[0x40:0x48]).decode()
    ok = l1 == "Hi!" and l2 == "Polyglot" and not lcd.viol and not lcd.mode8
    return ok, f"line 1 {l1!r}, line 2 {l2!r}, timing violations {lcd.viol[:3]}"


# ------------------------------------------------------------------ RC-5 RX --
def rc5_envelope(frames, t0_us=2000, gap_us=113778):
    """Receiver-module output (active low) for RC-5 frames [(toggle, addr, cmd)].
    Returns a list of (t_us, level) change points."""
    H = 888.889
    ev, t = [(0, 1)], t0_us
    for tog, addr, cmd in frames:
        bits = [1, 0 if cmd & 0x40 else 1, tog] + bits_of(addr, 5) + bits_of(cmd & 0x3F, 6)
        for bt in bits:                          # 1 = space then mark (high, low)
            first, second = (1, 0) if bt else (0, 1)
            ev += [(t, first), (t + H, second)]
            t += 2 * H
        ev.append((t, 1))
        t += gap_us
    return ev


@case("ir_rc5_rx", P + "ir_rc5_rx.pga", "sigrok:ir_rc5 on the stimulus + model", "RC-5 receiver, Manchester in the line-coding unit")
def _(patch):
    frames = [(0, 5, 53), (1, 0x1F, 0x0C), (0, 0, 0x45)]
    ev = rc5_envelope(frames)
    ts = [int(x[0] * 60) for x in ev]
    stim = Steps([(int(t0 * 60), {pin_n("ui0"): lv}) for t0, lv in ev])
    b = Bench(stim=stim)
    b.load(0, P + "ir_rc5_rx.pga", patch=patch)
    end = ts[-1] + 60000
    b.run(end, record=["ui0"], every=60)
    a = ann(b, [("IR", "ui0")], "ir_rc5:ir=IR:polarity=active-low", "ir_rc5")
    got = [w & 0x1FFF for w in b.rx[0]]
    want = [(0 if c & 0x40 else 1) << 12 | tg << 11 | ad << 6 | (c & 0x3F) for tg, ad, c in frames]
    ok, msg = same(hexs(got), hexs(want), "words")
    return ok and any("Command: 53" in x for x in a), msg + f"; sigrok {[x for x in a if x.startswith('Address') or x.startswith('Command')][:2]}"


# ------------------------------------------------------------------ DCF77 --
def dcf77_bits(mi, hr, day, dow, mon, yr, cet=True):
    def bcd(v, n):
        v = (v // 10) << 4 | v % 10
        return [(v >> i) & 1 for i in range(n)]
    bits = [0] * 59
    bits[17], bits[18] = (0, 1) if cet else (1, 0)
    bits[20] = 1
    bits[21:28] = bcd(mi, 7)
    bits[28] = sum(bits[21:28]) & 1
    bits[29:35] = bcd(hr, 6)
    bits[35] = sum(bits[29:35]) & 1
    bits[36:42] = bcd(day, 6)
    bits[42:45] = [(dow >> i) & 1 for i in range(3)]
    bits[45:50] = bcd(mon, 5)
    bits[50:58] = bcd(yr, 8)
    bits[58] = sum(bits[36:58]) & 1
    v = sum(bt << i for i, bt in enumerate(bits))
    return [v & 0xFFFF, v >> 16 & 0xFFFF, v >> 32 & 0xFFFF, v >> 48 & 0x7FF]


@case("dcf77_tx", P + "dcf77_tx.pga", "sigrok:dcf77", "DCF77 time-code generator (pulse width = the bit)")
def _(patch):
    # three minutes of signal: on the RTL with the divider / 250 (4 us ticks), the same program and samples
    k = 250 if Bench.HOST > 100 else 1
    b = Bench()
    b.load(0, P + "dcf77_tx.pga",
           patch=lambda s: (patch or (lambda q: q))(s).replace(".clkdiv 60000", f".clkdiv {60000 // k}"))
    for m in (44, 45, 46):
        b.push(0, *dcf77_bits(m, 21, 10, 4, 12, 26))
    b.run(181 * 60_000_000 // k, record=["uo0"], every=60000 // k)
    b.every = 60000
    a = ann(b, [("D", "uo0")], "dcf77:data=D", "dcf77")
    txt = " | ".join(a)
    v = [x & 1 for x in b.trace]
    r = [i for i in range(1, len(v)) if v[i] and not v[i - 1]]
    per = sorted({y - x for x, y in zip(r, r[1:])})
    keys = ("Minutes: 45", "Hours: 21", "Day: 10", "Day of week: 4 (Thursday)", "Month: 12 (December)",
            "Year: 26", "Minute parity: OK", "Hour parity: OK", "Date parity: OK", "Minutes: 46")
    ok = all(k in txt for k in keys) and per == [1000, 2000]
    return ok, f"sigrok 21:45 / 21:46 Thu 10.12.26, parities OK: {ok}, second spacing {per} ms"


# ------------------------------------------------------------------ S.BUS RX --
def sbus_frame(ch, flags=0):
    v = 0
    for i, c in enumerate(ch):
        v |= (c & 0x7FF) << (11 * i)
    return [0x0F] + [(v >> (8 * i)) & 0xFF for i in range(22)] + [flags, 0x00]


def uart_wave(bytes_, bit_cyc, t0, parity=None, stop=1, invert=False, bad_parity=()):
    """Independent UART encoder -> Steps events for one pin."""
    ev, t = [], t0
    for k, x in enumerate(bytes_):
        bits = [0] + [(x >> i) & 1 for i in range(8)]
        if parity is not None:
            p = bin(x).count("1") & 1
            p = p if parity == "even" else p ^ 1
            if k in bad_parity:
                p ^= 1
            bits.append(p)
        bits += [1] * stop
        for bt in bits:
            ev.append((t, bt ^ invert))
            t += bit_cyc
    ev.append((t, 1 ^ invert))
    return ev, t


@case("sbus_rx", P + "sbus_rx.pga", "sbus_tx loopback + independent 8E2 stimulus", "S.BUS receiver, inverted line, parity in the CRC unit")
def _(patch):
    fr = sbus_frame([172, 992, 1811, 1024] + [i * 100 for i in range(12)], 0x0C)
    b = Bench(nets=[("uo0", "ui0")])
    b.load(0, P + "sbus_tx.pga")
    b.load(1, P + "sbus_rx.pga", patch=patch)
    b.push(0, *fr)
    b.run(25 * 12 * 600 + 6000)
    got = [w & 0xFF for w in b.rx[1]]
    ok1 = got == fr and (b.flags & 3) == 0
    ev, t = uart_wave([0x0F, 0x55, 0xAA], 600, 1200, parity="even", stop=2, invert=True, bad_parity=(1,))
    b2 = Bench(stim=Steps([(t0, {pin_n("ui0"): lv}) for t0, lv in ev], {pin_n("ui0"): 0}))
    b2.load(0, P + "sbus_rx.pga", patch=patch)
    b2.run(t + 2000)
    got2 = [w & 0xFF for w in b2.rx[0]]
    ok2 = got2 == [0x0F, 0x55, 0xAA] and bool(b2.flags & 2)
    return ok1 and ok2, f"loopback {len(got)} bytes ok {got == fr}; bad parity on byte 1 -> flag 1: {bool(b2.flags & 2)}"


# ------------------------------------------------------------------ 9-bit UART RX --
@case("uart_rx_9bit", P + "uart_rx_9bit.pga", "uart_tx_9bit loopback", "9-bit UART with multidrop address filtering")
def _(patch):
    b = Bench(nets=[("uo0", "ui0")])
    b.load(0, P + "uart_tx_9bit.pga")
    b.load(1, P + "uart_rx_9bit.pga", patch=patch)
    b.push(1, 0xAA)
    seq = [0x105, 0x11, 0x1AA, 0x22, 0x33, 0x107, 0x44, 0x1AA, 0x55]
    b.push(0, *seq)
    b.run(len(seq) * 11 * 520 + 3000)
    got = [w & 0x1FF for w in b.rx[1]]
    return same(hexs(got), hexs([0x22, 0x33, 0x55]), "data for node 0xAA")


# ------------------------------------------------------------------ UART + CTS --
@case("uart_tx_cts", P + "uart_tx_cts.pga", "sigrok:uart + CTS model", "UART TX with hardware flow control")
def _(patch):
    cts = [(0, 0), (520 * 25, 1), (520 * 80, 0), (520 * 120, 1), (520 * 150, 0)]
    b = Bench(stim=Steps([(t0, {pin_n("ui0"): lv}) for t0, lv in cts], {pin_n("ui0"): 0}))
    b.load(0, P + "uart_tx_cts.pga", patch=patch)
    data = list(b"Flow ctrl")
    b.push(0, *data)
    b.run(520 * 260, record=["uo0"])
    d = ann(b, [("TX", "uo0")], "uart:rx=TX:baudrate=115200", "uart=rx-data")
    v = [x & 1 for x in b.trace]
    starts, i = [], 1
    while i < len(v):                            # start bits: UART framing
        if v[i - 1] and not v[i]:
            starts.append(i)
            i += int(9.5 * 520)
        else:
            i += 1
    bad = [s for s in starts if any(a + 65 < s < c for (a, l), (c, _) in zip(cts, cts[1:] + [(1 << 40, 0)]) if l)]
    got = [int(x, 16) for x in d]
    return got == data and not bad, f"bytes {bytes(got)!r}, starts > 1 tick after CTS went high: {len(bad)}"


# ------------------------------------------------------------------ IrDA SIR --
class Inverter:
    """Drives an input with the inverse of an output (an IR link with an
    active-high transmitter and active-low receiver)."""

    def __init__(self, b, src, dst):
        self.e = Edges(b, [src])
        self.dst = pin_n(dst)

    def __call__(self, t):
        lv = self.e.poll(t, lambda *a: None)[0]
        return {self.dst: 1 - lv}


@case("irda_sir_tx", P + "irda_sir_tx.pga", "irda_sir_rx loopback + pulse-width check", "IrDA SIR 115200 encoder")
def _(patch):
    b = Bench()
    b.stim = Inverter(b, "uo0", "ui0")
    b.load(0, P + "irda_sir_tx.pga", patch=patch)
    b.load(1, P + "irda_sir_rx.pga")
    data = [0x00, 0xFF, 0x55, 0xA5, 0x0F, 0x81]
    b.push(0, *data)
    b.run(len(data) * 11 * 521 + 4000, record=["uo0"])
    v = [x & 1 for x in b.trace]
    r = [i for i in range(1, len(v)) if v[i] and not v[i - 1]]
    f = [i for i in range(1, len(v)) if not v[i] and v[i - 1]]
    widths = {y - x for x, y in zip(r, f)}
    got = [w & 0xFF for w in b.rx[1]]
    ok = got == data and widths <= {97, 98, 99}
    return ok, f"bytes {hexs(got)}, pulse widths {sorted(widths)} clk (3/16 bit = 97.7)"


@case("irda_sir_rx", P + "irda_sir_rx.pga", "model (independent SIR stimulus, -2% / +2% baud)", "IrDA SIR decoder with per-pulse retiming")
def _(patch):
    res = []
    for scale in (0.98, 1.0, 1.02):
        bit = 60e6 / 115200 * scale
        data = [0x3C, 0x00, 0xFF, 0x96]
        ev, t = [], 1000.0
        for x in data:
            for bt in [0] + [(x >> i) & 1 for i in range(8)] + [1]:
                if not bt:
                    ev += [(int(t + bit * 7 / 16), 0), (int(t + bit * 10 / 16), 1)]
                t += bit
        b = Bench(stim=Steps([(t0, {pin_n("ui0"): lv}) for t0, lv in ev], {pin_n("ui0"): 1}))
        b.load(0, P + "irda_sir_rx.pga", patch=patch)
        b.run(int(t) + 2000)
        res.append([w & 0xFF for w in b.rx[0]] == data)
    return all(res), f"decoded at 98 / 100 / 102 % baud: {res}"


# ------------------------------------------------------------------ SIRC RX --
@case("ir_sirc_rx", P + "ir_sirc_rx.pga", "model (independent SIRC envelope)", "Sony SIRC 12-bit receiver")
def _(patch):
    frames = [(0x15, 0x01), (0x12, 0x01), (0x7F, 0x1F)]
    ev, t = [], 3000
    for cmd, addr in frames:
        v = cmd | addr << 7
        ev += [(t, 0), (t + 2400, 1)]
        t += 3000
        for i in range(12):
            w = 1200 if v >> i & 1 else 600
            ev += [(t, 0), (t + w, 1)]
            t += w + 600
        t += 45000 - 3000
    b = Bench(stim=Steps([(int(t0 * 60), {pin_n("ui0"): lv}) for t0, lv in ev], {pin_n("ui0"): 1}))
    b.load(0, P + "ir_sirc_rx.pga", patch=patch)
    b.run(int(t * 60))
    got = [w & 0xFFF for w in b.rx[0]]
    return same(hexs(got), hexs([c | a << 7 for c, a in frames]), "codes")


# ------------------------------------------------------------------ 74HC595 --
@case("hc595", P + "hc595.pga", "sigrok:spi + 2 x '595 model", "74HC595 chain (16 outputs)")
def _(patch):
    b = Bench()

    class Chain:
        def __init__(s):
            s.e = Edges(b, ["uio0", "uio1", "uio2"])
            s.sr, s.q = 0, []

        def __call__(s, t):
            def edge(p, lvl, t0, cur):
                if p == pin_n("uio0") and lvl:
                    s.sr = (s.sr << 1 | cur[2]) & 0xFFFF
                if p == pin_n("uio1") and lvl:
                    s.q.append(s.sr)
            s.e.poll(t, edge)
            return {}
    ch = Chain()
    b.stim = ch
    b.load(0, P + "hc595.pga", patch=patch)
    words = [0x8001, 0x1234, 0xFFFF, 0x0000]
    b.push(0, *words)
    b.run(700, record=["uio0", "uio1", "uio2"])
    d = ann(b, [("CLK", "uio0"), ("CS", "uio1"), ("MOSI", "uio2")],
            "spi:clk=CLK:cs=CS:mosi=MOSI:wordsize=16:cs_polarity=active-low", "spi=mosi-data")
    k = [x & 1 for x in b.trace]
    r = [(x >> 1) & 1 for x in b.trace]
    lat = [i for i in range(1, len(r)) if r[i] and not r[i - 1]]
    per = [sum(1 for i in range(a + 1, z) if k[i] and not k[i - 1]) for a, z in zip([0] + lat, lat)]
    ok = ch.q == words and [int(x, 16) for x in d] == words and per == [16] * len(words)
    return ok, f"latched {hexs(ch.q)}, sigrok {d}, SRCLK pulses per latch {per}"


# ------------------------------------------------------------------ 8080 bus --
@case("lcd_8080", P + "lcd_8080.pga", "model (8080 bus timing checker)", "8080 parallel display bus, 100 ns/byte")
def _(patch):
    b = Bench()

    class Bus:
        def __init__(s):
            s.e = Edges(b, [f"uio{i}" for i in range(8)] + ["uo0", "uo1", "uo2"])
            s.w, s.viol, s.last, s.fall = [], [], 0, 0
            s.tx = []                                # writes per CS-low transaction

        def __call__(s, t):
            def edge(p, lvl, t0, cur):
                wr, dc, cs = cur[8], cur[9], cur[10]
                if p == pin_n("uo2"):
                    if not lvl:
                        s.tx.append(0)
                    return
                if p == pin_n("uo0"):
                    if not lvl:
                        s.fall = t0
                        if cs:
                            s.viol.append("WR without CS")
                    elif not cs:                     # a display only latches while it is selected
                        s.w.append((dc, sum(v << i for i, v in enumerate(cur[:8]))))
                        if s.tx:
                            s.tx[-1] += 1
                elif not wr:
                    s.viol.append(("changed while WR low", p))
            s.e.poll(t, edge)
            return {}
    bus = Bus()
    b.stim = bus
    b.load(0, P + "lcd_8080.pga", patch=patch)
    seq = [(0, 0x2A), (1, 0x00), (1, 0x00), (1, 0x00), (1, 0xEF), (0, 0x2C)] + [(1, x) for x in range(0, 256, 17)]
    words = [x | dc << 8 for dc, x in seq]
    words[4] |= 1 << 9                           # end of the CASET transaction
    words[-1] |= 1 << 9
    b.push(0, *words)
    b.run(600)
    ok = bus.w == seq and not bus.viol and bus.tx == [5, len(seq) - 5]
    return ok, f"{len(bus.w)} writes match, CS transactions {bus.tx}, violations {bus.viol[:2]}"


# ------------------------------------------------------------------ 1-Wire overdrive --
@case("onewire_od", P + "onewire_od.pga", "sigrok:onewire_link (overdrive) + device model", "1-Wire overdrive master")
def _(patch):
    b = Bench(nets=[("uio6",)])

    class Dev:
        def __init__(s):
            s.e = Edges(b, ["uio6"])
            s.fall, s.hold, s.slot = None, 0, 0
            s.reply = 0x5A

        def __call__(s, t):
            def edge(p, lvl, t0, cur):
                if lvl == 0:
                    s.fall = t0
                    if s.slot >= 8:              # read slots of the second byte
                        k = s.slot - 8
                        if k < 8 and not (s.reply >> k) & 1:
                            s.hold = t0 + 4 * 60
                    s.slot += 1
                elif s.fall is not None and t0 - s.fall > 45 * 60:
                    s.hold = -(t0 + 3 * 60)      # presence: 3 us later, 12 us long
                    s.slot = 0
            s.e.poll(t, edge)
            if s.hold < 0:
                st = -s.hold
                return {6: 0} if st <= t < st + 12 * 60 else {}
            return {6: 0} if t < s.hold else {}
    b.stim = Dev()
    b.load(0, P + "onewire_od.pga", patch=patch)
    b.push(0, 1, 0xCC << 1, 0xFF << 1)
    b.run(int(300e-6 * 60e6), record=["uio6"])
    d = ann(b, [("OW", "uio6")], "onewire_link:owr=OW:overdrive=yes", "onewire_link")
    got = [w & 0xFF for w in b.rx[0]]
    ok = got[:1] == [0] and got[2:3] == [0x5A] and any("Presence: true" in x for x in d)
    return ok, f"presence {got[:1]}, echo {hexs(got[1:2])}, read {hexs(got[2:3])}; sigrok {[x for x in d if 'Reset' in x or 'Presence' in x][:2]}"


# ------------------------------------------------------------------ PPM --
@case("ppm_tx", P + "ppm_tx.pga", "model (exact pulse positions)", "RC PPM frame generator, 22.5 ms frames")
def _(patch):
    b = Bench()
    b.load(0, P + "ppm_tx.pga", patch=patch)
    ch = [1000, 1500, 2000, 1234, 1777, 1100, 1900, 1500]
    frame = ch + [22500 - sum(ch)]
    b.push(0, *(frame * 2))
    b.run(int(0.046 * 60e6), record=["uo0"], every=30)
    v = [0] + [x & 1 for x in b.trace]            # the line is low until the core starts
    r = [i for i in range(1, len(v)) if v[i] and not v[i - 1]]
    f = [i for i in range(1, len(v)) if not v[i] and v[i - 1]]
    gaps = [round((y - x) / 2) for x, y in zip(r, r[1:])]
    pulses = {(y - x) / 2 for x, y in list(zip(r, f))[1:]}
    ok = gaps[:17] == (frame * 2)[:17] and pulses == {300.0}
    return ok, f"channel periods {gaps[:9]} us, pulse {pulses} us"


# ------------------------------------------------------------------ TM1637 --
class Tm1637:
    def __init__(s, b):
        s.e = Edges(b, ["uio0", "uio1"])
        s.dio = 1
        s.bits, s.byte_n, s.ack_hold = None, 0, False
        s.bytes = []
        s.ram, s.ctrl, s.addr, s.frames = [0] * 6, None, 0, []

    def __call__(s, t):
        def edge(p, lvl, t0, cur):
            clk, dio = cur[0], cur[1] & s.dio
            if p == pin_n("uio1") and clk:
                if lvl == 0 and s.dio:
                    s.bits, s.cur = [], []           # start
                elif lvl == 1 and s.bits is not None:
                    s.frames.append(s.cur)           # stop
                    s.exec(s.cur)
                    s.bits = None
                return
            if p != pin_n("uio0") or s.bits is None:
                return
            if lvl:                                  # rising
                if len(s.bits) < 8:
                    s.bits.append(dio)
            else:                                    # falling
                if len(s.bits) == 8 and s.dio == 1:
                    s.dio = 0                        # ACK during the 9th clock
                elif s.dio == 0:
                    s.dio = 1
                    s.cur.append(sum(bt << i for i, bt in enumerate(s.bits)))
                    s.bits = []
        s.e.poll(t, edge)
        return {pin_n("uio1"): s.dio}

    def exec(s, fr):
        if not fr:
            return
        c = fr[0]
        if c & 0xC0 == 0xC0:
            a = c & 7
            for x in fr[1:]:
                s.ram[a % 6] = x
                a += 1
        elif c & 0xC0 == 0x80:
            s.ctrl = c


@case("tm1637", P + "tm1637.pga", "model (TM1637 with ACKs)", "TM1637 4-digit display driver")
def _(patch):
    b = Bench(nets=[("uio0",), ("uio1",)])
    tm = Tm1637(b)
    b.stim = tm
    b.load(0, P + "tm1637.pga", patch=patch)
    w = lambda x, st=0, sp=0: x << 2 | sp << 1 | st
    digits = [SEG[1], SEG[2] | 0x80, SEG[3], SEG[4]]
    seq = [w(0x40, 1, 1), w(0xC0, 1, 0)] + [w(d) for d in digits[:-1]] + [w(digits[-1], 0, 1), w(0x8A, 1, 1)]
    b.push(0, *seq)
    b.run(int(0.0015 * 60e6))
    acks = [x & 1 for x in b.rx[0]]
    ok = tm.ram[:4] == digits and tm.ctrl == 0x8A and acks == [0] * len(seq)
    return ok, f"display RAM {hexs(tm.ram[:4])}, control {tm.ctrl and hex(tm.ctrl)}, ACKs {acks}"


# ------------------------------------------------------------------ HX711 --
class Hx711:
    def __init__(s, b, vals):
        s.e = Edges(b, ["uio0"])
        s.vals = list(vals)
        s.dout = Lagged(1, 6)
        s.ready_at = 300 * 60
        s.cur, s.n, s.high_since = None, 0, None
        s.long_high = 0

    def __call__(s, t):
        def edge(p, lvl, t0, cur):
            if lvl:
                s.high_since = t0
                if s.cur is not None:
                    if s.n < 24:
                        s.dout.set((s.cur >> (23 - s.n)) & 1, t0)
                    else:
                        s.dout.set(1, t0)
                    s.n += 1
            else:
                if s.high_since is not None and t0 - s.high_since > 50 * 60:
                    s.long_high += 1
                if s.cur is not None and s.n >= 25:
                    s.cur = None
                    s.ready_at = t0 + 1000 * 60
        s.e.poll(t, edge)
        if s.cur is None and s.vals and t >= s.ready_at:
            s.cur, s.n = s.vals.pop(0) & 0xFFFFFF, 0
            s.dout.set(0, t)
        return {pin_n("uio1"): s.dout.at(t)}


@case("hx711", P + "hx711.pga", "model (HX711)", "HX711 24-bit load-cell ADC")
def _(patch):
    b = Bench()
    vals = [0x123456, -1000 & 0xFFFFFF, 0x7FFFFF]
    hx = Hx711(b, vals)
    b.stim = hx
    b.load(0, P + "hx711.pga", patch=patch)
    b.run(int(0.004 * 60e6))
    w = [x & 0xFFFF for x in b.rx[0]]
    got = [(w[i] << 8 | w[i + 1]) for i in range(0, len(w) - 1, 2)]
    return got == vals and hx.long_high == 0, f"readings {[hex(x) for x in got]}, pulses > 50 us: {hx.long_high}"


# ------------------------------------------------------------------ Manchester RX --
def manch_events(words, bit, t0):
    """IEEE Manchester (1 = low->high mid-bit), start bit 1, then words MSB first."""
    bits = [1] + [(w >> (15 - i)) & 1 for w in words for i in range(16)]
    ev, t = [(0, 0)], t0
    for bt in bits:
        ev += [(int(t), 1 - bt), (int(t + bit / 2), bt)]
        t += bit
    ev.append((int(t), 0))
    return ev, int(t)


@case("manchester_rx", P + "manchester_rx.pga", "model (independent encoder, 0.97-1.03x rate)", "IEEE Manchester decoder, edge re-timed")
def _(patch):
    res = []
    for scale in (0.97, 1.0, 1.03):
        f1, f2 = [0x8001, 0x55AA, 0xFFFF], [0x0000, 0x1234]
        e1, t = manch_events(f1, 60 * scale, 500)
        e2, t = manch_events(f2, 60 * scale, t + 1000)
        b = Bench(stim=Steps([(t0, {pin_n("ui0"): lv}) for t0, lv in e1 + e2[1:]], {pin_n("ui0"): 0}))
        b.load(0, P + "manchester_rx.pga", patch=patch)
        b.run(t + 1000)
        res.append([x & 0xFFFF for x in b.rx[0]] == f1 + f2)
    return all(res), f"two frames decoded at 97 / 100 / 103 % rate: {res}"


# ------------------------------------------------------------------ PDM mic --
@case("pdm_mic_rx", P + "pdm_mic_rx.pga", "model (sigma-delta PDM mic)", "PDM microphone decimator, 2.5 MHz clock")
def _(patch):
    import math
    bitsq, acc = [], 0.0
    for k in range(64 * 40):                     # 1st-order sigma-delta of a sine
        x = 0.5 + 0.45 * math.sin(2 * math.pi * k / 640)
        acc += x
        bt = 1 if acc >= 1 else 0
        acc -= bt
        bitsq.append(bt)
    b = Bench()

    class Mic:
        def __init__(s):
            s.e, s.k, s.out = Edges(b, ["uio0"]), 0, Lagged(0, 4)
            s.periods = set()
            s.last = None

        def __call__(s, t):
            def edge(p, lvl, t0, cur):
                if lvl:
                    if s.last is not None:
                        s.periods.add(t0 - s.last)
                    s.last = t0
                    s.out.set(bitsq[s.k % len(bitsq)], t0)
                    s.k += 1
            s.e.poll(t, edge)
            return {pin_n("uio1"): s.out.at(t)}
    mic = Mic()
    b.stim = mic
    b.load(0, P + "pdm_mic_rx.pga", patch=patch)
    b.run(64 * 24 * 30 + 2000)
    got = [x & 0xFFFF for x in b.rx[0]][1:21]
    want = [sum(bitsq[i * 64:(i + 1) * 64]) for i in range(20)]
    return got == want and mic.periods == {24}, f"counts {got[:8]}..., CLK period {mic.periods} clk"


# ------------------------------------------------------------------ VGA --
@case("vga_sync", P + "vga_sync.pga", "model (VESA 640x480 timing checker)", "VGA 640x480@60 sync generator")
def _(patch):
    b = Bench()
    b.load(0, P + "vga_sync.pga", patch=patch)
    b.run(2 * 525 * 477 * 4 + 4000, record=["uo0", "uo1", "uo2"], every=4)
    hs = [x & 1 for x in b.trace]
    vs = [x >> 1 & 1 for x in b.trace]
    de = [x >> 2 & 1 for x in b.trace]
    fall = lambda v: [i for i in range(1, len(v)) if v[i - 1] and not v[i]]
    rise = lambda v: [i for i in range(1, len(v)) if not v[i - 1] and v[i]]
    hf, hr, vf, vr, df, dr = fall(hs), rise(hs), fall(vs), rise(vs), fall(de), rise(de)
    hper = {y - x for x, y in zip(hf, hf[1:])}
    hw = {y - x for x, y in zip(hf, [r for r in hr if r > hf[0]])}
    vper = {y - x for x, y in zip(vf, vf[1:])}
    vw = {y - x for x, y in zip(vf, [r for r in vr if r > vf[0]])}
    dw = {y - x for x, y in zip(dr, [f for f in df if f > dr[0]])}
    lines_de = sum(1 for x in dr if vf[0] < x < vf[1])
    ok = hper == {477} and hw == {57} and vper == {525 * 477} and vw == {2 * 477} and dw == {381} and lines_de == 480
    return ok, f"line {hper} ticks, HSYNC {hw}, frame {vper}, VSYNC {vw}, DE {dw} x {lines_de} lines"


# ------------------------------------------------------------------ APA102 --
@case("apa102", P + "apa102.pga", "model (APA102 strip)", "APA102/SK9822 LED strip, 15 MHz")
def _(patch):
    b = Bench()

    class Strip:
        def __init__(s):
            s.e, s.bits = Edges(b, ["uio0", "uio1"]), []

        def __call__(s, t):
            s.e.poll(t, lambda p, l, t0, cur: s.bits.append(cur[1]) if p == pin_n("uio0") and l else None)
            return {}
    st = Strip()
    b.stim = st
    b.load(0, P + "apa102.pga", patch=patch)
    leds = [(31, 0x00, 0x00, 0xFF), (1, 0x10, 0x20, 0x30), (16, 0xFF, 0x80, 0x01)]
    b.push(0, len(leds) - 1)
    for br, bl, g, r in leds:
        b.push(0, (0xE0 | br) << 8 | bl, g << 8 | r)
    b.run(1500)
    w = [int("".join(map(str, st.bits[i:i + 32])), 2) for i in range(0, len(st.bits) - 31, 32)]
    want = [0] + [(0xE0 | br) << 24 | bl << 16 | g << 8 | r for br, bl, g, r in leds] + [0xFFFFFFFF]
    return w == want, f"frames {[hex(x) for x in w]}"


# ------------------------------------------------------------------ QSPI flash --
class QspiFlash:
    def __init__(s, b, mem):
        s.e = Edges(b, ["uio0", "uio1", "uio2"])
        s.mem = mem
        s.io = [Lagged(1, 0) for _ in range(4)]     # tV ~ 6 ns < 1 cycle
        s.n, s.cmd, s.addr, s.nib = 0, 0, 0, 0
        s.drive = False
        s.log = []

    def __call__(s, t):
        def edge(p, lvl, t0, cur):
            sck, cs, io0 = cur
            if p == pin_n("uio1"):
                s.n, s.cmd, s.addr, s.nib, s.drive = 0, 0, 0, 0, False
                return
            if p != pin_n("uio0") or cs:
                return
            if lvl:
                if s.n < 8:
                    s.cmd = s.cmd << 1 | io0
                elif s.n < 32:
                    s.addr = s.addr << 1 | io0
                s.n += 1
                if s.n == 32:
                    s.log.append((s.cmd, s.addr))
            elif s.n >= 40 and s.cmd == 0x6B:   # falling after the 8 dummies
                byte = s.mem[(s.addr + s.nib // 2) % len(s.mem)]
                v = byte >> 4 if s.nib % 2 == 0 else byte & 15
                for i in range(4):
                    s.io[i].set((v >> i) & 1, t0)
                s.nib += 1
        s.e.poll(t, edge)
        return {pin_n(f"uio{2 + i}"): s.io[i].at(t) for i in range(4)}


@case("qspi_flash_read", P + "qspi_flash_read.pga", "model (QSPI flash, 0x6B)", "Quad-SPI flash Fast Read Quad Output")
def _(patch):
    b = Bench(nets=[("uio2",)])
    mem = bytes((i * 37 + 11) & 0xFF for i in range(4096))
    fl = QspiFlash(b, mem)
    b.stim = fl
    b.load(0, P + "qspi_flash_read.pga", patch=patch)
    addr, n = 0x0123, 32
    b.push(0, 0x6B00 | addr >> 16, addr & 0xFFFF, n // 2 - 1)
    b.run(1200)
    got = b"".join((x & 0xFFFF).to_bytes(2, "big") for x in b.rx[0])
    return got == mem[addr:addr + n] and fl.log == [(0x6B, addr)], f"{len(got)} bytes match: {got == mem[addr:addr + n]}, cmd {fl.log}"


# ------------------------------------------------------------------ PS/2 host --
class Ps2Dev:
    """PS/2 device side for host -> device: sees inhibit + request-to-send,
    clocks 11 bits at 12.5 kHz, reads DATA on rising edges, ACKs."""

    def __init__(s, b):
        s.e = Edges(b, ["uio0", "uio1"])
        s.clk = s.dat = 1
        s.wave = None
        s.low_since = None
        s.got = []

    def __call__(s, t):
        def edge(p, lvl, t0, cur):
            if p == pin_n("uio0"):
                if lvl == 0 and s.wave is None:
                    s.low_since = t0
                elif lvl == 1 and s.low_since is not None and t0 - s.low_since > 90 * 60 \
                        and cur[1] == 0 and s.wave is None:
                    s.wave = t0 + 20 * 60           # start clocking 20 us later
                    s.bits = []
        s.e.poll(t, edge)
        if s.wave is None or t < s.wave:
            return {pin_n("uio0"): 1, pin_n("uio1"): 1}
        k, ph = divmod(t - s.wave, 80 * 60)
        if k >= 11:
            if s.bits is not None:
                bs, s.bits = s.bits, None
                s.got.append(bs)
            s.wave = None
            s.low_since = None
            return {pin_n("uio0"): 1, pin_n("uio1"): 1}
        low = ph < 40 * 60
        if not low and ph == 40 * 60 and len(s.bits) == k:   # rising: read DATA
            s.bits.append(s.e.levels()[1])
        dat = 0 if (k == 10 and ph >= 20 * 60) else 1        # ACK: DATA low in the 11th clock
        return {pin_n("uio0"): 0 if low else 1, pin_n("uio1"): dat}


@case("ps2_host", P + "ps2_host.pga", "sigrok:ps2 + ps2_device loopback + device model", "PS/2 host: receive and send with ACK")
def _(patch):
    b = Bench(nets=[("uio0",), ("uio1",)])
    b.load(0, P + "ps2_device.pga")
    b.load(1, P + "ps2_host.pga", patch=patch)
    codes = [0x1C, 0xF0, 0x1C, 0x5A]
    b.push(0, *codes)
    b.run(int(0.006 * 60e6))
    rx = [w & 0x1FF for w in b.rx[1]]
    b2 = Bench(nets=[("uio0",), ("uio1",)])
    dev = Ps2Dev(b2)
    b2.stim = dev
    b2.load(0, P + "ps2_host.pga", patch=patch)
    b2.push(0, 0xED)
    b2.run(int(0.0025 * 60e6))
    ack = [w & 0x1FF for w in b2.rx[0]]
    sent = dev.got[0] if dev.got else []
    # the request-to-send is the start bit; clocks 1-10 carry D0-D7, parity, stop
    byte = sum(bt << i for i, bt in enumerate(sent[0:8])) if len(sent) >= 10 else None
    par = sent[8] if len(sent) >= 10 else None
    ok = rx == codes and ack == [0x100] and byte == 0xED and \
        (sum(sent[0:9]) & 1) == 1 and sent[9] == 1 and not (b.flags & 2)
    return ok, f"received {hexs(rx)}; sent {byte and hex(byte)} (odd parity {par}, stop {sent[9:10]}), ACK word {hexs(ack)}"


# ------------------------------------------------------------------ MIL-STD-1553 BC --
@case("mil1553_bc", P + "mil1553_bc.pga", "model (MIL-STD-1553B decoder) + mil1553_rt loopback",
      "MIL-STD-1553B bus controller: messages, parity, response time")
def _(patch):
    from test_mil1553 import decode, response_us
    res = []
    for sent, answer, heard, got in [
            ((0, 0x0C22), (2, 0x0800, 0xBEEF, 1), [0x0C22], [0x0800, 0xBEEF, 1, 3]),            # terminal 1 transmits
            ((3, 0x0823, 0, 0xFFFF, 0x5A5A), (0, 0x0800), [0x0823, 0, 0xFFFF, 0x5A5A], [0x0800, 1]),    # and receives
            ((0, 0x1422), (0, 0x0800), [0x1422], [0])]:                                         # terminal 2: nobody
        b = Bench(nets=[("uo2", "ui0"), ("uo4", "ui1")])
        b.load(0, P + "mil1553_bc.pga", patch=patch)
        b.load(1, P + "mil1553_rt.pga")
        b.push(1, *answer)
        b.push(0, *sent)
        b.run(11000, record=["uo2", "uo3", "uo4", "uo5"])
        bc, rt = decode([x & 3 for x in b.trace]), decode([x >> 2 & 3 for x in b.trace])
        ok = isinstance(bc, list) and isinstance(rt, list) and len(bc) == 1 and \
            bc[0][2] == [(1, sent[1])] + [(0, w) for w in sent[2:]] and \
            [w & 0xFFFF for w in b.rx[1]] == heard and [w & 0xFFFF for w in b.rx[0]] == got
        lat = response_us(bc[0][1], rt[0][0]) if ok and rt else None
        res.append(ok and (lat is None if got == [0] else 4 <= lat <= 12))
    return all(res), f"transmit command, receive command with 3 words, absent terminal: {res}"
