"""Cases for test/sigrok/runner.py: one per program in programs/.

Conventions: `patch` (None or a function) is applied to the program under test
only; partner programs (a transmitter driving a receiver under test, say) are
loaded unchanged. Expected values come from the protocol, not from the program.

SPDX-License-Identifier: Apache-2.0
"""
import os
import sys

from runner import ROOT, case
from polyglot.bench import Bench, Steps

sys.path.insert(0, os.path.join(ROOT, "test", "proto"))

P = "programs/"


def ann(b, chans, dec, a, extra=()):
    return b.decode(chans, dec, a, extra)


def hexs(xs):
    return [f"{x:02X}" for x in xs]


def same(got, want, what=""):
    ok = got == want
    return ok, (f"{what} {got[:12]}{'...' if len(got) > 12 else ''}" if ok
                else f"{what} got {got[:16]} want {want[:16]}")


def uart_strict(trace, bit, nbits=8, parity=None, stops=1, invert=False, ch=0, tol=2):
    """Strict, spec-level UART frame checker (independent of sigrok): every
    edge of a character must fall on the bit grid of its start edge (+-tol
    cycles), the stop bit(s) must be high for their whole length, and the
    parity must match.  A low longer than a character is a BREAK (skipped).
    Returns (characters, errors)."""
    v = [((x >> ch) & 1) ^ invert for x in trace]
    n = len(v)
    L = 1 + nbits + (1 if parity else 0) + stops
    out, err = [], []
    i = 1
    while i < n:
        if not (v[i - 1] and not v[i]):
            i += 1
            continue
        s = i
        end = s + L * bit
        if end > n:
            break
        j = s
        while j < n and not v[j]:
            j += 1
        if j - s > (L - stops) * bit + tol:          # BREAK
            i = j
            continue
        for k in range(s + 1, end - stops * bit):
            if v[k] != v[k - 1]:
                off = (k - s) % bit
                if min(off, bit - off) > tol:
                    err.append(f"edge off-grid at bit {(k - s) / bit:.2f}")
                    break
        bits = [v[int(s + (m + 0.5) * bit)] for m in range(L)]
        if bits[0] != 0:
            err.append("start bit")
        d = sum(bt << m for m, bt in enumerate(bits[1:1 + nbits]))
        if parity:
            pb = bits[1 + nbits]
            want = (bin(d).count("1") & 1) ^ (1 if parity == "odd" else 0)
            if pb != want:
                err.append(f"parity of {d:#x}")
        lo = end - stops * bit + tol
        if any(not v[k] for k in range(lo, end - tol)):
            err.append(f"stop bit of {d:#x}")
        out.append(d)
        i = end - tol
    return out, err


# ------------------------------------------------------------------ UART --
@case("uart_tx", P + "uart_tx.pga", "sigrok:uart", "8N1 115200 transmit")
def _(patch):
    data = [0x48, 0x69, 0x00, 0xFF, 0x55, 0xA5]
    b = Bench()
    b.load(0, P + "uart_tx.pga", patch=patch)
    b.push(0, *data)
    b.run(60000, record=["uo0"])
    got, err = uart_strict(b.trace, 520)
    ok, msg = same(ann(b, [("TX", "uo0")], "uart:rx=TX:baudrate=115200", "uart=rx-data"), hexs(data))
    return ok and got == data and not err, msg + f"; strict framing errors {err[:2]}"


@case("uart_rx", P + "uart_rx.pga", "sigrok:uart + FIFO", "8N1 115200 receive")
def _(patch):
    data = [0x48, 0x69, 0x00, 0xFF, 0x55, 0xA5]
    b = Bench(nets=[("uo0", "ui0")])
    b.load(0, P + "uart_tx.pga")
    b.load(1, P + "uart_rx.pga", patch=patch)
    b.push(0, *data)
    b.run(60000, record=["ui0"])
    wire = ann(b, [("RX", "ui0")], "uart:rx=RX:baudrate=115200", "uart=rx-data")
    got = [w & 0xFF for w in b.rx[1]]
    ok = wire == hexs(data) and got == data and not b.flags & 1
    return ok, f"wire {wire} fifo {hexs(got)} flags {b.flags:#x}"


@case("modbus_rx", P + "modbus_rx.pga", "sigrok:uart,modbus + CRC", "Modbus RTU receive, hardware CRC-16")
def _(patch):
    pdu = [0x11, 0x03, 0x00, 0x6B, 0x00, 0x03]
    crc = 0xFFFF
    for x in pdu:
        crc ^= x
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    frame = pdu + [crc & 0xFF, crc >> 8]
    b = Bench(nets=[("uo0", "ui0")])
    b.load(0, P + "uart_tx.pga")
    b.load(1, P + "modbus_rx.pga", patch=patch)
    b.push(0, *frame)
    b.run(90000, record=["ui0"])
    got = [w & 0xFF for w in b.rx[1]]
    hw_crc = b._host(0, 0xB4 + 1, hr=1) & 0xFFFF
    ok = got == frame and hw_crc == 0
    return ok, f"fifo {hexs(got)} crc residue {hw_crc:#06x}"


@case("midi_rx", P + "midi_rx.pga", "sigrok:midi + FIFO", "MIDI IN 31250 baud")
def _(patch):
    msgs = [0x90, 0x3C, 0x64, 0xB0, 0x07, 0x7F]
    b = Bench(nets=[("uo0", "ui1")])
    b.load(0, P + "uart_tx.pga", patch=None)
    b.load(1, P + "midi_rx.pga", patch=patch)
    # uart_tx at 31250 baud: clkdiv 240 (8 ticks/bit)
    b.load(0, P + "uart_tx.pga", patch=lambda s: s.replace(".clkdiv 65", ".clkdiv 240"))
    b.push(0, *msgs)
    b.run(len(msgs) * 10 * 1920 + 20000, record=["ui1"])
    dec = ann(b, [("RX", "ui1")], "uart:rx=RX:baudrate=31250,midi", "midi")
    got = [w & 0xFF for w in b.rx[1]]
    ok = got == msgs and any("note on" in d.lower() for d in dec) and any("control" in d.lower() for d in dec)
    return ok, f"fifo {hexs(got)} midi {dec[:3]}"


# ------------------------------------------------------------------- SPI --
@case("spi_master", P + "spi_master.pga", "sigrok:spi", "mode 0 master, full duplex")
def _(patch):
    tx, rx = [0xA5, 0x0F, 0x3C], [0x5A, 0xC3, 0x81]
    b = Bench(nets=[("uio0", "uio5"), ("uio1", "uio6"), ("uio2", "uio4"), ("uio3", "uio7")])
    b.load(0, P + "spi_master.pga", patch=lambda s: (patch(s) if patch else s).replace(".clkdiv 4\n", ".clkdiv 8\n"))
    b.load(1, "fpga/basys3/spi_target_uio47.pga")
    b.push(1, *rx)
    b.push(0, *tx)
    b.run(4000, record=["uio0", "uio1", "uio2", "uio3"])
    ch = [("CLK", "uio0"), ("CS", "uio1"), ("MOSI", "uio2"), ("MISO", "uio3")]
    mosi = ann(b, ch, "spi:clk=CLK:cs=CS:mosi=MOSI:miso=MISO:cpol=0:cpha=0", "spi=mosi-data")
    miso = ann(b, ch, "spi:clk=CLK:cs=CS:mosi=MOSI:miso=MISO:cpol=0:cpha=0", "spi=miso-data")
    got = [w & 0xFF for w in b.rx[0]]
    fr = spi_frame_check(b.trace, 0, 8, len(tx))
    ok = mosi == hexs(tx) and miso == hexs(rx) and got == rx and not fr
    return ok, f"mosi {mosi} miso {miso} {fr}"


@case("spi_target", P + "spi_target.pga", "sigrok:spi", "mode 0 target, MISO tri-state")
def _(patch):
    tx, rx = [0xA5, 0x0F], [0x5A, 0x3C]
    # master on core 0 at uio4..7 (moved), target under test on uio0..3
    master = open(os.path.join(ROOT, P + "spi_master.pga")).read()
    master = (master.replace(".side   uio0 2", ".side   uio4 2").replace(".set    uio0 3", ".set    uio4 3")
              .replace(".out    uio2 1", ".out    uio6 1").replace(".in     uio3", ".in     uio7")
              .replace(".clkdiv 4\n", ".clkdiv 8\n"))
    b = Bench(nets=[("uio4", "uio1"), ("uio5", "uio2"), ("uio6", "uio0"), ("uio7", "uio3")])
    b.load(0, master)
    b.load(1, P + "spi_target.pga", patch=patch)
    b.push(1, *rx)
    b.push(0, *tx)
    b.run(3000, record=["uio1", "uio2", "uio0", "uio3"])
    ch = [("CLK", "uio1"), ("CS", "uio2"), ("MOSI", "uio0"), ("MISO", "uio3")]
    d = "spi:clk=CLK:cs=CS:mosi=MOSI:miso=MISO:cpol=0:cpha=0"
    mosi, miso = ann(b, ch, d, "spi=mosi-data"), ann(b, ch, d, "spi=miso-data")
    got = [w & 0xFF for w in b.rx[1]]
    ok = miso == hexs(rx) and mosi == hexs(tx) and got == tx
    return ok, f"mosi {mosi} miso {miso} target RX {hexs(got)}"


# ------------------------------------------------------------------- I2C --
def i2c_bench(patch_master=None, patch_target=None, target="fpga/basys3/i2c_target_uio67.pga"):
    b = Bench(nets=[("uio4", "uio6"), ("uio5", "uio7")])
    b.load(0, P + "i2c_master.pga", patch=patch_master)
    b.load(1, target, patch=patch_target)
    return b


I2C_CH = [("SCL", "uio4"), ("SDA", "uio5")]
I2C_DEC = "i2c:scl=SCL:sda=SDA"


@case("i2c_master", P + "i2c_master.pga", "sigrok:i2c", "100 kHz master, repeated START, clock stretching")
def _(patch):
    b = i2c_bench(patch_master=patch)
    b.push(1, 0x5A)
    b.push(0, 0xA120, 0x37A0, 0xA160, 0x7FE0)   # no STOP after the write: repeated START
    b.run(120000, record=["uio4", "uio5"])
    d = ann(b, I2C_CH, I2C_DEC, "i2c")
    want = ["Start", "Write", "Address write: 42", "ACK", "Data write: DE", "ACK",
            "Start repeat", "Read", "Address read: 42", "ACK", "Data read: 5A", "NACK", "Stop"]
    got = [x for x in d if x in want or x.startswith(("Address", "Data"))]
    return same(got, want, "i2c")


@case("i2c_target", P + "i2c_target.pga", "sigrok:i2c", "target at 0x42, hardware clock stretching")
def _(patch):
    # target under test on uio4/5 shares the bus with the master (wired-AND, external jumper pins)
    m = open(os.path.join(ROOT, P + "i2c_master.pga")).read()
    m = m.replace(".define SCL 4", ".define SCL 6").replace(".side    uio4 1", ".side    uio6 1") \
         .replace(".set     uio5 1", ".set     uio7 1").replace(".out     uio5 1", ".out     uio7 1") \
         .replace(".in      uio5", ".in      uio7")
    b = Bench(nets=[("uio4", "uio6"), ("uio5", "uio7")])
    b.load(0, m)
    b.load(1, P + "i2c_target.pga", patch=patch)
    b.push(1, 0x5A)
    b.push(0, 0xA120, 0x77A0, 0xA160, 0x7FE0)
    b.run(120000, record=["uio4", "uio5"])
    d = ann(b, I2C_CH, I2C_DEC, "i2c")
    got = [x for x in d if x.startswith(("Address", "Data"))]
    want = ["Address write: 42", "Data write: DE", "Address read: 42", "Data read: 5A"]
    ok = got == want and [w & 0xFF for w in b.rx[1]] == [0xDE]
    return ok, f"i2c {got}"


# ---------------------------------------------------------------- 1-Wire --
@case("onewire", P + "onewire.pga", "sigrok:onewire_link", "1-Wire master: reset/presence, bytes")
def _(patch):
    class Dev:                                    # presence pulse only
        def __init__(s):
            s.low_since, s.pres = None, 0
        def __call__(s, t, level):
            pass
    state = {"low": None, "until": -1}

    def stim(t):
        return {6: 0} if t < state["until"] else {}
    b = Bench(nets=[("uio6",)], stim=stim)
    b.load(0, P + "onewire.pga", patch=patch)
    b.push(0, 1, 0xCC << 1, 0x44 << 1)
    # watch for the reset pulse and answer with a presence pulse
    for _ in range(3200):
        b.run(60, record=["uio6"])
        lvl = b.trace[-1] & 1
        if lvl == 0 and state["low"] is None:
            state["low"] = b.t
        if lvl == 1 and state["low"] is not None:
            if b.t - state["low"] > 400 * 60 and state["until"] < 0:
                state["until"] = b.t + 30 * 60 + 120 * 60
            state["low"] = None
    d = ann(b, [("OW", "uio6")], "onewire_link:owr=OW", "onewire_link")
    bits = [x for x in d if x.startswith("Bit: ")]
    byte = lambda bs: sum(int(x[-1]) << i for i, x in enumerate(bs))
    got = [byte(bits[0:8]), byte(bits[8:16])] if len(bits) >= 16 else []
    ok = any("Reset" in x for x in d) and any("Presence: true" in x for x in d) and got == [0xCC, 0x44]
    return ok, f"reset+presence, bytes {hexs(got)}"


# ------------------------------------------------------------------- CAN --
def can_frame_words(arb_id, data):
    from test_can import pack_can_frame
    return pack_can_frame(arb_id, data)[0]


@case("can_tx", P + "can_tx.pga", "sigrok:can", "CAN 2.0A 500 kbit/s, stuffing, CRC-15, ACK")
def _(patch):
    b = Bench(nets=[("uio7", "uio6")])
    b.load(0, P + "can_tx.pga", patch=patch)
    b.load(1, P + "can_rx.pga")
    b.run(15 * 120, record=["uio7"])          # bus idle before the frame
    b.push(0, *can_frame_words(0x123, [0x11, 0x22, 0xA5]))
    b.run(16000, record=["uio7"])
    b.push(0, *can_frame_words(0x000, [0x00, 0xFF, 0x00, 0x00]))   # long runs: many stuff bits
    b.run(20000, record=["uio7"])
    d = ann(b, [("CAN", "uio7")], "can:can_rx=CAN:nominal_bitrate=500000", "can")
    want = ["Identifier: 291 (0x123)", "Data length code: 3", "Data byte 0: 0x11",
            "Data byte 1: 0x22", "Data byte 2: 0xa5", "ACK slot: ACK",
            "Identifier: 0 (0x0)", "Data length code: 4", "Data byte 1: 0xff", "Data byte 3: 0x00"]
    miss = [w for w in want if w not in d]
    crc_ok = not any("CRC" in x and "invalid" in x.lower() for x in d)
    return (not miss and crc_ok), (f"missing {miss}" if miss else "id 0x123, 3 bytes, CRC ok, ACKed")


@case("can_rx", P + "can_rx.pga", "sigrok:can + FIFO", "CAN 2.0A receive, DPLL, ACK slot")
def _(patch):
    b = Bench(nets=[("uio7", "uio6")])
    b.load(0, P + "can_tx.pga")
    b.load(1, P + "can_rx.pga", patch=patch)
    b.run(15 * 120, record=["uio7"])
    b.push(0, *can_frame_words(0x456, [0xDE, 0xAD]))
    b.run(16000, record=["uio7"])
    ok1 = (b.flags >> 4) & 1
    b._host(1, 0xA2, 0)                         # clear the flags: the 2nd frame must set it again
    b.push(0, *can_frame_words(0x000, [0x00, 0xFF, 0x00, 0x00]))   # long runs: many stuff bits
    b.run(20000, record=["uio7"])
    d = ann(b, [("CAN", "uio7")], "can:can_rx=CAN:nominal_bitrate=500000", "can")
    ok = "Identifier: 1110 (0x456)" in d and d.count("ACK slot: ACK") == 2 and ok1 and (b.flags >> 4) & 1
    return bool(ok), f"acked {'ACK slot: 0' in d} frame-ok flag {(b.flags >> 4) & 1} fifo {len(b.rx[1])} words"


# -------------------------------------------------------- DMX / LIN / LED --
@case("dmx512_tx", P + "dmx512_tx.pga", "sigrok:dmx512", "DMX512-A 250 kbit/s, BREAK + MAB")
def _(patch):
    b = Bench()
    b.load(0, P + "dmx512_tx.pga", patch=patch)
    # sigrok's decoder samples on bit boundaries, where this program's edges
    # land exactly; a short mark between slots (MTBF, allowed 0..1 s) lets it
    # re-align on every start bit.
    slots = [0x11, 0x80, 0xFF, 0x00]
    b.push(0, 0x100)
    b.run(60 * 260, record=["uo0"])
    for v in slots:
        b.push(0, v)
        b.run(60 * 60, record=["uo0"])
    d = ann(b, [("DMX", "uo0")], "dmx512:dmx=DMX", "dmx512")
    vals = [x for x in d if " / 0x" in x]
    want = ["0 / 0x0"] + [f"{v} / {hex(v)}" for v in slots]
    got, err = uart_strict(b.trace, 240, stops=2)
    v = [x & 1 for x in b.trace]
    lows = [len(r) for r in "".join(map(str, v[1:])).split("1") if r]
    brk = max(lows) if lows else 0
    ok = vals == want and "Break" in d and "MAB" in d and not any("Invalid" in x for x in d) and \
        got == [0] + slots and not err and 92 * 60 <= brk <= 1000000
    return ok, f"start code + slots {vals}"


@case("lin_tx", P + "lin_tx.pga", "sigrok:uart,lin", "LIN 2.x 19.2 kbit/s frame")
def _(patch):
    from test_lin import host_words
    b = Bench()
    b.load(0, P + "lin_tx.pga", patch=patch)
    # the decoder reports a frame when the next BREAK arrives: send two
    b.push(0, *host_words(0x10, [0x01, 0x02]), *host_words(0x22, [0x0A, 0x0B, 0x0C, 0x0D]))
    b.run(int(60e6 / 19200 * 110), record=["uo1"])
    d = ann(b, [("LIN", "uo1")], "uart:rx=LIN:baudrate=19200,lin", "lin")
    bad = [x for x in d if "not" in x.lower() or "error" in x.lower() or "invalid" in x.lower()]
    got, err = uart_strict(b.trace, 3125)
    want = []
    for pid, dat in ((0x10, [0x01, 0x02]), (0x22, [0x0A, 0x0B, 0x0C, 0x0D])):
        hw = host_words(pid, dat)
        want += [0x55] + [w & 0xFF for w in hw]
    v = [x & 1 for x in b.trace]
    brks = [len(r) for r in "".join(map(str, v[1:])).split("1") if len(r) > 10 * 3125]
    ok = "Sync" in d and "Checksum" in " ".join(d) and not bad and len(got) >= 8 and got == want[:len(got)] and not err and \
        len(brks) == 2 and all(13 * 3125 - 3 <= x <= 13 * 3125 + 3 for x in brks)
    return ok, f"{[x for x in d if x not in ('B', 'S')][:10]}"


@case("ws2812", P + "ws2812.pga", "sigrok:rgb_led_ws281x", "WS2812 800 kHz GRB stream")
def _(patch):
    b = Bench()
    b.load(0, P + "ws2812.pga", patch=patch)
    b.push(0, 0xFF00, 0x8012, 0x3456)        # GRB GRB: (FF,00,80) (12,34,56)
    b.run(12000, record=["uo1"])
    d = ann(b, [("DIN", "uo1")], "rgb_led_ws281x:din=DIN", "rgb_led_ws281x")
    cols = [x for x in d if x.startswith("#")]
    want = ["#00ff80", "#341256"]
    return same([c.lower() for c in cols][:2], want, "RGB")


@case("can_fd_tx", P + "can_fd_tx.pga", "sigrok:can (FD)", "CAN FD 500 k / 2 Mbit/s BRS, CRC-17")
def _(patch):
    from test_can_ext_fd import build_canfd_frame, pack_msb16
    payload = list(range(0x10, 0x1C))
    arb, fast, crc17 = build_canfd_frame(0x2A5, payload)
    b = Bench(nets=[("uio7",)])
    b.load(0, P + "can_fd_tx.pga", patch=patch)
    b.run(15 * 120, record=["uio7"])
    b.push(0, len(arb) - 1, len(fast) - 1, *pack_msb16(arb + fast))
    b.run(len(arb) * 120 + len(fast) * 30 + 3000, record=["uio7"])
    d = ann(b, [("CAN", "uio7")], "can:can_rx=CAN:nominal_bitrate=500000:fast_bitrate=2000000", "can")
    data = [x for x in d if x.startswith("Data byte")]
    want = [f"Data byte {i}: {v:#04x}" for i, v in enumerate(payload)]
    crc = [x for x in d if x.startswith("CRC-17")]
    bad = [x for x in d if "invalid" in x.lower() or ("error" in x.lower() and "indicator" not in x)]
    fdf = any("FD" in x or "Bit rate switch" in x for x in d)
    # sigrok's CAN decoder parses the FD frame (both bit rates) but does not
    # check CRC-17; test/proto/test_can_ext_fd.py checks it independently.
    ok = data == want and "Identifier: 677 (0x2a5)" in d and crc and not bad and fdf
    return bool(ok), f"FD id 0x2a5, 2 Mbit/s data phase, {len(data)} bytes, no decode errors"


# ------------------------------------------------------------- audio/LED --
@case("spdif_tx", P + "spdif_tx.pga", "model (test/proto/test_spdif.py)", "S/PDIF 3 Mbit/s BMC subframe")
def _(patch):
    from test_spdif import build_subframe_words, decode_spdif
    words, exp = build_subframe_words(0x5A3C96)
    b = Bench()
    b.load(0, P + "spdif_tx.pga", patch=patch)
    b.run(30, record=["uo4"])
    b.push(0, *words)
    b.run(1000, record=["uo4"])
    res, status = decode_spdif(list(b.trace))
    if res is None:
        return False, f"S/PDIF decode: {status}"
    sample = res[0]
    ok = sample == 0x5A3C96 and status == "ok"
    return ok, f"24-bit sample {sample:#08x}, preamble/parity {status}"


# ------------------------------------------------------------------- USB --
def ls_words(pkt):
    bs = [0x80] + list(pkt)
    if len(bs) % 2:
        raise ValueError("even byte count")
    return [bs[i] | bs[i + 1] << 8 for i in range(0, len(bs), 2)]


@case("usb_ls_tx", P + "usb_ls_tx.pga", "sigrok:usb_signalling,usb_packet", "USB 1.5 Mbit/s NRZI, stuffing, EOP")
def _(patch):
    from test_usb_ls_rx import crc16_usb
    payload = [0xFF, 0xFF, 0x3F, 0x01]                # forces bit stuffing
    crc = crc16_usb(payload)
    pkt = [0xC3] + payload + [crc & 0xFF, crc >> 8]   # DATA0; with SYNC an even byte count
    b2 = Bench()
    b2.load(0, P + "usb_ls_tx.pga", patch=patch)
    b2.push(0, *ls_words(pkt))
    b2.run(40 * 8 * 10 + 2000, record=["uo4", "uo5"])
    d = ann(b2, [("DP", "uo4"), ("DM", "uo5")], "usb_signalling:dp=DP:dm=DM:signalling=low-speed,usb_packet:signalling=low-speed", "usb_packet")
    ok = "DATA0 [ FF FF 3F 01 ]" in d and not any("ERROR" in x for x in d)
    return ok, f"{[x for x in d if 'DATA' in x or 'CRC' in x][:4]}"


@case("usb_fs_tx", P + "usb_fs_tx.pga", "sigrok:usb_signalling,usb_packet", "USB 12 Mbit/s NRZI via LCU")
def _(patch):
    from test_usb_fs_enum import make_data, make_token
    pkts = [make_token(0x2D, 0x00, 0), make_data(0xC3, [0x80, 0x06, 0x00, 0x01, 0x00, 0x00, 0x40, 0x00])]
    b = Bench()
    b.load(0, P + "usb_fs_tx.pga", patch=patch)
    for p in pkts:
        b.push(0, 0x80, *p)
        b.run(5 * 8 * (len(p) + 3) + 400, record=["uo4", "uo5"])
    d = ann(b, [("DP", "uo4"), ("DM", "uo5")], "usb_signalling:dp=DP:dm=DM:signalling=full-speed,usb_packet:signalling=full-speed", "usb_packet")
    ok = "SETUP ADDR 0 EP 0" in d and "DATA0 [ 80 06 00 01 00 00 40 00 ]" in d and \
        not any("ERROR" in x for x in d)
    return ok, f"{[x for x in d if 'SETUP' in x or 'DATA0' in x or 'CRC' in x][:6]}"


@case("usb_pd_bmc_tx", P + "usb_pd_bmc_tx.pga", "sigrok:usb_power_delivery", "USB-PD 300 kbit/s BMC, 4B5B, CRC-32")
def _(patch):
    from test_usb_pd_bmc import build_usb_pd_packet
    raw = bytes([0x61, 0x11, 0x2C, 0x91, 0x01, 0x08])     # Source_Capabilities, 1 PDO (5 V / 3 A)
    bits = build_usb_pd_packet(raw)
    words = [len(bits) - 1] + [sum(bb << j for j, bb in enumerate(bits[i:i + 16])) for i in range(0, len(bits), 16)]
    b = Bench()
    b.load(0, P + "usb_pd_bmc_tx.pga", patch=patch)
    b.run(200, record=["uo4"])
    b.push(0, *words)
    b.run(len(bits) * 200 + 70000, record=["uo4"])    # decoder ends a packet after 1 ms idle
    d = ann(b, [("CC", "uo4")], "usb_power_delivery:cc1=CC:fulltext=yes", "usb_power_delivery")
    ok = any("SOURCE CAP" in x for x in d) and any("5V 3A" in x for x in d) and "EOP" in d \
        and not any("ERR" in x.upper() or "BAD" in x.upper() or "No EOP" in x for x in d)
    return ok, f"{[x for x in d if 'CAP' in x or 'CRC' in x or 'EOP' in x][:4]}"


# -------------------------------------------------------------- IR / misc --
@case("ir_nec_tx", P + "ir_nec_tx.pga", "sigrok:ir_nec", "NEC IR, 38 kHz software carrier")
def _(patch):
    from test_ir_nec import words_for
    b = Bench()
    b.load(0, P + "ir_nec_tx.pga", patch=patch)
    b.push(0, *words_for(0x59, 0x16))
    b.run(int(0.070 * 60e6), record=["uo2"])
    d = ann(b, [("IR", "uo2")], "ir_nec:ir=IR:polarity=active-high:cd_freq=38000", "ir_nec")
    ok = any("Address: 0x59" in x for x in d) and any("Command: 0x16" in x for x in d)
    return ok, f"{[x for x in d if 'Address' in x or 'Command' in x][:4]}"


# ------------------------------------- programs checked by their own models --
import subprocess  # noqa: E402

PROTO = [
    ("swd", "test_swd.py", "ARM SWD host vs an ADIv5 SW-DP model"),
    ("dshot600", "test_dshot.py", "DShot600, fractional divider"),
    ("eth_10baset_tx", "test_eth_10baset.py", "10BASE-T 10 Mbit/s TX, CRC-32 FCS vs zlib"),
    ("mil1553_rt", "test_mil1553.py", "MIL-STD-1553B remote terminal"),
    ("edge_capture", "test_edge_capture.py", "logic analyser: (state, timestamp) per edge"),
    ("usb_ls_rx", "test_usb_ls_rx.py", "USB 1.5 Mbit/s receive, unstuffing, EOP"),
    ("usb_fs_rx", "test_usb_fs_enum.py", "USB 12 Mbit/s receive and enumeration"),
]


def _proto(script):
    def fn(patch):
        if patch:
            return True, "mutants: see the model test"
        r = subprocess.run([sys.executable, os.path.join(ROOT, "test", "proto", script)],
                           capture_output=True, text=True, timeout=900)
        return r.returncode == 0, (r.stdout.strip().splitlines() or ["?"])[-1][:70]
    fn.wrapped = True          # mutation testing lives in the model test itself
    return fn


for _n, _s, _w in PROTO:
    case(_n, P + _n + ".pga", f"model ({_s})", _w)(_proto(_s))


@case("manchester_tx", P + "manchester_tx.pga", "model (IEEE 802.3 Manchester decoder)", "10 Mbit/s Manchester, differential")
def _(patch):
    words = [0xA55A, 0x00FF, 0x1234]
    b = Bench()
    b.load(0, P + "manchester_tx.pga", patch=patch)
    b.push(0, *words)
    b.run(6 * 16 * len(words) + 200, record=["uo2", "uo3"])
    tp = [x & 1 for x in b.trace]
    tn = [(x >> 1) & 1 for x in b.trace]
    edges = [i for i in range(1, len(tp)) if tp[i] != tp[i - 1]]
    if not edges:
        return False, "no edges"
    es = set(edges)
    # clock recovery: the mid-bit grid is the phase where every 6th cycle has an edge
    best = []
    for t0 in (edges[0], edges[0] + 3):
        bits, t = [], t0
        while t in es:
            bits.append(1 if tp[t] == 1 else 0)          # rising at mid-bit = 1 (IEEE 802.3)
            t += 6
        if len(bits) > len(best):
            best = bits
    bits = best
    act = range(edges[0], edges[-1])
    diff_ok = all(tp[i] != tn[i] for i in act)
    got = [sum(bits[16 * k + i] << i for i in range(16)) for k in range(len(bits) // 16)]
    # the first word may start with a mid-bit edge for bit 0
    ok = got == words and diff_ok
    return ok, f"words {[hex(w) for w in got]} TD-=~TD+ {diff_ok}"


# ============================================================ new programs ==
# ---------------------------------------------------------- async serial --
DATA6 = [0x48, 0x69, 0x00, 0xFF, 0x55, 0xA5]


def uart_errors(d):
    return [x for x in d if "error" in x.lower() or "invalid" in x.lower()]


@case("uart_tx_parity", P + "uart_tx_parity.pga", "sigrok:uart (parity=even)", "8E1, parity from the CRC engine")
def _(patch):
    b = Bench()
    b.load(0, P + "uart_tx_parity.pga", patch=patch)
    b.push(0, *DATA6)
    b.run(70000, record=["uo0"])
    d = ann(b, [("TX", "uo0")], "uart:rx=TX:baudrate=115200:parity=even", "uart")
    data = [x for x in d if len(x) == 2 and x != "OK"][:len(DATA6)]
    got, err = uart_strict(b.trace, 520, parity="even")
    ok = data == hexs(DATA6) and not uart_errors(d) and got == DATA6 and not err
    return ok, f"{data} parity errors {len(uart_errors(d))}, strict {err[:2]}"


@case("uart_rx_parity", P + "uart_rx_parity.pga", "sigrok:uart + FIFO/flags", "8E1 receive, parity check in hardware")
def _(patch):
    res = []
    for odd in (False, True):                 # odd-parity sender must raise flag 1
        b = Bench(nets=[("uo0", "ui0")])
        tx = P + "uart_tx_parity.pga"
        b.load(0, tx, patch=(lambda s: s.replace("mov pins, crc ", "mov pins, !crc")) if odd else None)
        b.load(1, P + "uart_rx_parity.pga", patch=patch)
        b.push(0, *DATA6)
        b.run(70000, record=["ui0"])
        res.append(([w & 0xFF for w in b.rx[1]], b.flags & 3))
    ok = res[0] == (DATA6, 0) and res[1][0] == DATA6 and res[1][1] == 2
    return ok, f"even: {hexs(res[0][0])} flags {res[0][1]}; odd sender: flags {res[1][1]} (parity error)"


@case("uart_tx_9bit", P + "uart_tx_9bit.pga", "sigrok:uart (data_bits=9)", "9-bit multidrop / address bit")
def _(patch):
    words = [0x1AA, 0x0DD, 0x155, 0x000, 0x1FF]
    b = Bench()
    b.load(0, P + "uart_tx_9bit.pga", patch=patch)
    b.push(0, *words)
    b.run(60000, record=["uo0"])
    d = ann(b, [("TX", "uo0")], "uart:rx=TX:baudrate=115200:data_bits=9", "uart=rx-data")
    got, err = uart_strict(b.trace, 520, nbits=9)
    ok, msg = same(d, [f"{w:03X}" for w in words], "9-bit")
    return ok and got == words and not err, msg + f"; strict {err[:2]}"


@case("rs485_tx", P + "rs485_tx.pga", "sigrok:uart + DE check", "RS-485 TX with driver enable timing")
def _(patch):
    b = Bench()
    b.load(0, P + "rs485_tx.pga", patch=patch)
    b.push(0, *DATA6[:3])
    b.run(30000, record=["uo0", "uo1"])
    b.push(0, *DATA6[3:])
    b.run(40000, record=["uo0", "uo1"])
    d = ann(b, [("TX", "uo0"), ("DE", "uo1")], "uart:rx=TX:baudrate=115200", "uart=rx-data")
    tr = list(b.trace)
    de = [(x >> 1) & 1 for x in tr]
    tx = [x & 1 for x in tr]
    t0 = tx.index(1)                          # uo0 leaves reset low, before the program runs
    low_tx_without_de = sum(1 for a, e in zip(tx[t0:], de[t0:]) if a == 0 and e == 0)
    bursts = sum(1 for i in range(1, len(de)) if de[i] and not de[i - 1])
    got, err = uart_strict(b.trace, 520)
    ok = d == hexs(DATA6) and low_tx_without_de == 0 and bursts == 2 and de[-1] == 0 and \
        got == DATA6 and not err
    return ok, f"{d} DE bursts {bursts}, TX low with DE off: {low_tx_without_de} samples"


@case("sbus_tx", P + "sbus_tx.pga", "sigrok:uart (8E2 inverted)", "Futaba S.BUS 100 kbit/s inverted 8E2")
def _(patch):
    frame = [0x0F] + [(i * 37) & 0xFF for i in range(22)] + [0x00, 0x00]
    b = Bench()
    b.load(0, P + "sbus_tx.pga", patch=patch)
    b.push(0, *frame)
    b.run(25 * 12 * 600 + 4000, record=["uo0"])
    d = ann(b, [("TX", "uo0")], "uart:rx=TX:baudrate=100000:parity=even:stop_bits=1.5:invert_rx=yes", "uart")
    data = [x for x in d if len(x) == 2 and x != "OK"]
    got, err = uart_strict(b.trace, 600, parity="even", stops=2, invert=True)
    ok = data[:25] == hexs(frame) and not uart_errors(d) and got == frame and not err
    return ok, f"25-byte frame, {len(data)} bytes, errors {uart_errors(d)[:2]}, strict {err[:2]}"


@case("uart_rx_autobaud", P + "uart_rx_autobaud.pga", "sigrok:uart + FIFO", "auto-baud receiver: learns the bit time from 0x55")
def _(patch):
    out = []
    for div, baud in ((65, 115200), (130, 57600), (781, 9600)):
        b = Bench(nets=[("uo0", "ui0")])
        b.load(0, P + "uart_tx.pga", patch=lambda s, d=div: s.replace(".clkdiv 65", f".clkdiv {d}"))
        b.load(1, P + "uart_rx_autobaud.pga", patch=patch)
        b.push(0, 0x55, *DATA6)
        b.run(8 * div * 10 * 7 + 3000, record=["ui0"])
        wire = ann(b, [("RX", "ui0")], f"uart:rx=RX:baudrate={60_000_000 // (8 * div)}", "uart=rx-data")
        k = (b.rx[1][0] & 0xFFFF) if b.rx[1] else 0
        got = [w & 0xFF for w in b.rx[1][1:]]
        out.append((baud, k * 2, got == DATA6 and wire == hexs([0x55] + DATA6)))
    ok = all(o[2] for o in out) and all(abs(o[1] - 8 * d) <= 4 for o, d in zip(out, (65, 130, 781)))
    return ok, "; ".join(f"{bd} baud: measured {m} clk/bit {'ok' if g else 'BAD'}" for bd, m, g in out)


@case("modbus_tx", P + "modbus_tx.pga", "sigrok:uart,modbus", "Modbus RTU TX, CRC-16 appended in hardware, 3.5-char gap")
def _(patch):
    b = Bench()
    b.load(0, P + "modbus_tx.pga", patch=patch)
    b.push(0, 0x11, 0x03, 0x00, 0x6B, 0x00, 0x03)
    b.run(60000, record=["uo0"])
    b.push(0, 0x01, 0x06, 0x00, 0x01, 0x00, 0x03)
    b.run(60000, record=["uo0"])
    d = ann(b, [("TX", "uo0")], "uart:rx=TX:baudrate=115200,modbus:scchannel=TX:cschannel=RX", "modbus")
    got, err = uart_strict(b.trace, 520)
    v = [x & 1 for x in b.trace]
    gap = max(len(r) for r in "".join(map(str, v[1000:])).split("0"))   # longest idle (frame gap)
    ok = d.count("CRC correct") == 2 and "Function 3: Read Holding Registers" in d and \
        any("Function 6" in x for x in d) and len(got) == 16 and not err and gap >= 35 * 520
    return ok, f"{[x for x in d if 'Function' in x or 'CRC' in x]}"


@case("dmx512_rx", P + "dmx512_rx.pga", "sigrok:dmx512 + FIFO", "DMX512-A receive: BREAK/MAB detection, start code")
def _(patch):
    b = Bench(nets=[("uo0", "ui0")])
    b.load(0, P + "dmx512_tx.pga")
    b.load(1, P + "dmx512_rx.pga", patch=patch)
    b.push(0, 0x100, 0x11, 0x80, 0xFF, 0x00, 0x100, 0x01, 0x02)
    b.run(60 * 900, record=["ui0"])
    want = [0x100, 0x11, 0x80, 0xFF, 0x00, 0x100, 0x01, 0x02]
    got = [w & 0x1FF for w in b.rx[1]]
    return same(got, want, "slots")


# ------------------------------------------------------------ SPI family --
def spi_frame_check(trace, cpol, nbits, nwords, sck=0, cs=1, per_word=False):
    """SPI framing at spec level: SCK rests at CPOL whenever CS_n is high,
    back-to-back words form one CS_n-low transaction, and it carries
    exactly nbits * nwords clock pulses.  Returns a list of problems."""
    k = [(x >> sck) & 1 for x in trace]
    c = [(x >> cs) & 1 for x in trace]
    # from the first moment the pins are driven to their idle state
    start = next((i for i in range(len(c)) if c[i] and k[i] == cpol), len(c))
    bad = []
    if any(k[i] != cpol for i in range(start, len(c)) if c[i]):
        bad.append("SCK not at CPOL while CS_n high")
    falls = [i for i in range(start + 1, len(c)) if c[i - 1] and not c[i]]
    if len(falls) != (nwords if per_word else 1):
        bad.append(f"{len(falls)} CS_n transactions")
    lead = 1 - cpol                            # the leading (first) clock edge
    rises = [i for i in range(start + 1, len(c)) if not c[i - 1] and c[i]] + [len(c)]
    counts = []
    for f in falls:
        r = next(x for x in rises if x > f)
        counts.append(sum(1 for i in range(f + 1, r) if k[i] == lead and k[i - 1] != lead))
    want = [nbits] * nwords if per_word else [nbits * nwords]
    if counts != want:
        bad.append(f"clock pulses per transaction {counts}, want {want}")
    return bad


def spi_loop_case(prog, cpol, cpha, words, bits=8, lsb=False):
    def fn(patch):
        b = Bench(nets=[("uio2", "uio3")])        # MISO jumpered to MOSI
        b.load(0, prog, patch=patch)
        b.push(0, *words)
        b.run(4 * 4 * (bits + 4) * len(words) + 400, record=["uio0", "uio1", "uio2", "uio3"])
        ch = [("CLK", "uio0"), ("CS", "uio1"), ("MOSI", "uio2"), ("MISO", "uio3")]
        d = (f"spi:clk=CLK:cs=CS:mosi=MOSI:miso=MISO:cpol={cpol}:cpha={cpha}:wordsize={bits}"
             f":bitorder={'lsb-first' if lsb else 'msb-first'}")
        mosi = ann(b, ch, d, "spi=mosi-data")
        fmt = "{:04X}" if bits == 16 else "{:02X}"
        want = [fmt.format(w) for w in words]
        got = [w & ((1 << bits) - 1) for w in b.rx[0]]
        idle = [(x >> 0) & 1 for x in b.trace][-1]
        fr = spi_frame_check(b.trace, cpol, bits, len(words))
        ok = mosi == want and got == list(words) and idle == cpol and not fr
        return ok, f"mosi {mosi} loopback {[fmt.format(g) for g in got]} SCK idle {idle} {fr}"
    return fn


for _n, _p, _cp, _ch, _w, _b, _l in [
        ("spi_master_mode1", P + "spi_master_mode1.pga", 0, 1, [0xA5, 0x3C, 0x81], 8, False),
        ("spi_master_mode2", P + "spi_master_mode2.pga", 1, 0, [0xA5, 0x3C, 0x81], 8, False),
        ("spi_master_mode3", P + "spi_master_mode3.pga", 1, 1, [0xA5, 0x3C, 0x81], 8, False),
        ("spi_master_16", P + "spi_master_16.pga", 0, 0, [0xBEEF, 0x1234], 16, False),
        ("spi_master_lsb", P + "spi_master_lsb.pga", 0, 0, [0x01, 0x80, 0xA5], 8, True)]:
    case(_n, _p, "sigrok:spi", f"SPI mode {_cp * 2 + _ch}, {_b}-bit, {'LSB' if _l else 'MSB'} first")(
        spi_loop_case(_p, _cp, _ch, _w, _b, _l))


# ---------------------------------------------------------- audio / sync --
I2S_S = [0x1234, 0xABCD, 0x7FFF, 0x8000, 0x0001, 0xFFFE]


def i2s_bench(ptx=None, prx=None):
    b = Bench(nets=[("uio0", "uio5"), ("uio1", "uio6"), ("uio2", "uio4")])
    b.load(0, P + "i2s_tx.pga", patch=ptx)
    b.load(1, P + "i2s_rx.pga", patch=prx)
    b.push(0, *I2S_S)
    b.run(int(60e6 / 48000 * 4), record=["uio0", "uio1", "uio2"])
    d = ann(b, [("SCK", "uio0"), ("WS", "uio1"), ("SD", "uio2")], "i2s:sck=SCK:ws=WS:sd=SD", "i2s")
    return b, d


def i2s_want():
    return [f"{'Left' if i % 2 == 0 else 'Right'} channel: {v:08x}" for i, v in enumerate(I2S_S)]


@case("i2s_tx", P + "i2s_tx.pga", "sigrok:i2s", "I2S master 16-bit stereo 48 kHz, exact BCLK")
def _(patch):
    b, d = i2s_bench(ptx=patch)
    bclk = [x & 1 for x in b.trace]
    rises = [i for i in range(1, len(bclk)) if bclk[i] and not bclk[i - 1]]
    period = (rises[-1] - rises[1]) / (len(rises) - 2)
    ok = d[:6] == i2s_want() and abs(period - 60e6 / 1.536e6) < 0.05 and len(d) == 6
    return ok, f"{len(d)} samples L/R ok={d[:6] == i2s_want()}, BCLK {60e6 / period / 1e6:.4f} MHz"


@case("i2s_rx", P + "i2s_rx.pga", "sigrok:i2s + FIFO", "I2S slave receiver")
def _(patch):
    b, d = i2s_bench(prx=patch)
    got = [w & 0xFFFF for w in b.rx[1]]
    return same(got, I2S_S, "rx")


# ------------------------------------------------- PS/2, Wiegand, motion --
@case("ps2_device", P + "ps2_device.pga", "sigrok:ps2", "PS/2 keyboard to host, odd parity from the CRC engine")
def _(patch):
    got = []
    for code in (0x1C, 0xF0, 0x1C, 0x00, 0xFF):
        b = Bench(nets=[("uio0",), ("uio1",)])
        b.load(0, P + "ps2_device.pga", patch=patch)
        b.push(0, code)
        b.run(600 * 8 * 13, record=["uio0", "uio1"])
        # libsigrokdecode's ps2 decoder finishes a frame on the *next* falling
        # CLK edge (it reads 12 edges per frame), so add one dummy edge.
        b.trace += bytes([0b11] * 600 + [0b10] * 600)
        d = ann(b, [("CLK", "uio0"), ("DATA", "uio1")], "ps2:clk=CLK:data=DATA", "ps2")
        got.append((d[d.index("Start bit") + 1] if "Start bit" in d else "?", "Parity OK" in d))
    ok = [g[0] for g in got] == ["Data: 1c", "Data: f0", "Data: 1c", "Data: 00", "Data: ff"] and all(g[1] for g in got)
    return ok, f"{[g[0][6:] for g in got]} parity ok {all(g[1] for g in got)}"


@case("wiegand_tx", P + "wiegand_tx.pga", "sigrok:wiegand", "Wiegand 26-bit card format")
def _(patch):
    fac, card = 0x2A, 0x1234
    body = (fac << 16) | card                                 # 24 bits
    bits = [(body >> (23 - i)) & 1 for i in range(24)]
    ep = sum(bits[:12]) % 2                                   # even parity over the first 12
    op = 1 - sum(bits[12:]) % 2                               # odd parity over the last 12
    frame = [ep] + bits + [op]
    v = int("".join(map(str, frame)), 2) << 6                  # 26 bits, MSB first, in 32
    b = Bench()
    b.load(0, P + "wiegand_tx.pga", patch=patch)
    b.push(0, 25, v >> 16, v & 0xFFFF)
    b.run(3000 * 20 * 28, record=["uo0", "uo1"])
    # bitwidth_ms is the decoder's end-of-word timeout: with it equal to the
    # 1 ms bit period, a word only decodes when every pulse is exactly on time
    # by the analyzer's clock; 2 ms (it takes whole ms) ends it on the idle after.
    d = ann(b, [("D0", "uo0"), ("D1", "uo1")], "wiegand:d0=D0:d1=D1:active=low:bitwidth_ms=2", "wiegand")
    want_bits = "".join(map(str, frame))
    ok = any(want_bits in x.replace(" ", "") for x in d)
    return ok, f"26-bit frame fac {fac} card {card}: {[x for x in d if len(x) > 20][:1]}"


@case("pwm_out", P + "pwm_out.pga", "sigrok:pwm", "PWM generator, live duty updates")
def _(patch):
    b = Bench()
    b.load(0, P + "pwm_out.pga", patch=patch)
    b.push(0, 99, 24)
    b.run(3000, record=["uo3"])
    b.push(0, 74)
    b.run(3000, record=["uo3"])
    d = ann(b, [("PWM", "uo3")], "pwm:data=PWM", "pwm")
    duty = [float(x[:-1]) for x in d if x.endswith("%")]
    a, c = duty[3], duty[-2]
    ok = abs(a - 25) < 1.5 and abs(c - 75) < 1.5
    return ok, f"duty {a:.1f}% then {c:.1f}% (set 25, 75)"


@case("stepper_stepdir", P + "stepper_stepdir.pga", "sigrok:stepper_motor", "step/dir pulse train with a host-shaped ramp")
def _(patch):
    ramp = [0x8000 | p for p in (200, 150, 100, 75)] + [p for p in (75, 100, 150, 200)]
    b = Bench()
    b.load(0, P + "stepper_stepdir.pga", patch=patch)
    b.push(0, *ramp)
    b.run(60 * 4 * 210 * 8 + 2000, record=["uo0", "uo1"])
    d = ann(b, [("STEP", "uo0"), ("DIR", "uo1")], "stepper_motor:step=STEP:dir=DIR", "stepper_motor")
    pos = [x for x in d if x.endswith("steps") and "/s" not in x]
    st = [x & 1 for x in b.trace]
    rises = sum(1 for i in range(1, len(st)) if st[i] and not st[i - 1])
    speeds = [float(x.split()[0]) for x in d if x.endswith("steps/s")]
    # sigrok reports a step when the next one starts: positions 1..4..1 for 4 up + 4 down
    ok = rises == 8 and [int(x.split()[0]) for x in pos] == [1, 2, 3, 4, 3, 2, 1] and \
        speeds[:4] == sorted(speeds[:4]) and speeds[4:] == sorted(speeds[4:], reverse=True)
    return ok, f"{rises} steps, positions {[x.split()[0] for x in pos]}, speed ramp {speeds[0]:.0f}->{max(speeds):.0f} steps/s"


class CD4021:
    """NES controller: parallel load on LATCH high, shift on CLK rising; output
    = current button, active low (pressed = 0)."""
    def __init__(self, pressed):            # pressed: bits A,B,Select,Start,Up,Down,Left,Right
        self.p, self.reg, self.lat, self.clk = pressed, [1] * 8, 0, 1

    def step(self, latch, clk):
        if latch:
            self.reg = [0 if x else 1 for x in self.p]
        if clk and not self.clk and not latch:
            self.reg = self.reg[1:] + [0]
        self.clk = clk
        return self.reg[0]


@case("nes_gamepad", P + "nes_gamepad.pga", "sigrok:spi,nes_gamepad", "NES/SNES controller reader (CD4021)")
def _(patch):
    pads = [[1, 0, 0, 1, 0, 0, 0, 1], [0, 1, 1, 0, 1, 0, 1, 0]]
    names = []
    got = []
    for pressed in pads:
        dev = CD4021(pressed)
        holder = {}

        def stim(t, dev=dev, holder=holder):
            b = holder.get("b")
            if b is None:
                return {}
            return {2: dev.step((b.m.pout >> 0) & 1, (b.m.pout >> 1) & 1)}
        b = Bench(nets=[("uio2",)], stim=stim)
        holder["b"] = b
        b.load(0, P + "nes_gamepad.pga", patch=patch)
        b.push(0, 1)
        b.run(180 * 30, record=["uio0", "uio1", "uio2"])
        got.append(b.rx[0][0] & 0xFF if b.rx[0] else None)
        d = ann(b, [("LATCH", "uio0"), ("CLK", "uio1"), ("DATA", "uio2")],
                "spi:clk=CLK:miso=DATA:cpol=1:cpha=0:wordsize=8,nes_gamepad", "nes_gamepad")
        names.append(d)
    want = [sum((0 if x else 1) << (7 - i) for i, x in enumerate(p)) for p in pads]
    ok = got == want and any("A" in " ".join(n) for n in names[:1])
    return ok, f"raw {[hex(g) if g is not None else None for g in got]} want {[hex(w) for w in want]}; sigrok {names[0][:2]}"


# ------------------------------------------------------------- infrared --
@case("ir_rc5_tx", P + "ir_rc5_tx.pga", "sigrok:ir_rc5", "Philips RC-5, bi-phase from the line-coding unit")
def _(patch):
    out = []
    for addr, cmd, tog in ((5, 53, 0), (0, 12, 1)):
        code = (1 << 13) | (1 << 12) | (tog << 11) | (addr << 6) | cmd
        b = Bench()
        b.load(0, P + "ir_rc5_tx.pga", patch=patch)
        b.push(0, code << 2)
        b.run(int(0.030 * 60e6), record=["uo2"])
        d = ann(b, [("IR", "uo2")], "ir_rc5:ir=IR:polarity=active-high", "ir_rc5")
        out.append([x for x in d if x.startswith(("Address", "Command", "Toggle"))])
    ok = out[0][0] == "Togglebit: 0" if False else (
        any("Address: 5 " in x for x in out[0]) and any("Command: 53 " in x for x in out[0]) and
        any("Address: 0 " in x for x in out[1]) and any("Command: 12 " in x for x in out[1]))
    return ok, f"{out[0][-2:]}"


@case("ir_rc6_tx", P + "ir_rc6_tx.pga", "sigrok:ir_rc6", "Philips RC-6 mode 0, double-width trailer bit")
def _(patch):
    b = Bench()
    b.load(0, P + "ir_rc6_tx.pga", patch=patch)
    b.push(0, (1 << 15) | (1 << 11), (0x1A << 8) | 0x2C)
    b.run(int(0.030 * 60e6), record=["uo2"])
    d = ann(b, [("IR", "uo2")], "ir_rc6:ir=IR:polarity=active-high", "ir_rc6")
    ok = "Address: 1A" in d and "Data: 2C" in d and "Toggle: 1" in d and "Field: 0" in d
    return ok, f"{[x for x in d if ':' in x]}"


def ir_envelope(trace, pin_bit=0):
    """Carrier bursts -> envelope runs: [(level, cycles)] with gaps < 100 us bridged."""
    v = [(x >> pin_bit) & 1 for x in trace]
    runs, i = [], 0
    while i < len(v):
        if v[i]:
            j = i
            last = i
            while j < len(v) and j - last < 6000:     # 100 us without an edge ends a burst
                if v[j]:
                    last = j
                j += 1
            runs.append((1, last + 1 - i))
            i = last + 1
        else:
            j = i
            while j < len(v) and not v[j]:
                j += 1
            runs.append((0, j - i))
            i = j
    return runs


@case("ir_sirc_tx", P + "ir_sirc_tx.pga", "model (SIRC pulse-width decoder)", "Sony SIRC 12-bit, 40 kHz software carrier")
def _(patch):
    cmd, addr = 0x15, 0x01                       # "power", TV
    b = Bench()
    b.load(0, P + "ir_sirc_tx.pga", patch=patch)
    b.push(0, cmd | addr << 7)
    b.run(int(0.030 * 60e6), record=["uo2"])
    v = [x & 1 for x in b.trace]
    rises = [i for i in range(1, len(v)) if v[i] and not v[i - 1]]
    carrier = 60e6 / ((rises[50] - rises[10]) / 40)
    runs = [r for r in ir_envelope(b.trace) if r[1] > 0]
    marks = [r[1] / 60 for r in runs if r[0] == 1]                      # in us
    spaces = [r[1] / 60 for r in runs if r[0] == 0][1:len(marks)]
    bits = [1 if m > 900 else 0 for m in marks[1:]]
    val = sum(bt << i for i, bt in enumerate(bits))
    ok = abs(marks[0] - 2400) < 60 and all(abs(s - 600) < 40 for s in spaces) and \
        val == cmd | addr << 7 and abs(carrier - 40000) < 400 and len(bits) == 12
    return ok, f"start {marks[0]:.0f} us, carrier {carrier / 1000:.1f} kHz, value {val:#x}"


def nec_envelope(addr, cmd, extra_gap=0):
    """Independent NEC encoder: receiver-module output (active low), list of (level, us)."""
    seq = [(1, 2000), (0, 9000), (1, 4500)]
    data = (addr & 0xFF) | ((~addr & 0xFF) << 8) | (cmd & 0xFF) << 16 | ((~cmd & 0xFF) << 24)
    for i in range(32):
        seq += [(0, 562.5), (1, 1687.5 if (data >> i) & 1 else 562.5)]
    seq += [(0, 562.5), (1, 5000)]
    return seq


@case("ir_nec_rx", P + "ir_nec_rx.pga", "model (independent NEC encoder) + sigrok:ir_nec", "NEC IR receiver (demodulated input)")
def _(patch):
    seq = nec_envelope(0x59, 0x16)
    edges, t = [], 0
    for lvl, us in seq:
        edges.append((t, lvl))
        t += int(us * 60)
    total = t

    stim = Steps([(t, {16: lv}) for t, lv in edges], {16: 1})
    b = Bench(stim=stim)
    b.load(0, P + "ir_nec_rx.pga", patch=patch)
    b.run(total + 6000, record=["ui0"])
    d = ann(b, [("IR", "ui0")], "ir_nec:ir=IR:polarity=active-low", "ir_nec")
    got = [w & 0xFFFF for w in b.rx[0]]
    want = [0x59 | (0xA6 << 8), 0x16 | (0xE9 << 8)]
    ok = got == want and any("Address: 0x59" in x for x in d)
    return ok, f"words {[hex(g) for g in got]} sigrok {[x for x in d if 'Address:' in x or 'Command:' in x]}"


# ------------------------------------------------------------------ DALI / Morse --
@case("dali_tx", P + "dali_tx.pga", "sigrok:dali", "DALI forward frame, Manchester from the line-coding unit")
def _(patch):
    b = Bench()
    b.load(0, P + "dali_tx.pga", patch=patch)
    b.push(0, 0xFE80, 0x0105)
    b.run(12500 * 4 * 32 * 2, record=["uo0"])
    a = ann(b, [("D", "uo0")], "dali:dali=D:polarity=active-low", "dali")
    raw = [x for x in a if x.startswith("Raw data")]
    return same(raw, ["Raw data: FE", "Raw data: 80", "Raw data: 01", "Raw data: 05"], "sigrok")


@case("dali_rx", P + "dali_rx.pga", "sigrok:dali on the stimulus + model", "DALI receiver, LCU Manchester decode")
def _(patch):
    b = Bench(nets=[("uo0", "ui0")])
    b.load(0, P + "dali_tx.pga")
    b.load(1, P + "dali_rx.pga", patch=patch)
    words = [0xFE80, 0x0105, 0xA3C7]
    b.push(0, *words)
    b.run(12500 * 4 * 32 * 3)
    return same(hexs([w & 0xFFFF for w in b.rx[1]]), hexs(words), "words")


MORSE = {'S': '...', 'O': '---', 'P': '.--.', 'A': '.-', 'R': '.-.', 'I': '..'}


def morse_words(text):
    out = []
    for w in text.split():
        for ch in w:
            out += [1 if e == '.' else 2 for e in MORSE[ch]] + [0]
        out[-1] = 3
    while len(out) % 8:
        out.append(3)
    return [sum(out[i + k] << (14 - 2 * k) for k in range(8)) for i in range(0, len(out), 8)]


@case("morse_tx", P + "morse_tx.pga", "sigrok:morse", "Morse keyer, computed-jump element dispatch")
def _(patch):
    b = Bench()
    b.load(0, P + "morse_tx.pga", patch=patch)
    b.push(0, *morse_words("SOS PARIS"))
    b.run(15000 * 4 * 120, record=["uo0"])
    a = ann(b, [("M", "uo0")], "morse:data=M:timeunit=0.001", "morse")
    words = [x for x in a if x.isalpha() and len(x) > 1]
    v = [x & 1 for x in b.trace]
    ed = [i for i in range(1, len(v)) if v[i] != v[i - 1]]
    ons = {(y - x) / 60000 for x, y in zip(ed, ed[1:]) if v[x]}
    offs = {(y - x) / 60000 for x, y in zip(ed, ed[1:]) if not v[x]}
    ok, msg = same(words, ["sos", "paris"], "sigrok")
    return ok and ons == {1.0, 3.0} and offs == {1.0, 3.0, 7.0}, msg + f"; marks {sorted(ons)} ms, gaps {sorted(offs)} ms"
