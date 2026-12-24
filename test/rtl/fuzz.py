"""Random traffic through the programs whose control flow depends on the data
(bit stuffing, run lengths, CRC fields), on the chip's RTL through its pins.

    test/rtl/build.sh build/rtl
    python3 test/rtl/fuzz.py build/rtl [frames per program] [names]

Each frame is drawn at random, one in three from bytes that force long runs,
and judged by an encoder or decoder that shares no code with the program.
Seeds are fixed, so a failure repeats.

SPDX-License-Identifier: Apache-2.0
"""
import os
import random
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path[:0] = [HERE, os.path.join(ROOT, "tools"), os.path.join(ROOT, "test", "sigrok"), os.path.join(ROOT, "test", "proto")]
import rtl_bench as rb  # noqa: E402
from polyglot import bench  # noqa: E402

bench.Bench = rb.ChipBench
Bench = rb.ChipBench
P = "programs/"
RUNS = [0x00, 0xFF, 0xF8, 0x1F, 0xFC, 0x3F, 0x7E, 0x80, 0x01, 0xFE, 0x7F, 0x0F, 0xF0]


def data(rng, n):
    if rng.random() < 0.33:
        return [rng.choice(RUNS) for _ in range(n)]
    return [rng.randrange(256) for _ in range(n)]


class Wave:
    """External levels on up to two pins, appended frame by frame."""

    def __init__(self, pins, idle):
        self.pins, self.cur, self.ev = pins, idle, []
        self.t = 0
        self.i = 0

    def add(self, t, v):
        self.ev.append((t, v))

    def __call__(self, t):
        while self.i < len(self.ev) and self.ev[self.i][0] <= t:
            self.cur = self.ev[self.i][1]
            self.i += 1
        return {p: self.cur >> k & 1 for k, p in enumerate(self.pins)}

    def next_change(self, t):
        return self.ev[self.i][0] if self.i < len(self.ev) else 1 << 62


# ------------------------------------------------------------------ USB --
def nrzi_decode(tr, bit, j):
    """One USB packet from per-clock {D-, D+} samples: (bytes after SYNC, error)."""
    k = 3 - j
    i = next((i for i, x in enumerate(tr) if x == k), None)
    if i is None:
        return None, "no packet"
    pos, prev, ones, bits = i + bit // 2, j, 0, []
    while pos < len(tr) and tr[pos] in (1, 2):
        s = tr[pos]
        same = s == prev
        if ones == 6:
            if same:
                return None, f"no stuffed bit after bit {len(bits)}"
            ones = 0
        else:
            bits.append(int(same))
            ones = ones + 1 if same else 0
        prev = s
        pos += bit
    if ones == 6:
        return None, "six ones before the EOP and no stuffed bit"
    eop = pos - bit // 2
    if any(x != 0 for x in tr[eop + 1:eop + 2 * bit - 1]) or tr[eop + 2 * bit + 1] != j:
        return None, "bad EOP"
    if len(bits) % 8:
        return None, f"{len(bits)} bits"
    by = [sum(b << n for n, b in enumerate(bits[a:a + 8])) for a in range(0, len(bits), 8)]
    return (by[1:], "") if by[:1] == [0x80] else (None, "bad SYNC")


def usb_packet(rng, i):
    from test_usb_fs_enum import make_data, make_token, stuffed_end
    if i % 5 == 0:
        return make_token(rng.choice([0xE1, 0x69, 0x2D, 0xA5]), rng.randrange(128), rng.randrange(16))
    if i % 5 == 1:
        return [rng.choice([0xD2, 0x5A, 0x1E])]
    p = make_data(rng.choice([0xC3, 0x4B]), data(rng, rng.randrange(9)))
    if i % 5 == 2:                               # every fifth: the CRC ends in six ones
        while not stuffed_end(p):
            p = make_data(rng.choice([0xC3, 0x4B]), data(rng, rng.randrange(1, 9)))
    return p


def usb_tx(rng, n, prog, bit, j, words):
    b = Bench()
    b.load(0, P + prog)
    b.run(200, record=["uo4", "uo5"])
    for i in range(n):
        p = usb_packet(rng, i)
        if prog == "usb_ls_tx.pga" and len(p) % 2 == 0:       # that program sends whole words
            continue
        at = len(b.trace)
        b.push(0, *words(p))
        b.run(bit * (8 * len(p) * 7 // 6 + 24) + 400, record=["uo4", "uo5"])
        got, why = nrzi_decode([x & 3 for x in b.trace[at:]], bit, j)
        if got != p:
            return f"frame {i} {bytes(p).hex()}: {why or bytes(got).hex()}"
        del b.trace[:]
        b._tn = rb.LIB.chip_trace_n(b.c)


def usb_ls_tx(rng, n):
    from cases import ls_words
    return usb_tx(rng, n, "usb_ls_tx.pga", 40, 2, ls_words)


def usb_fs_tx(rng, n):
    from test_usb_fs_enum import host_words
    return usb_tx(rng, n, "usb_fs_tx.pga", 5, 1, host_words)


def usb_rx(rng, n, prog, bit, enc, ppm, conv):
    w = Wave([16, 17], enc([0xD2])[-1])
    b = Bench(stim=w)
    b.load(0, P + prog)
    b.run(200)
    seen = 0
    for i in range(n):
        p = usb_packet(rng, i)
        t = b.t + 100 + rng.randrange(bit)
        f = 1 + rng.uniform(-ppm, ppm) / 1e6                  # the sender's own clock
        for s, sym in enumerate(enc(p)):
            w.add(t + round(s * bit * f), sym)
        b.run(100 + round(bit * f * len(enc(p))) + 3000)
        got = conv([x & 0xFFFF for x in b.rx[0][seen:]], len(p))
        seen = len(b.rx[0])
        if got != p:
            return f"frame {i} {bytes(p).hex()} at {(f - 1) * 1e6:+.0f} ppm: {got}"


def usb_ls_rx(rng, n):
    from test_usb_ls_rx import encode_usb_ls
    return usb_rx(rng, n, "usb_ls_rx.pga", 40, encode_usb_ls, 2500, lambda w, k: [x & 0xFF for x in w])


def usb_fs_rx(rng, n):
    from test_usb_fs_enum import encode_fs, unpack
    return usb_rx(rng, n, "usb_fs_rx.pga", 5, encode_fs, 500, unpack)


# ------------------------------------------------------------------ CAN --
def can(rng, n):
    """can_tx, judged by an independent decoder on the wire, into can_rx, which acknowledges."""
    from test_can import decode_can_trace, pack_can_frame
    b = Bench(nets=[("uio7", "uio6")])
    b.load(0, P + "can_tx.pga")
    b.load(1, P + "can_rx.pga")
    b.run(15 * 120, record=["uio7"])
    seen = 0
    for i in range(n):
        aid, d = rng.choice([rng.randrange(2048), 0, 0x7FF, 0x7C0, 0x01F]), data(rng, rng.randrange(9))
        at = len(b.trace)
        b.push(0, *pack_can_frame(aid, d)[0])
        b.run((19 + 8 * len(d) + 15 + 25 + 12) * 120 * 6 // 5 + 2000, record=["uio7"])
        try:
            gid, dlc, gd, crc, crc_ok, _, ack = decode_can_trace([x & 1 for x in b.trace[at:]])
        except AssertionError as e:
            return f"frame {i} id {aid:03x} {bytes(d).hex()}: {e}"
        if (gid, dlc, gd, crc_ok, ack) != (aid, len(d), d, True, 0):
            return f"frame {i} id {aid:03x} {bytes(d).hex()}: {gid:03x} {bytes(gd).hex()} crc {crc_ok} ack slot {ack}"
        rx = [x & 0xFFFF for x in b.rx[1][seen:]]
        seen = len(b.rx[1])
        nbits = 19 + 8 * len(d)
        bits = []
        for k, x in enumerate(rx[1:]):
            m = min(14, nbits - 14 * k)
            bits += [x >> s & 1 for s in range(m - 1, -1, -1)]
        val = [sum(v << (7 - s) for s, v in enumerate(bits[4 + 8 * k:12 + 8 * k])) for k in range(len(d))]
        if rx[0] >> 3 != aid or val != d:
            return f"frame {i} id {aid:03x} {bytes(d).hex()}: receiver delivered {[hex(x) for x in rx]}"
        del b.trace[:]


# ------------------------------------------------------------------ HDLC --
def ax25(rng, n):
    """ax25_hdlc_tx with the divider at 60 clocks a tick instead of 6250: same program, 125 kbit/s."""
    from cases_b import hdlc_decode
    b = Bench()
    b.load(0, P + "ax25_hdlc_tx.pga", patch=lambda s: s.replace(".clkdiv 6250", ".clkdiv 250"))
    for i in range(n):
        f = data(rng, rng.randrange(3, 24))
        at = len(b.trace)
        b.push(0, (len(f) - 1) << 1, *f)
        b.run((len(f) + 4) * 8 * 2000 * 6 // 5 + 4000, record=["uo0"])
        frames, _, bad = hdlc_decode(b.trace[at:], 2000)
        if frames != [f] or bad:
            return f"frame {i} {bytes(f).hex()}: {[bytes(x).hex() for x in frames]}"
        del b.trace[:]


CASES = [usb_ls_tx, usb_ls_rx, usb_fs_tx, usb_fs_rx, can, ax25]


def main(argv):
    rb.open_lib(argv[0], False)
    n = int(argv[1]) if len(argv) > 1 else 300
    fails = 0
    for fn in CASES:
        if argv[2:] and not any(w in fn.__name__ for w in argv[2:]):
            continue
        t, c0 = time.time(), rb.STATS["cycles"]
        try:
            err = fn(random.Random(fn.__name__), n)
        except Exception as e:
            import traceback
            traceback.print_exc()
            err = repr(e)
        for b in rb.LIVE:
            b.close()
        rb.LIVE.clear()
        print(f"{'FAIL' if err else 'PASS'} {fn.__name__:<14} {n} frames, {rb.STATS['cycles'] - c0} clocks, "
              f"{time.time() - t:.1f}s  {err or ''}", flush=True)
        fails += bool(err)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
