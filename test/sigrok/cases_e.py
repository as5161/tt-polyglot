"""Cases on the shared bench for the programs that used to be checked only by
their own scripts in test/proto (SWD, DShot600, 10BASE-T, MIL-STD-1553B RT,
edge capture, USB receive).  Same encoders, decoders and device models, but
through Bench, so they also run on the chip's RTL (test/rtl) and are attacked
by the program mutants like every other case.

SPDX-License-Identifier: Apache-2.0
"""
import os
import sys

from runner import case
from polyglot.bench import Bench, Steps

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "proto"))
P = "programs/"


# ------------------------------------------------------------------ SWD --
class SwdBus:
    """Puts the ADIv5 SW-DP model of test/proto/test_swd.py on uio2/uio3."""

    def __init__(s, b, target):
        s.b, s.t, s.clash = b, target, 0

    def __call__(s, t):
        m = s.b.m
        clk = (m.pout >> 2) & 1 if (m.poe >> 2) & 1 else 0
        drives = (m.poe >> 3) & 1
        d = s.t.drive
        if drives and d is not None:
            s.clash += 1
        dio = (m.pout >> 3) & 1 if drives else 1 if d is None else d
        s.t.step(clk, dio)
        d = s.t.drive
        return {} if drives or d is None else {3: d}


@case("swd", P + "swd.pga", "model (ADIv5 SW-DP)", "ARM SWD host vs an ADIv5 SW-DP model")
def _(patch):
    from test_swd import ACK_OK, DPIDR, Host, SwDp, decode

    def run(h):
        b = Bench()
        bus = SwdBus(b, SwDp())
        b.stim = bus
        b.load(0, P + "swd.pga", patch=patch)
        b.push(0, *h.tx)
        b.run(len(h.tx) * 17 * 30 + 4000)
        return decode(h, [w & 0xFFFF for w in b.rx[0]]), bus

    h = Host()                                   # before a line reset the target stays silent
    h.write(8, 0)
    h.xfer(0, 1, 0)
    r0, b0 = run(h)
    h = Host()                                   # DPIDR, power-up handshake
    h.line_reset()
    h.xfer(0, 1, 0)
    h.xfer(0, 0, 8, 0)
    h.xfer(0, 0, 4, 0x50000000)
    h.xfer(0, 1, 4)
    r1, b1 = run(h)
    h = Host()                                   # bad write parity: WDATAERR; ABORT clears it
    h.line_reset()
    h.xfer(0, 1, 0)
    h.xfer(0, 0, 4, 0x50000000, bad_parity=True)
    h.xfer(0, 1, 4)
    h.xfer(0, 0, 0, 1 << 3)
    h.xfer(0, 1, 4)
    r2, b2 = run(h)
    ok = (r0[0][0] == 0b111 and b0.t.no_response == 1
          and r1[0] == (ACK_OK, DPIDR, True) and [a for a, _, _ in r1] == [ACK_OK] * 4
          and r1[-1][1] == 0xF0000000 and r1[-1][2] and b1.t.writes == [(0, 8, 0), (0, 4, 0x50000000)]
          and r2[2][1] == 1 << 7 and r2[4][1] == 0 and not (b0.clash + b1.clash + b2.clash))
    return ok, (f"DPIDR {r1[0][1]:#x}, CTRL/STAT {r1[-1][1]:#x}, bad parity -> {r2[2][1]:#x}, "
                f"ABORT -> {r2[4][1]:#x}, both sides driving: {b0.clash + b1.clash + b2.clash}")


# ------------------------------------------------------------------ DShot600 --
@case("dshot600", P + "dshot600.pga", "model (DShot600 decoder)", "DShot600, fractional divider")
def _(patch):
    from test_dshot import BIT, decode, frame
    cmds = [(0, 0), (48, 0), (1046, 1), (2047, 0), (1, 1)]
    b = Bench()
    b.load(0, P + "dshot600.pga", patch=patch)
    for t, tl in cmds:
        b.push(0, frame(t, tl))
        b.run(24 * BIT, record=["uo2"])
    fr = decode([x & 1 for x in b.trace])
    ok = len(fr) == len(cmds)
    for (t, tl), f in zip(cmds, fr):
        v = sum(x << (15 - i) for i, x in enumerate(f["bits"])) if len(f["bits"]) == 16 else -1
        ones = [h for h, x in zip(f["highs"], f["bits"]) if x]
        zeros = [h for h, x in zip(f["highs"], f["bits"]) if not x]
        ok = ok and v == frame(t, tl) and all(97 <= p <= 103 for p in f["periods"]) and \
            all(71 <= h <= 79 for h in ones) and all(35 <= h <= 40 for h in zeros)
    per = [p for f in fr for p in f["periods"]]
    return ok, f"{len(fr)} frames, CRC and values right: {ok}, bit {min(per) if per else 0}..{max(per) if per else 0} clk (100 = 1.667 us)"


# ------------------------------------------------------------------ 10BASE-T --
def eth_words(frame):
    """Host words for eth_10baset_tx: a frame of 14..59 bytes without padding or FCS."""
    f = bytes(frame)
    pad = f + b"\0" * (len(f) & 1)
    return [len(f) * 8 - 1, (60 - len(f)) * 8 - 1] + [pad[i] | pad[i + 1] << 8 for i in range(0, len(pad), 2)]


@case("eth_10baset_tx", P + "eth_10baset_tx.pga", "model (IEEE 802.3 Manchester decoder, zlib CRC-32)",
      "10BASE-T 10 Mbit/s TX: preamble, padding, CRC-32 on chip")
def _(patch):
    from test_eth_10baset import decode_10baset
    hdr = bytes.fromhex("ffffffffffff 02005e005301 88b5")
    res = []
    for pay in (b"Polyglot 10BASE-T :)", b"odd", b""):
        b = Bench()
        b.stream = True                              # the host streams words 9.. behind the first eight
        b.load(0, P + "eth_10baset_tx.pga", patch=patch)
        b.run(100, record=["uo4", "uo5"])
        b.push(0, *eth_words(hdr + pay))
        b.run(6 * 8 * 72 + 1200, record=["uo4", "uo5"])
        tr = [x & 3 for x in b.trace]
        dec, msg = decode_10baset(tr)
        first = next((i for i, x in enumerate(tr) if x), 0)
        last = max((i for i, x in enumerate(tr) if x), default=0)
        body = (hdr + pay).ljust(60, b"\0")
        # 72 bytes of 6 ticks a bit, then TP_IDL: high for 250 to 350 ns
        idl = last + 1 - first - 72 * 8 * 6
        res.append(dec is not None and dec[0] == body and 15 <= idl <= 21 and tr[last] == 1 and bool(b.flags & 2))
        note = msg
    return all(res), f"64-byte frames with 20, 3 and 0 payload bytes from the host: {res} ({note})"


# ------------------------------------------------------------------ MIL-STD-1553B RT --
@case("mil1553_rt", P + "mil1553_rt.pga", "model (MIL-STD-1553B encoder and decoder)",
      "MIL-STD-1553B remote terminal: answers its commands within 4-12 us")
def _(patch):
    from test_mil1553 import HALF, decode, encode, response_us, steps
    res, lats = [], []
    for rt, msg, bad, answer, want, err in [
            (5, [(1, 0x2C42)], None, (2, 0x2800, 0x1234, 0xFFFF), [(1, 0x2800), (0, 0x1234), (0, 0xFFFF)], 0),
            (21, [(1, 0xA823), (0, 0), (0, 0xFFFF), (0, 0x5555)], None, (0, 0xA800), [(1, 0xA800)], 0),
            (5, [(1, 0x3023), (0, 0), (0, 0xFFFF), (0, 0x5555)], None, (0, 0x2800), None, 0),     # another terminal's
            (5, [(1, 0x2C42)], 0, (0, 0x2800), None, 8),                                             # bad parity
            (5, [(1, 0x2822), (0, 7), (0, 9)], 2, (0, 0x2800), None, 8)]:
        ev, end = steps(encode(msg, bad), 600, 16)
        b = Bench(stim=Steps(ev, {16: 0}))
        b.load(0, P + "mil1553_rt.pga",
               patch=lambda s, rt=rt: (patch or (lambda q: q))(s.replace("RT 1 ", f"RT {rt} ")))
        b.push(0, *answer)
        b.run(end - b.t + 3 * 40 * HALF + 2000, record=["uo4", "uo5"])
        d = decode([x & 3 for x in b.trace])
        good = [w for _, w in msg[:bad]] if bad is not None else [w for _, w in msg]
        ok = [w & 0xFFFF for w in b.rx[0]] == (good if want or bad is not None else good[:1]) and b.flags & 8 == err
        if want:
            ok = ok and isinstance(d, list) and [m[2] for m in d] == [want]
            if ok:
                lats.append(response_us(end - 10, d[0][0] + b.t0))
                ok = 4 <= lats[-1] <= 12
        else:
            ok = ok and d == []
        res.append(ok)
    return all(res), f"transmit, receive with 3 words, another terminal, two parity errors: {res}, response {[round(x, 1) for x in lats]} us"


# ------------------------------------------------------------------ edge capture --
@case("edge_capture", P + "edge_capture.pga", "model (random edges)", "logic analyser: (state, timestamp) per edge")
def _(patch):
    from test_edge_capture import PERIOD, WATCH, stimulus
    slow = Bench.HOST > 100                          # a real host needs time to empty the FIFO
    stim, end = stimulus(1, 120, *((900, 2500) if slow else (12, 400)))
    if slow:                                         # and one burst of three edges 12 clocks apart
        t0 = stim[-1][0] + 4000
        v = stim[-1][1]
        for i in range(3):
            v ^= 1 << i
            stim.append((t0 + 12 * i, v))
        end = t0 + 3000
    b = Bench(stim=Steps([(t, {16 + i: (v >> i) & 1 for i in range(5)}) for t, v in stim], {16 + i: 0 for i in range(5)}))
    b.load(0, P + "edge_capture.pga", patch=patch)
    b.run(end)
    w = [x & 0xFFFF for x in b.rx[0]]
    recs = list(zip(w[0::2], w[1::2]))
    truth, last = [], 0
    for t, v in stim:
        if (v ^ last) & WATCH:
            truth.append((t, v & WATCH))
        last = v
    got = recs[1:]
    ok = len(w) % 2 == 0 and recs[:1] != [] and recs[0][0] == 0 and [s for s, _ in got] == [s for _, s in truth]
    spread = None
    if ok:
        lag = [(ts - t) & 0xFFFF for (_, ts), (t, _) in zip(got, truth)]
        spread = max(lag) - min(lag)
        ok = spread < PERIOD
    return ok, f"{len(got)} records for {len(truth)} edges, time stamps within {spread} clk of each other"


# ------------------------------------------------------------------ USB receive --
def usb_steps(pkts, enc, bit, gap):
    """D+/D- on ui0/ui1 for packets given as symbols (bit 0 = D+, bit 1 = D-)."""
    ev, t, idle = [], 600, enc([0xD2])[-1]
    for p in pkts:
        for sym in enc(p):
            ev.append((t, {16: sym & 1, 17: sym >> 1}))
            t += bit
        t += gap
    return Steps(ev, {16: idle & 1, 17: idle >> 1}), t


def unpack16(words):
    return [x for w in words for x in (w & 0xFF, (w >> 8) & 0xFF)]


@case("usb_ls_rx", P + "usb_ls_rx.pga", "model (USB 1.1 encoder) + usb_ls_tx loopback", "USB 1.5 Mbit/s receive, unstuffing, EOP")
def _(patch):
    from test_usb_ls_rx import crc16_usb, encode_usb_ls
    data = [0xFF, 0xFF, 0x7E, 0x00, 0x55, 0xAA]
    crc = crc16_usb(data)
    pkts = [[0xD2], [0x69, 0x00, 0x10], [0xC3] + data + [crc & 0xFF, crc >> 8]]
    st, end = usb_steps(pkts, encode_usb_ls, 40, 3000)
    b = Bench(stim=st)
    b.load(0, P + "usb_ls_rx.pga", patch=patch)
    b.run(end)
    got = [w & 0xFF for w in b.rx[0]]
    eop = bool(b.flags & 4)
    b2 = Bench(nets=[("uo4", "ui0"), ("uo5", "ui1")])
    b2.load(0, P + "usb_ls_tx.pga")
    b2.load(1, P + "usb_ls_rx.pga", patch=patch)
    b2.push(0, 0xC380, 0xFFFF, 0x007E, 0x55AA)
    b2.run(8 * 9 * 40 + 2000)
    lb = [w & 0xFF for w in b2.rx[1]]
    ok = got == sum(pkts, []) and eop and lb == [0xC3, 0xFF, 0xFF, 0x7E, 0x00, 0xAA, 0x55]
    return ok, f"ACK, IN token, DATA0 with stuffing: {got == sum(pkts, [])}; loopback {lb == [0xC3, 0xFF, 0xFF, 0x7E, 0, 0xAA, 0x55]}"


@case("usb_fs_rx", P + "usb_fs_rx.pga", "model (USB 1.1 encoder) + usb_fs_tx loopback", "USB 12 Mbit/s receive, unstuffing, EOP")
def _(patch):
    from test_usb_fs_enum import encode_fs, make_data, make_token
    pkts = [make_token(0x2D, 0x15, 3), make_data(0xC3, [0x80, 0x06, 0x00, 0x01, 0xFF, 0xFF, 0x40, 0x00]),
            [0xD2], make_data(0x4B, [0xFF, 0x7E, 0xFE])]
    st, end = usb_steps(pkts, encode_fs, 5, 2500)
    b = Bench(stim=st)
    b.load(0, P + "usb_fs_rx.pga", patch=patch)
    b.run(end)
    want = [w for p in pkts for w in [q[i] | q[i + 1] << 8 for q in [p + [0] * (len(p) & 1)] for i in range(0, len(q), 2)]]
    got = [w & 0xFFFF for w in b.rx[0]]
    b2 = Bench(nets=[("uo4", "ui0"), ("uo5", "ui1")])
    b2.load(0, P + "usb_fs_tx.pga")
    b2.load(1, P + "usb_fs_rx.pga", patch=patch)
    lb = make_data(0x4B, list(range(1, 9)))
    b2.push(0, *usb_fs_words(lb))
    b2.run(3000)
    got2 = unpack16([w & 0xFFFF for w in b2.rx[1]])
    ok = got == want and bool(b.flags & 4) and got2[:len(lb)] == lb
    return ok, f"SETUP token, DATA0 with stuffing, ACK, odd DATA1: {got == want}; loopback from usb_fs_tx {got2[:len(lb)] == lb}"


def usb_fs_words(pkt):
    """Host words for usb_fs_tx: header, then SYNC + packet, 16 bits a word."""
    raw = [0x80] + list(pkt)
    odd = len(raw) & 1
    if odd:
        raw = [0] + raw
    w = [raw[i] | raw[i + 1] << 8 for i in range(0, len(raw), 2)]
    return [min(len(w), 7) - 1 | odd << 3 | (len(w) - 1) << 4] + w
