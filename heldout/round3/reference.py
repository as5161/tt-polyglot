"""References for the round 3 judges: each protocol in plain Python, without the
chip.  A judge must accept the reference and reject every broken copy of it.

    python3 heldout/round3/reference.py [names]

SPDX-License-Identifier: Apache-2.0
"""
import sys

from devices import US, RefBench
from judges import JUDGES, biss_crc, bits_lsb, bits_msb, crc_j1850, num_msb

REF = {}


def ref(*broken):
    def deco(fn):
        REF[fn.__name__] = (fn, broken)
        return fn
    return deco


def bus(c, pins, v):
    for i, p in enumerate(pins):
        c.set(p, v >> i & 1)


@ref("sample too early", "short pause", "13 clocks")
def ssi_master(c, bad):
    c.set("uo0", 1)
    yield 30
    while True:
        yield c.queued
        c.word()
        v = 0
        for k in range(13 if bad == "13 clocks" else 14):
            c.set("uo0", 0)
            yield 60
            c.set("uo0", 1)
            yield 12 if bad == "sample too early" else 57
            if k < 13:
                v = v << 1 | c.get("ui0")
            yield 48 if bad == "sample too early" else 3
        c.put(v & 0x1FFF)
        yield (22 if bad == "short pause" else 28) * US


@ref("no repeat", "even parity inverted", "ignores bad characters", "slow bits")
def iso7816_reader(c, bad):
    etu = 5952 if bad != "slow bits" else 6100
    c.od("uio0", 1)
    while True:
        yield c.queued
        w = c.word()
        if not w & 0x100:
            n = 0
            while True:
                n += 1
                t0 = c.t
                p = bin(w & 0xFF).count("1") & 1 ^ (bad == "even parity inverted")
                for x in [0] + bits_lsb(w, 8) + [p]:
                    c.od("uio0", x)
                    yield etu
                c.od("uio0", 1)
                yield t0 + 11 * etu - c.t
                refused = c.get("uio0") == 0
                if not refused or bad == "no repeat":
                    break
                yield 3 * etu
            c.put(n)
            yield 2 * etu
        else:
            while True:
                yield lambda: c.get("uio0") == 0
                t0 = c.t
                v = []
                for k in range(9):
                    yield t0 + etu * 3 // 2 + k * etu - c.t
                    v.append(c.get("uio0"))
                if sum(v) & 1 == 0 or bad == "ignores bad characters":
                    break
                yield t0 + etu * 21 // 2 - c.t
                c.od("uio0", 0)
                yield etu * 3 // 2
                c.od("uio0", 1)
                yield lambda: c.get("uio0") == 1
            c.put(sum(x << i for i, x in enumerate(v[:8])))
            yield etu


@ref("does not wait for Busy", "short strobe", "no hold", "ignores nAck")
def centronics_host(c, bad):
    D = [f"uio{i}" for i in range(8)]
    c.set("uo0", 1)
    for p in D:
        c.oe(p, 1)
    while True:
        yield c.queued
        bus(c, D, c.word())
        yield int(1.2 * US)
        c.set("uo0", 0)
        yield 40 if bad == "short strobe" else 2 * US
        c.set("uo0", 1)
        if bad == "no hold":
            bus(c, D, 0x33)
        yield 2 * US
        if bad == "does not wait for Busy":
            yield 10 * US
            continue
        if bad == "ignores nAck":
            yield lambda: c.get("ui0") == 0
            continue
        yield lambda: c.get("ui1") == 0
        yield lambda: c.get("ui1") == 1 and c.get("ui0") == 0


@ref("write command", "short break", "most significant bit first", "threshold too low")
def hdq_host(c, bad):
    c.od("uio0", 1)
    while True:
        yield c.queued
        a = c.word()
        c.od("uio0", 0)
        yield (150 if bad == "short break" else 200) * US
        c.od("uio0", 1)
        yield 50 * US
        cmd = a | (0x80 if bad == "write command" else 0)
        for x in (bits_msb if bad == "most significant bit first" else bits_lsb)(cmd, 8):
            c.od("uio0", 0)
            yield (40 if x else 100) * US
            c.od("uio0", 1)
            yield (160 if x else 100) * US
        v = 0
        for i in range(8):
            yield lambda: c.get("uio0") == 0
            yield (45 if bad == "threshold too low" else 65) * US
            v |= c.get("uio0") << i
            yield lambda: c.get("uio0") == 1
        c.put(v)
        yield 400 * US


def manchester(c, p, bits, half):
    """Each bit as a pair (first half, second half)."""
    for a, b in bits:
        c.set(p, a)
        yield half
        c.set(p, b)
        yield half


@ref("odd parity", "one start bit", "most significant bit first", "polarity", "short gap")
def psi5_sensor(c, bad):
    while True:
        yield c.queued
        d = (bits_msb if bad == "most significant bit first" else bits_lsb)(c.word(), 10)
        p = sum(d) & 1 ^ (bad == "odd parity")
        f = [0] * (1 if bad == "one start bit" else 2) + d + [p]
        x = int(bad == "polarity")
        yield from manchester(c, "uo0", [(b ^ x, 1 - b ^ x) for b in f], 240)
        c.set("uo0", 0)
        yield 300 if bad == "short gap" else 10 * US


@ref("not doubled", "15 preamble bits", "polarity", "most significant bit first")
def oregon_v21(c, bad):
    while True:
        yield c.queued
        n = c.word() + 1
        nib = []
        while len(nib) < n:
            yield c.queued
            w = c.word()
            nib += [w >> 4 * i & 15 for i in range(4)]
        order = bits_msb if bad == "most significant bit first" else bits_lsb
        d = [1] * (13 if bad == "15 preamble bits" else 16) + bits_lsb(0xA, 4) + [b for x in nib[:n] for b in order(x, 4)]
        raw = []
        for b in d:
            raw += [b, b] if bad == "not doubled" else [1 - b, b]
        x = int(bad == "polarity")
        yield from manchester(c, "uo0", [(b ^ x, 1 - b ^ x) for b in raw], int(976.6 * US / 2))
        c.set("uo0", 0)
        yield 12000 * US


@ref("samples too early", "drives into the memory", "no address hold", "A8 to A11 dropped")
def mcs48_bus(c, bad):
    D = [f"uio{i}" for i in range(8)]
    A = [f"uo{i}" for i in range(2, 6)]
    c.set("uo1", 1)
    yield 10
    while True:
        yield c.queued
        a = c.word()
        bus(c, D, a & 255)
        bus(c, A, a >> 8)
        for p in D:
            c.oe(p, 1)
        c.set("uo0", 1)
        yield 30
        c.set("uo0", 0)
        yield 2 if bad == "no address hold" else 8
        for p in D:
            c.oe(p, 0)
        if bad == "A8 to A11 dropped":
            bus(c, A, 0)
        yield 4
        c.set("uo1", 0)
        yield 25 if bad == "samples too early" else 48
        v = sum(c.get(p) << i for i, p in enumerate(D))
        yield 20 if bad == "samples too early" else 1
        if bad == "drives into the memory":
            for p in D:
                c.oe(p, 1)
        yield 2
        c.set("uo1", 1)
        c.put(v)
        yield 20


@ref("D/C late", "CS# stays low", "least significant bit first", "SCK too fast")
def st7735_host(c, bad):
    c.set("uo3", 1)
    yield 10
    while True:
        yield c.queued
        end = 0
        while not end:
            yield c.queued
            w = c.word()
            end = w >> 9 & 1
            c.set("uo3", 0)
            if bad != "D/C late":
                c.set("uo2", w >> 8 & 1)
            for k, b in enumerate((bits_lsb if bad == "least significant bit first" else bits_msb)(w, 8)):
                c.set("uo1", b)
                yield 1 if bad == "SCK too fast" else 3
                c.set("uo0", 1)
                yield 1 if bad == "SCK too fast" else 3
                c.set("uo0", 0)
                if k == 0:
                    c.set("uo2", w >> 8 & 1)
        yield 2
        if bad != "CS# stays low":
            c.set("uo3", 1)
        yield 6


@ref("sync word reversed", "no transition at the bit start", "gap between frames")
def ltc_generator(c, bad):
    lv = 0
    while True:
        yield c.queued
        f = []
        for _ in range(4):
            f += bits_lsb(c.word(), 16)
        s = [0, 0] + [1] * 12 + [0, 1]
        for b in f + (s[::-1] if bad == "sync word reversed" else s):
            if bad != "no transition at the bit start":
                lv ^= 1
            c.set("uo0", lv)
            yield 15000
            lv ^= b
            c.set("uo0", lv)
            yield 15000
        if bad == "gap between frames":
            yield 3000


@ref("short first gap", "ones too long", "most significant bit first")
def em4305_writer(c, bad):
    TC = 480
    c.set("uo0", 1)
    while True:
        yield c.queued
        n = c.word() + 1
        b = []
        while len(b) < n:
            yield c.queued
            b += (bits_msb if bad == "most significant bit first" else bits_lsb)(c.word(), 16)
        c.set("uo0", 0)
        yield (45 if bad == "short first gap" else 55) * TC
        c.set("uo0", 1)
        yield 18 * TC
        for x in b[:n]:
            if x:
                yield (36 if bad == "ones too long" else 32) * TC
            else:
                c.set("uo0", 0)
                yield 23 * TC
                c.set("uo0", 1)
                yield 18 * TC
        yield 410 * TC


@ref("CRC never checked", "ignores the busy time", "samples a clock late", "short pause")
def biss_master(c, bad):
    c.set("uo0", 1)
    while True:
        yield c.queued
        c.word()
        v, st, n = [], 0, 0
        while len(v) < 26 and n < 90:
            c.set("uo0", 0)
            yield 28
            s = c.get("ui0")
            yield 2
            c.set("uo0", 1)
            n += 1
            if bad == "ignores the busy time":
                if n > 9:
                    v.append(s)
            elif st == 0 and (s == 0 or n > 3):
                st = 1 if n > 2 else 0
            elif st == 1 and s == 1:
                st = 2
            elif st == 2:
                st = 3
            elif st == 3:
                v.append(s)
            yield 30
        if bad == "samples a clock late":
            v = v[1:] + [0]
        c.put(num_msb(v[:16]))
        c.put(num_msb(v[16:]))
        c.put(1 if bad == "CRC never checked" else int(biss_crc(v[:20]) == num_msb(v[20:])))
        yield (12 if bad == "short pause" else 22) * US


@ref("CRC not inverted", "short start", "BUS- not driven", "ones and zeros swapped")
def j1850_pwm_tx(c, bad):
    c.set("uo1", 1)
    yield 10

    def out(v):
        c.set("uo0", v)
        c.set("uo1", 1 if bad == "BUS- not driven" else 1 - v)
    while True:
        yield c.queued
        n = c.word() + 1
        d = []
        out(1)
        yield (24 if bad == "short start" else 32) * US
        out(0)
        yield 16 * US
        for k in range(n + 1):
            if k < n:
                d.append(c.word())
            x = d[k] if k < n else crc_j1850(d) ^ (255 if bad == "CRC not inverted" else 0)
            for b in bits_msb(x, 8):
                b ^= bad == "ones and zeros swapped"
                out(1)
                yield (8 if b else 16) * US
                out(0)
                yield (16 if b else 8) * US
        yield 100 * US


@ref("no read delay", "SDIO not released", "samples on the falling edge", "NCS stays low")
def adns5020_host(c, bad):
    c.set("uo0", 1)
    c.set("uo1", 1)
    yield 100
    while True:
        yield c.queued
        w = c.word()
        c.set("uo1", 0)
        yield 20
        v = 0
        for k, b in enumerate(bits_msb(w, 16)):
            rd = k >= 8 and not w & 0x8000
            c.set("uo0", 0)
            if not rd:
                c.oe("uio0", 1)
                c.set("uio0", b)
            if rd and bad == "samples on the falling edge":
                v = v << 1 | c.get("uio0")
            yield 38
            if rd and bad != "samples on the falling edge":
                v = v << 1 | c.get("uio0")
            yield 2
            c.set("uo0", 1)
            yield 40
            if k == 7 and not w & 0x8000:
                if bad != "SDIO not released":
                    c.oe("uio0", 0)
                if bad != "no read delay":
                    yield 4 * US
        if not w & 0x8000:
            c.put(v)
        c.oe("uio0", 0)
        if bad == "NCS stays low":
            continue
        c.set("uo1", 1)
        yield 2 * US


@ref("short preamble", "error byte wrong", "gap between packets", "no complement")
def dcc_station(c, bad):
    def bit(x):
        for v in (1, 0):
            c.set("uo0", v)
            c.set("uo1", 1 if bad == "no complement" else 1 - v)
            yield (58 if x else 100) * US
    while True:
        for _ in range(10 if bad == "short preamble" else 16):
            yield from bit(1)
        if c.queued():
            w = c.word()
            e = (w >> 8 ^ w) & 255 ^ (bad == "error byte wrong")
            for x in (w >> 8, w & 255, e):
                yield from bit(0)
                for b in bits_msb(x, 8):
                    yield from bit(b)
            yield from bit(1)
            if bad == "gap between packets":
                yield 200 * US


@ref("short attention", "no stop bit", "waits too long for nobody", "fixed late sample")
def adb_host(c, bad):
    c.od("uio0", 1)
    yield 10
    while True:
        yield c.queued
        w = c.word()
        c.od("uio0", 0)
        yield (600 if bad == "short attention" else 800) * US
        c.od("uio0", 1)
        yield 68 * US
        for b in bits_msb(w, 8) + ([] if bad == "no stop bit" else [0]):
            c.od("uio0", 0)
            yield (35 if b else 65) * US
            c.od("uio0", 1)
            yield (65 if b else 35) * US
        ok = yield (lambda: c.get("uio0") == 0, (3000 if bad == "waits too long for nobody" else 400) * US)
        if not ok:
            c.put(0)
            if bad == "waits too long for nobody":
                c.put(0)
            continue
        v = []
        for k in range(18):
            if k:
                yield lambda: c.get("uio0") == 0
            yield (72 if bad == "fixed late sample" else 48) * US
            v.append(c.get("uio0"))
            yield lambda: c.get("uio0") == 1
        c.put(num_msb(v[1:17]))
        c.put(1)
        yield 250 * US


@ref("no byte start", "TxEN# late", "end sequence missing", "least significant bit first")
def flexray_tx(c, bad):
    c.set("uo0", 1)
    c.set("uo1", 1)
    yield 10
    while True:
        yield c.queued
        n = c.word() + 1
        by = []
        for _ in range((n + 1) // 2):
            w = c.word()
            by += [w >> 8, w & 255]
        f = [0] * 5 + [1]
        for x in by[:n]:
            f += ([] if bad == "no byte start" else [1, 0]) + (bits_lsb if bad == "least significant bit first" else bits_msb)(x, 8)
        f += [] if bad == "end sequence missing" else [0, 1]
        c.set("uo1", 0)
        for x in f:
            c.set("uo0", x)
            yield 24
        if bad == "TxEN# late":
            yield 40
        c.set("uo1", 1)
        c.set("uo0", 1)
        yield 300


@ref("not released", "samples drift", "no reply not reported", "bit too short")
def bidir_dshot(c, bad):
    c.set("uio0", 1)
    c.oe("uio0", 1)
    yield 400
    while True:
        yield c.queued
        for b in bits_msb(c.word(), 16):
            n = 75 if b else 38
            c.set("uio0", 0)
            yield n
            c.set("uio0", 1)
            yield (92 if bad == "bit too short" else 100) - n
        if bad != "not released":
            c.oe("uio0", 0)
        yield 30
        ok = yield (lambda: c.get("uio0") == 0, 80 * US)
        if not ok:
            if bad != "no reply not reported":
                c.put(0xFFFF)
        else:
            t0, v = c.t, []
            for k in range(21):
                yield max(1, t0 + 38 + k * (76 if bad == "samples drift" else 80) - c.t)
                v.append(c.get("uio0"))
            c.put(num_msb(v[:16]))
            c.put(num_msb(v[16:]))
            yield lambda: c.get("uio0") == 1
        yield 10 * US
        c.set("uio0", 1)
        c.oe("uio0", 1)


@ref("25 clocks", "first bit lost", "CE too short", "data least significant bit first")
def x2444_master(c, bad):
    yield 100
    while True:
        yield c.queued
        w = c.word()
        b = bits_msb(w, 8)
        if w & 0x100:
            b += (bits_lsb if bad == "data least significant bit first" else bits_msb)(c.word(), 16)
        rd = w >> 9 & 1
        if rd:
            b += [0] * 16
        if bad == "25 clocks" and len(b) == 24:
            b += [0]
        c.set("uo0", 1)
        v = []
        for k, x in enumerate(b):
            c.set("uo2", x)
            yield 10 if bad == "CE too short" and k == 0 else 30
            v.append(c.get("ui0"))
            c.set("uo1", 1)
            yield 30
            c.set("uo1", 0)
        if rd:
            c.put(num_msb(v[8:24] if bad != "first bit lost" else v[9:24] + [0]))
        c.set("uo2", 0)
        yield 30
        c.set("uo0", 0)
        yield 2 * US


def run(name, bad=None):
    fn = REF[name][0]

    class B(RefBench):
        def program(self):
            return fn(self, bad)

    def mk(nets=()):
        b = B(nets)
        b.load(0, None)
        return b
    return JUDGES[name](mk)


def main(argv):
    fails = 0
    for name in JUDGES:
        if argv and name not in argv:
            continue
        ok, detail = run(name)
        print(f"{'accepts' if ok else 'WRONG: rejects'} {name}: {detail[:230]}")
        fails += not ok
        for bad in REF[name][1]:
            try:
                k, detail = run(name, bad)
            except Exception as e:
                k, detail = False, f"exception {e!r}"
            if k or "exception" in detail:
                print(f"    WRONG: {bad}: {'accepted' if k else detail[:200]}")
                fails += 1
        print(f"    rejects {len(REF[name][1])} broken copies: {', '.join(REF[name][1])}")
    print("all judges ready" if not fails else f"{fails} problems")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
