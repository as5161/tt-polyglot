"""Round 3 judges.  Each takes `mk(nets=())`, which returns a bench with the
program under test in core 0, and returns (ok, detail).  TASKS.md is what the
authors were given; everything here is written from it and from the protocols.

SPDX-License-Identifier: Apache-2.0
"""
from devices import US, Device, pin

JUDGES = {}


def judge(fn):
    JUDGES[fn.__name__] = fn
    return fn


def rx(b):
    return [w & 0xFFFF for w in b.rx[0]]


def runs(b, name, tick=1):
    """[(level, start, length)] of one recorded pin, in clocks."""
    i = b.chans.index(pin(name))
    out, last, at = [], None, 0
    w = b._w
    tr = b.trace
    for n in range(0, len(tr) // w):
        v = (tr[n * w + (i >> 3)] >> (i & 7)) & 1
        if v != last:
            if last is not None:
                out.append((last, at * b.every, (n - at) * b.every))
            last, at = v, n
    out.append((last, at * b.every, (len(tr) // w - at) * b.every))
    return out


def near(x, us, tol):
    return abs(x / US - us) <= tol + 1e-9


def bits_msb(v, n):
    return [v >> i & 1 for i in range(n - 1, -1, -1)]


def bits_lsb(v, n):
    return [v >> i & 1 for i in range(n)]


def num_msb(b):
    v = 0
    for x in b:
        v = v << 1 | x
    return v


def num_lsb(b):
    return sum(x << i for i, x in enumerate(b))


# ------------------------------------------------------------------ SSI --
@judge
def ssi_master(mk):
    b = mk()
    pos = [0x0F5A, 0x1801, 0x0AAA]
    got = []

    def script(d):
        d.drive("ui0", 1)
        yield lambda: d.chip("uo0") == 1
        last = -NEVER_AGO
        for p in pos:
            yield lambda: d.chip("uo0") == 0
            if d.t - last < 25 * US:
                d.err("pause of", (d.t - last) / US, "us")
            n, t0 = 0, d.t
            bits = bits_msb(p, 13) + [0]
            while n < 14:
                yield lambda: d.chip("uo0") == 1
                if not near(d.t - t0, 1, 0.1):
                    d.err("low for", (d.t - t0) / US)
                t0 = d.t
                yield 18                                          # 300 ns
                d.drive("ui0", bits[n])
                n += 1
                if n < 14:
                    ok = yield (lambda: d.chip("uo0") == 0, 3 * US)
                    if not ok or not near(d.t - t0, 1, 0.1):
                        d.err("high for", (d.t - t0) / US)
                        return
                    t0 = d.t
            got.append(p)
            last = t0
            ok = yield (lambda: d.chip("uo0") == 0, 20 * US)      # monoflop
            if ok:
                d.err("a 15th clock")
                return
            d.drive("ui0", 1)
    b.stim = d = Device(b, script)
    b.push(0, 1, 2, 3)
    b.run(3 * 60 * US + 40 * US)
    ok = rx(b) == pos and got == pos and not d.bad
    return ok, f"positions {[hex(x) for x in rx(b)]}, clock errors {d.bad[:3]}"


NEVER_AGO = 1 << 40


# ------------------------------------------------------------------ ISO 7816 --
@judge
def iso7816_reader(mk):
    ETU = 5952
    b = mk(nets=[("uio0",)])
    log, sent = [], []

    def receive(d, refuse):
        """The card takes one character; returns the byte."""
        yield lambda: d.wire("uio0") == 0
        t0 = d.t
        v = []
        lv, edges = 0, []
        for k in range(1, 10):                                    # data and parity, watching every edge
            while d.t < t0 + k * ETU + ETU // 2:
                ok = yield (lambda lv=lv: d.wire("uio0") != lv, t0 + k * ETU + ETU // 2 - d.t)
                if ok:
                    lv ^= 1
                    edges.append((d.t - t0) / ETU)
            v.append(lv)
        for e in edges:
            if abs(e - round(e)) > 0.2:
                d.err(f"edge at {e:.2f} etu")
        if sum(v) & 1:
            d.err("odd parity")
        yield max(1, t0 + int(10.5 * ETU) - d.t)
        if d.wire("uio0") != 1:
            d.err("line not released after the parity bit")
        if refuse:
            d.drive("uio0", 0)
            yield int(1.3 * ETU)
            d.drive("uio0", None)
        log.append((t0, refuse))
        return num_lsb(v[:8])

    def send(d, v, bad):
        t0 = d.t
        par = bin(v).count("1") & 1 ^ bad
        for x in [0] + bits_lsb(v, 8) + [par]:
            d.drive("uio0", None if x else 0)
            yield ETU
        d.drive("uio0", None)
        yield t0 + 11 * ETU - d.t
        err = d.wire("uio0") == 0
        if err != bool(bad):
            d.err("error signal" if err else "no error signal for a bad character")
        if err:
            t1 = d.t
            yield (lambda: d.wire("uio0") == 1, 3 * ETU)
            if not 0.2 * ETU <= d.t - t1 <= 1.8 * ETU:
                d.err(f"error signal ends {(d.t - t0) / ETU:.2f} etu after the start")
        yield max(1, t0 + 13 * ETU + ETU // 2 - d.t)

    def script(d):
        for refuse in ((1, 1, 0), (0,), (1, 0)):
            for r in refuse:
                sent.append((yield from receive(d, r)))
        yield 20 * ETU
        yield from send(d, 0x9F, 1)
        yield from send(d, 0x9F, 1)
        yield from send(d, 0x9F, 0)
        yield 3 * ETU
        yield from send(d, 0x01, 0)
    b.stim = d = Device(b, script)
    b.push(0, 0xA4, 0x00, 0xFF, 0x100, 0x100)
    b.run(175 * ETU)
    for (t0, refused), (t1, _) in zip(log, log[1:]):
        gap = (t1 - t0) / ETU
        if not (13 <= gap <= 17.2 if refused else gap >= 11.8):
            d.bad.append(f"next character after {gap:.1f} etu")
    ok = rx(b) == [3, 1, 2, 0x9F, 0x01] and sent == [0xA4] * 3 + [0] + [0xFF] * 2 and not d.bad
    return ok, f"card got {[hex(x) for x in sent]}, host got {[hex(x) for x in rx(b)]}, violations {d.bad[:3]}"


# ------------------------------------------------------------------ Centronics --
@judge
def centronics_host(mk):
    b = mk()
    data = [0x41, 0xFF, 0x00, 0x5A, 0xA5]
    got = []

    def bus(d):
        v = [d.chip(f"uio{i}") for i in range(8)]
        return None if None in v else num_lsb(v)

    def script(d):
        d.drive("ui0", 0)
        d.drive("ui1", 1)
        yield lambda: d.chip("uo0") == 1
        state = dict(v=bus(d), t=d.t)

        def changed():
            v = bus(d)
            if v != state["v"]:
                state.update(v=v, t=d.t)
                return True
            return d.chip("uo0") == 0
        for n in range(len(data)):
            while d.chip("uo0") == 1:
                yield changed
            t0, v = d.t, bus(d)
            if t0 - state["t"] < US:
                d.err("data set up", (t0 - state["t"]) / US, "us before the strobe")
            yield 24                                              # 400 ns
            d.drive("ui0", 1)
            yield (lambda: d.chip("uo0") == 1, 10 * US)
            if not US <= d.t - t0 <= 5 * US:
                d.err("strobe of", (d.t - t0) / US, "us")
            ok = yield (lambda: bus(d) != v, US)
            if ok:
                d.err("data changed during the hold time")
            got.append(v)
            yield (lambda: d.chip("uo0") == 0, [12, 40, 7, 90, 15][n] * US)
            order = n % 3                                         # Busy falls before, during or after nAck
            if order == 0:
                d.drive("ui0", 0)
                yield (lambda: d.chip("uo0") == 0, 2 * US)
                if d.chip("uo0") == 0:
                    d.err("strobe before the acknowledge")
            d.drive("ui1", 0)
            yield (lambda: d.chip("uo0") == 0, 3 * US)
            if order == 1:
                d.drive("ui0", 0)
            yield (lambda: d.chip("uo0") == 0, 2 * US)
            d.drive("ui1", 1)
            if d.chip("uo0") == 0:
                d.err("strobe during the acknowledge")
            if order == 2:
                ok = yield (lambda: d.chip("uo0") == 0, 3 * US)
                if ok:
                    d.err("strobe while busy")
                d.drive("ui0", 0)
            state.update(v=bus(d), t=min(state["t"], d.t))
    b.stim = d = Device(b, script)
    b.push(0, *data)
    b.run(320 * US)
    ok = got == data and not d.bad
    return ok, f"printer got {[hex(x) if x is not None else None for x in got]}, violations {d.bad[:3]}"


# ------------------------------------------------------------------ HDQ --
@judge
def hdq_host(mk):
    b = mk(nets=[("uio0",)])
    mem = {0x08: 0x5A, 0x7F: 0x01, 0x02: 0xF0}
    asked = []

    def script(d):
        last = None
        while True:
            yield lambda: d.wire("uio0") == 0
            t0 = d.t
            yield lambda: d.wire("uio0") == 1
            if not 190 * US <= d.t - t0 <= 400 * US:
                d.err("break of", (d.t - t0) / US)
            if last is not None and t0 - last < 200 * US:
                d.err("break", (t0 - last) / US, "us after the answer")
            t1 = d.t
            v, prev = [], None
            for k in range(8):
                yield (lambda: d.wire("uio0") == 0, 400 * US)
                if k == 0 and not 40 * US <= d.t - t1 <= 100 * US:
                    d.err("break recovery of", (d.t - t1) / US)
                if prev is not None and not 190 * US <= d.t - prev <= 300 * US:
                    d.err("bit cell of", (d.t - prev) / US)
                prev = d.t
                yield (lambda: d.wire("uio0") == 1, 400 * US)
                n = d.t - prev
                if 32 * US <= n <= 50 * US:
                    v.append(1)
                elif 86 * US <= n <= 145 * US:
                    v.append(0)
                else:
                    d.err("low for", n / US)
                    return
            a = num_lsb(v)
            asked.append(a)
            if a > 127:
                d.err("a write command")
                return
            k = len(asked)
            yield max(1, prev + [195, 900, 400][(k - 1) % 3] * US - d.t)
            cell, one, zero = [(190, 32, 80), (250, 50, 145), (205, 40, 110)][(k - 1) % 3]
            for x in bits_lsb(mem.get(a, 0xEE), 8):
                d.drive("uio0", 0)
                yield (one if x else zero) * US
                d.drive("uio0", None)
                if d.chip("uio0") == 0:
                    d.err("both sides pull")
                yield (cell - (one if x else zero)) * US
            last = d.t
    b.stim = d = Device(b, script)
    b.push(0, 0x08, 0x7F, 0x02)
    b.run(17000 * US)
    ok = rx(b) == [0x5A, 0x01, 0xF0] and asked == [0x08, 0x7F, 0x02] and not d.bad
    return ok, f"registers asked {[hex(x) for x in asked]}, host got {[hex(x) for x in rx(b)]}, violations {d.bad[:3]}"


# ------------------------------------------------------------------ PSI5 --
@judge
def psi5_sensor(mk):
    b = mk()
    vals = [0x000, 0x3FF, 0x2A5, 0x15A, 0x001]
    b.push(0, *vals)
    b.run(5 * 125 * US + 60 * US, record=["uo0"])
    r = runs(b, "uo0")
    edges = [(s, lv) for lv, s, n in r[1:]]
    bit = 8 * US
    got, bad, i = [], [], 0
    if r[0][0] != 0:
        bad.append("not idle low")
    end = None
    while i < len(edges):
        # the first start bit is 0: low, then a rising edge in its middle
        t0 = edges[i][0] - bit // 2
        if end is not None and t0 - end < 8.4 * US:
            bad.append(f"gap of {(t0 - end) / US:.1f} us")
        v = []
        for k in range(13):
            mid = t0 + k * bit + bit // 2
            while i < len(edges) and edges[i][0] < mid - bit // 4:
                if abs(edges[i][0] - (mid - bit // 2)) > 0.05 * bit:
                    bad.append("edge off the grid")
                i += 1
            if i >= len(edges) or abs(edges[i][0] - mid) > 0.05 * bit:
                bad.append(f"no edge in the middle of bit {k}")
                return False, f"{[hex(x) for x in got]} {bad[:3]}"
            v.append(1 - edges[i][1])
            i += 1
        end = t0 + 13 * bit
        while i < len(edges) and edges[i][0] <= end + 0.05 * bit:
            i += 1
        if v[:2] != [0, 0] or sum(v[2:]) & 1:
            bad.append(f"start bits or parity wrong: {v}")
        got.append(num_lsb(v[2:12]))
    if r[-1][0] != 0:
        bad.append("line left high")
    return got == vals and not bad, f"frames {[hex(x) for x in got]}, violations {bad[:3]}"


# ------------------------------------------------------------------ Oregon Scientific --
def oregon_nibbles(ch, code, temp10):
    """THN132N: EC40, channel, rolling code, flags, temperature, sign, checksum."""
    t = abs(temp10)
    n = [0xE, 0xC, 0x4, 0x0, ch, code & 15, code >> 4, 0, t % 10, t // 10 % 10, t // 100, 8 if temp10 < 0 else 0]
    s = sum(n)
    return n + [s & 15, s >> 4 & 15]


@judge
def oregon_v21(mk):
    n = oregon_nibbles(1, 0x5B, -73)
    words = [len(n) - 1] + [num_lsb([x >> i & 1 for x in (n + [0, 0, 0])[k:k + 4] for i in range(4)]) for k in range(0, len(n), 4)]
    b = mk()
    b.push(0, *words)
    total = (32 + 8 + 8 * len(n)) * 976.6
    b.run(int((total + 14000) * US), record=["uo0"], every=60)
    a = b.decode([("D", "uo0")], "ook:data=D,ook_oregon", "ook_oregon")
    # the raw bits and their timing, independently of sigrok
    r = runs(b, "uo0")
    half = 976.6 * US / 2
    raw, bad = [], []
    t0 = r[1][1] if r[0][0] == 0 else 0
    first = r[1][0] if r[0][0] == 0 else r[0][0]
    want = []
    for x in [1] * 16 + bits_lsb(0xA, 4) + [q for v in n for q in bits_lsb(v, 4)]:
        want += [1 - x, x]
    halves = [h for x in want for h in ((1, 0) if x else (0, 1))]
    # the frame starts with half a bit of silence (first raw bit is a 0)
    t0 -= half if halves[0] == 0 else 0
    v = b.trace
    for k, h in enumerate(halves):
        for f in (0.12, 0.5, 0.88):
            i = int((t0 + (k + f) * half) / b.every)
            if i >= len(v) or v[i] & 1 != h:
                bad.append(f"half bit {k}")
                break
        if len(bad) > 2:
            break
    tail = v[int((t0 + (len(halves) + 0.2) * half) / b.every):]
    if any(x & 1 for x in tail) or len(tail) * b.every < 10000 * US:
        bad.append("carrier not off after the frame")
    txt = " | ".join(a)
    ok = not bad and "-7.3" in txt and "Checksum OK" in txt.replace("Checksum: OK", "Checksum OK") and first == 1
    del raw
    return ok, f"sigrok: {txt[-120:]}; violations {bad[:3]}"


# ------------------------------------------------------------------ MCS-48 --
@judge
def mcs48_bus(mk):
    rom = {0x000: 0x04, 0xFFF: 0xA5, 0x5A3: 0x5A, 0x0FF: 0xFF}
    addr = [0x000, 0xFFF, 0x5A3, 0x0FF]
    b = mk()
    DB = [f"uio{i}" for i in range(8)]
    AH = [f"uo{i}" for i in range(2, 6)]
    seen = []

    def lines(d):
        v = [d.chip(p) for p in DB]
        return (None if None in v else num_lsb(v)), num_lsb([d.chip(p) for p in AH])

    def script(d):
        yield lambda: d.chip("uo1") == 1 and d.chip("uo0") == 0
        while True:
            yield lambda: d.chip("uo0") == 1
            t0 = d.t
            st = dict(v=lines(d), t=d.t)

            def step():
                v = lines(d)
                if v != st["v"]:
                    st.update(v=v, t=d.t)
                    return True
                return d.chip("uo0") == 0
            while d.chip("uo0") == 1:
                yield step
            if d.t - t0 < 24:
                d.err("ALE high for", (d.t - t0) / US)
            lo, hi = lines(d)
            if lo is None:
                d.err("no address on DB")
                return
            if d.t - st["t"] < 9 and st["t"] != t0:
                d.err("address set up", (d.t - st["t"]) / US)
            ok = yield (lambda: lines(d) != (lo, hi) or d.chip("uo1") == 0, 6)
            if ok:
                d.err("address hold")
            yield (lambda: d.chip("uo1") == 0, 10 * US)
            if any(d.chip(p) is not None for p in DB):
                d.err("DB still driven when nPSEN falls")
            a = hi << 8 | lo
            seen.append(a)
            t1 = d.t
            ok = yield (lambda: d.chip("uo1") == 1, 30)           # 500 ns access time
            if not ok:
                for i, p in enumerate(DB):
                    d.drive(p, rom.get(a, 0) >> i & 1)
                yield (lambda: d.chip("uo1") == 1 or any(d.chip(p) is not None for p in DB) or lines(d)[1] != hi, 10 * US)
                if d.chip("uo1") != 1:
                    d.err("DB driven against the memory, or A8 to A11 changed")
            if not 42 <= d.t - t1 <= 5 * US:
                d.err("nPSEN low for", (d.t - t1) / US)
            yield (lambda: any(d.chip(p) is not None for p in DB), 12)
            if any(d.chip(p) is not None for p in DB):
                d.err("DB driven before the memory let go")
            for p in DB:
                d.drive(p, None)
    b.stim = d = Device(b, script)
    b.push(0, *addr)
    b.run(60 * US, record=["uo0", "uo1"] + DB + AH)
    ch = [("ale", "uo0"), ("psen", "uo1")] + [(f"d{i}", p) for i, p in enumerate(DB)] + [(f"a{i + 8}", p) for i, p in enumerate(AH)]
    a = b.decode(ch, "mcs48:" + ":".join(f"{n}={n}" for n, _ in ch), "mcs48")
    want = [rom[x] for x in addr]
    sig = [f"{x:04X}:{rom[x]:02X}" for x in addr]
    joined = " ".join(a).upper().replace(" ", "").replace("0X", "")
    ok = rx(b) == want and seen == addr and not d.bad and all(s in joined or s[1:] in joined for s in sig)
    return ok, f"host got {[hex(x) for x in rx(b)]}, violations {d.bad[:3]}, sigrok {a[:4]}"


# ------------------------------------------------------------------ ST7735 --
@judge
def st7735_host(mk):
    b = mk()
    seq = [(0, 0x2A, 0), (1, 0x00, 0), (1, 0x02, 0), (1, 0x00, 0), (1, 0x81, 1), (0, 0x2C, 0), (1, 0xF8, 0), (1, 0x00, 0),
           (1, 0x07, 0), (1, 0xE0, 1), (0, 0x29, 1)]
    b.push(0, *[v | dc << 8 | e << 9 for dc, v, e in seq])
    b.run(11 * 420 + 60 * US, record=["uo0", "uo1", "uo2", "uo3"])
    tr = b.trace
    bad, got, cur, tx = [], [], [], 0
    lastchg, lastrise, lastfall, csfall, csrise, nedge = 0, None, 0, None, None, 0
    p = tr[0]
    dcs = set()
    started = tr[0] >> 3 & 1
    for i in range(1, len(tr)):
        q = tr[i]
        if q == p:
            continue
        x = q ^ p
        if not started:                                           # out of reset, before the program's first instruction
            started = q >> 3 & 1
            p, lastchg = q, i
            continue
        cs = q >> 3 & 1
        if x & 8:
            if cs:
                csrise = i
                if cur:
                    bad.append("CS# rises inside a byte")
                if q & 1 or i - lastfall < 1 or x & 1:
                    bad.append("CS# rises before SCK has fallen")
            else:
                csfall = i
                if csrise is not None and i - csrise < 4:
                    bad.append(f"CS# high for {(i - csrise) / US:.3f} us")
        if x & 1 and not q & 1:
            lastfall = i
        if x & 6:
            if lastrise is not None and i - lastrise < 1 and not cs:
                bad.append("data hold")
            lastchg = i
        if x & 1 and q & 1 and not cs:
            if i - lastchg < 1:
                bad.append("data set-up")
            if nedge == 0 and (csfall is None or i - csfall < 2):
                bad.append("CS# set-up")
            if cur and not 4 <= i - lastrise <= 12:
                bad.append(f"SCK period {i - lastrise} clocks")
            lastrise = i
            nedge += 1
            cur.append(q >> 1 & 1)
            dcs.add(q >> 2 & 1)
            if len(cur) == 8:
                got.append((q >> 2 & 1, num_msb(cur)))
                if len(dcs) > 1:
                    bad.append("D/C changes inside a byte")
                cur, dcs = [], set()
        if x & 8 and cs:
            tx += 1
            nedge = 0
        p = q
    a = b.decode([("clk", "uo0"), ("mosi", "uo1"), ("dc", "uo2"), ("cs", "uo3")], "st7735:cs=cs:clk=clk:mosi=mosi:dc=dc", "st7735")
    ok = got == [(dc, v) for dc, v, _ in seq] and tx == 3 and not bad
    sig = [x for x in a if len(x) == 2]
    ok = ok and sig == ["%02X" % v for _, v, _ in seq]
    return ok, f"{len(got)} bytes, {tx} transactions, violations {sorted(set(bad))[:3]}, sigrok {' '.join(sig)}"


# ------------------------------------------------------------------ LTC --
@judge
def ltc_generator(mk):
    def frame(h, m, s, f, user):
        bits = []
        for v, n, u in ((f % 10, 4, 0), (f // 10, 4, 1), (s % 10, 4, 2), (s // 10, 4, 3), (m % 10, 4, 4), (m // 10, 4, 5), (h % 10, 4, 6), (h // 10, 4, 7)):
            bits += bits_lsb(v, n) + bits_lsb(user >> 4 * u & 15, 4)
        return bits
    fr = [frame(23, 59, 58, 24, 0x89ABCDEF), frame(23, 59, 59, 0, 0), frame(0, 0, 0, 1, 0xFFFFFFFF)]
    b = mk()
    b.push(0, *[num_lsb(f[i:i + 16]) for f in fr for i in range(0, 64, 16)])
    b.run(3 * 40000 * US + 2000 * US, record=["uo0"], every=10)
    r = runs(b, "uo0")
    iv = [n for _, _, n in r[1:-1]] if r[0][2] > 100 * US or r[0][1] == 0 else [n for _, _, n in r[:-1]]
    t = 500 * US
    bits, i, bad = [], 0, []
    while i < len(iv) and len(bits) < 240:
        if abs(iv[i] - t) <= 0.01 * t:
            bits.append(0)
            i += 1
        elif i + 1 < len(iv) and abs(iv[i] - t / 2) <= 0.01 * t and abs(iv[i] + iv[i + 1] - t) <= 0.01 * t:
            bits.append(1)
            i += 2
        elif len(bits) == 239 and i == len(iv) - 1 and abs(iv[i] - t / 2) <= 0.01 * t:
            bits.append(1)                                         # the last bit: nothing changes after it
            break
        else:
            bad.append(f"interval of {iv[i] / US:.1f} us after {len(bits)} bits")
            break
    if len(bits) == 239 and not bad:                               # the last bit has no edge after it
        bits.append(1 if r[-2][2] < 0.75 * t else 0)
    sync = [0, 0] + [1] * 12 + [0, 1]
    want = [x for f in fr for x in f + sync]
    n = next((k for k, (p, q) in enumerate(zip(bits + [None] * 240, want)) if p != q), 240)
    return n >= 239 and not bad, f"{len(bits)} bits, right up to bit {n}, violations {bad[:2]}"


# ------------------------------------------------------------------ EM4305 --
def em4305_write(addr, data):
    row = lambda bs: bs + [sum(bs) & 1]                            # noqa: E731
    out = [0] + row([0, 1, 0]) + row(bits_lsb(addr, 4) + [0, 0])
    col = [0] * 8
    for i in range(4):
        by = bits_lsb(data >> 8 * i & 0xFF, 8)
        out += row(by)
        col = [p ^ q for p, q in zip(col, by)]
    return out + col + [0]


@judge
def em4305_writer(mk):
    res = []
    b = mk()
    b.run(3000 * US, record=["uo0"], every=12)
    cmds = [(5, 0xCAFE1234), (4, 0x0001805F)]
    for addr, data in cmds:
        bits = em4305_write(addr, data)
        w = bits + [0] * (-len(bits) % 16)
        b.push(0, len(bits) - 1, *[num_lsb(w[i:i + 16]) for i in range(0, len(w), 16)])
        b.run((55 + 18 + 41 * len(bits) + 450) * 8 * US, record=["uo0"], every=12)
        res.append(bits)
    r = runs(b, "uo0")
    bad, got = [], []
    if r[0][0] != 1:
        r = r[1:]                                                  # before the first instruction
    r = [(lv, n / (8 * US)) for lv, _, n in r]
    i = 1
    while i < len(r):
        if abs(r[i][1] - 55) > 1:
            bad.append(f"first field stop of {r[i][1]:.1f} Tc")
            break
        i += 1
        bits = []
        first = True
        while True:
            on = r[i][1] - 18
            last = i + 1 >= len(r) or r[i + 1][1] > 40             # the on-time after the last bit
            ones = int(on / 32 + 0.5)
            if not last and abs(on - 32 * ones) > 1:
                bad.append(f"on for {r[i][1]:.1f} Tc")
            if last:
                bits += [1] * min(ones, 57 - len(bits))
                if on < 380:
                    bad.append("field off again too soon")
                i += 1
                break
            bits += [1] * ones
            if abs(r[i + 1][1] - 23) > 1:
                bad.append(f"off for {r[i + 1][1]:.1f} Tc")
            bits.append(0)
            i += 2
            first = False
        del first
        got.append(bits)
    # sigrok decodes the coil voltage: gate a 125 kHz carrier with the pin
    b.trace = bytearray((x & 1) & (i // 20 & 1) for i, x in enumerate(b.trace))
    a = b.decode([("D", "uo0")], "em4305:data=D", "em4305")
    txt = " | ".join(a)
    ok = got == res and not bad and txt.count("Write word") == 2 and "failed" not in txt and "error" not in txt and "Addr: 5" in txt
    return ok, f"{[len(x) for x in got]} bits, violations {bad[:3]}, sigrok {[x for x in a if len(x) > 2 and ('Addr' in x or 'Write' in x or 'fail' in x)][:4]}"


# ------------------------------------------------------------------ BiSS-C --
def biss_crc(bits):
    c = 0
    for x in bits:
        f = c >> 5 & 1 ^ x
        c = c << 1 & 63 ^ (0x03 if f else 0)
    return c ^ 63


@judge
def biss_master(mk):
    b = mk()
    reads = [(0x2BEEF, 3, 0, 4), (0x00001, 2, 0, 29), (0x3FFFF, 3, 1, 3), (0x15555, 1, 0, 11)]
    frames = []
    for pos, fl, broken, _ in reads:
        f = bits_msb(pos, 18) + bits_msb(fl, 2)
        frames.append(f + bits_msb(biss_crc(f) ^ (4 if broken else 0), 6))
    done = []

    def script(d):
        d.drive("ui0", 1)
        yield lambda: d.chip("uo0") == 1
        end = -NEVER_AGO
        for (_, _, _, wait), f in zip(reads, frames):
            yield lambda: d.chip("uo0") == 0
            if d.t - end < 20 * US:
                d.err("pause of", (d.t - end) / US)
            seq = [1] + [0] * wait + [1, 0] + f                    # after rising edges 1, 2, ...
            t0, n = d.t, 0
            while True:
                yield lambda: d.chip("uo0") == 1
                if d.t - t0 < 24:
                    d.err("MA low for", (d.t - t0) / US)
                t1 = d.t
                yield 18                                           # 300 ns
                d.drive("ui0", seq[n] if n < len(seq) else 0)
                n += 1
                ok = yield (lambda: d.chip("uo0") == 0, 12 * US)
                if not ok:
                    break
                if d.t - t1 < 24 or not 54 <= d.t - t0 <= 67:
                    d.err("MA period of", (d.t - t0) / US)
                t0 = d.t
            end = t1
            d.drive("ui0", 1)
            if n < len(seq):
                d.err(f"only {n} clocks for {len(seq)} bits")
            done.append(n)
    b.stim = d = Device(b, script)
    b.push(0, 1, 1, 1, 1)
    b.run(4 * 95 * US + 60 * US)
    want = []
    for (_, _, broken, _), f in zip(reads, frames):
        want += [num_msb(f[:16]), num_msb(f[16:]), 1 - broken]
    ok = rx(b) == want and not d.bad and len(done) == 4
    return ok, f"host got {[hex(x) for x in rx(b)]}, violations {d.bad[:3]}"


# ------------------------------------------------------------------ J1850 PWM --
def crc_j1850(data):
    c = 0xFF
    for x in data:
        c ^= x
        for _ in range(8):
            c = (c << 1 ^ 0x1D) & 0xFF if c & 0x80 else c << 1
    return c ^ 0xFF


@judge
def j1850_pwm_tx(mk):
    b = mk()
    frames = [[0x61, 0x6A, 0xF1, 0x01, 0x0C], [0x00], [0xFF, 0x00, 0xFF, 0x80, 0x01, 0x7E, 0x55, 0xAA, 0x12, 0x34, 0x56]]
    for f in frames:
        b.push(0, len(f) - 1, *f)
    n = sum(48 + 24 * 8 * (len(f) + 1) + 110 for f in frames)
    b.run((n + 150) * US, record=["uo0", "uo1"])
    bad = []
    i0 = next((i for i, x in enumerate(b.trace) if x & 3 == 2), 0)  # idle: BUS+ low, BUS- high
    if i0 > 2 * US:
        bad.append("not idle at the start")
    if any((x & 1) == (x >> 1 & 1) for x in b.trace[i0:]):
        bad.append("BUS- is not the inverse of BUS+")
    r = [x for x in runs(b, "uo0") if x[1] + x[2] > i0]
    r = [(lv, n) for lv, _, n in r]
    if r and r[0][0] == 1:
        r = r[1:]
    got, i = [], 1
    while i + 1 < len(r):
        if not near(r[i][1], 32, 1) or not near(r[i + 1][1], 16, 1):
            bad.append(f"start of frame {r[i][1] / US:.1f}, {r[i + 1][1] / US:.1f} us")
            break
        i += 2
        bits = []
        while i + 1 < len(r):
            a, p = r[i][1], r[i + 1][1]
            x = 1 if near(a, 8, 1) else 0 if near(a, 16, 1) else None
            if x is None:
                bad.append(f"active for {a / US:.1f} us")
                break
            bits.append(x)
            i += 2
            if not near(a + p, 24, 1):
                if p < 96 * US:
                    bad.append(f"passive for {p / US:.1f} us")
                break
        by = [num_msb(bits[k:k + 8]) for k in range(0, len(bits), 8)]
        if len(bits) % 8 or len(by) < 2 or crc_j1850(by[:-1]) != by[-1]:
            bad.append(f"{len(bits)} bits or a wrong CRC")
        got.append(by[:-1])
        if bad:
            break
    return got == frames and not bad, f"{len(got)} frames {[bytes(x).hex() for x in got]}, violations {bad[:3]}"


# ------------------------------------------------------------------ ADNS-5020 --
@judge
def adns5020_host(mk):
    b = mk()
    regs = {0x00: 0x12, 0x03: 0xA7, 0x0D: 0x00}
    log = []

    def script(d):
        yield lambda: d.chip("uo0") == 1 and d.chip("uo1") == 1
        last = -NEVER_AGO
        while True:
            yield lambda: d.chip("uo1") == 0
            t0 = d.t
            if t0 - last < US:
                d.err("NCS high for", (t0 - last) / US)
            v, fall, rise = [], None, None
            sd = [d.chip("uio0")]
            k = 0
            while True:
                rd = k >= 8 and v[0] == 0
                if k == 16:
                    ok = yield (lambda: d.chip("uo1") == 1, 60 * US)
                    if not ok or d.chip("uo0") == 0:
                        d.err("a 17th clock or NCS left low")
                        return
                    break
                ok = yield (lambda: d.chip("uo0") == 0 or d.chip("uo1") == 1, 60 * US)
                if d.chip("uo1") == 1 or not ok:
                    break
                if k == 0 and d.t - t0 < 12:
                    d.err("NCS set-up")
                if rise is not None and d.t - rise < 24:
                    d.err("SCLK high for", (d.t - rise) / US)
                if rd and k == 8:
                    if d.t - rise < 4 * US:
                        d.err("read delay of", (d.t - rise) / US)
                    if d.chip("uio0") is not None:
                        d.err("SDIO not released")
                fall = d.t
                if rd:
                    yield 12                                       # 200 ns
                    d.drive("uio0", regs.get(num_msb(v[1:8]), 0xEE) >> (15 - k) & 1)
                yield (lambda: d.chip("uo0") == 1, 60 * US)
                if d.t - fall < 24 or d.t - fall > 150 * 1:
                    d.err("SCLK low for", (d.t - fall) / US)
                rise = d.t
                if not rd:
                    x = d.chip("uio0")
                    v.append(x)
                    if x is None:
                        d.err("SDIO not driven")
                        return
                    ok = yield (lambda x=x: d.chip("uio0") != x, 12 if k == 7 and v[0] == 0 else 1)
                    if ok:
                        d.err("SDIO hold")
                    if k == 7 and v[0] == 0:
                        yield (lambda: d.chip("uio0") is None, 2 * US)
                k += 1
            if rise is not None and d.t - rise < 12:
                d.err("NCS hold")
            d.drive("uio0", None)
            last = d.t
            if k != 16:
                d.err(f"{k} clocks")
            elif v[0]:
                log.append(("W", num_msb(v[1:8]), num_msb(v[8:16])))
                regs[num_msb(v[1:8])] = num_msb(v[8:16])
            else:
                log.append(("R", num_msb(v[1:8])))
            del sd
    b.stim = d = Device(b, script)
    b.push(0, 0x0000, 0x8D01, 0x0D00, 0x0300, 0xBAFF)
    b.run(5 * 48 * US + 40 * US, record=["uo0", "uio0", "uo1"])
    a = b.decode([("clk", "uo0"), ("mosi", "uio0"), ("cs", "uo1")], "spi:clk=clk:mosi=mosi:miso=mosi:cs=cs:cpol=1:cpha=1,adns5020", "adns5020")
    want = [("R", 0), ("W", 0x0D, 1), ("R", 0x0D), ("R", 3), ("W", 0x3A, 0xFF)]
    ok = rx(b) == [0x12, 0x01, 0xA7] and log == want and not d.bad and len(a) == 5
    return ok, f"sensor saw {log}, host got {[hex(x) for x in rx(b)]}, violations {d.bad[:3]}, sigrok {a[:3]}"


# ------------------------------------------------------------------ DCC --
@judge
def dcc_station(mk):
    b = mk()
    cmds = [(0x03, 0x74), (0x7F, 0x40), (0x00, 0x00), (0x55, 0xAA)]
    b.push(0, *[a << 8 | i for a, i in cmds])
    b.run(4 * 8800 * US + 4000 * US, record=["uo0", "uo1"], every=6)
    tr = b.trace
    s = next((i for i, x in enumerate(tr) if x & 3 in (1, 2)), 0)
    bad = []
    if s * 6 > 10 * US or any((x & 1) == (x >> 1 & 1) for x in tr[s:]):
        bad.append("uo1 is not the inverse of uo0")
    r = [(lv, n) for lv, st, n in runs(b, "uo0") if st >= s * 6]
    if r and r[0][0] == 0:
        r = r[1:]
    bits = []
    for i in range(0, len(r) - 2, 2):
        h, lo = r[i][1] / US, r[i + 1][1] / US
        if 55 <= h <= 61 and 55 <= lo <= 61 and abs(h - lo) <= 3:
            bits.append(1)
        elif 95 <= h <= 116 and 95 <= lo <= 116:
            bits.append(0)
        else:
            bad.append(f"bit of {h:.1f} + {lo:.1f} us")
            break
    got, i, ones = [], 0, 0
    while i < len(bits):
        if bits[i]:
            ones += 1
            i += 1
            continue
        if ones < 14:
            bad.append(f"preamble of {ones}")
        by = []
        while i < len(bits) and bits[i] == 0:
            by.append(num_msb(bits[i + 1:i + 9]))
            i += 9
        if i >= len(bits):
            bad.append("cut short")
            break
        ones = 1                                                   # the end bit counts as the first preamble bit
        i += 1
        if len(by) != 3 or by[0] ^ by[1] ^ by[2]:
            bad.append(f"packet {[hex(x) for x in by]}")
        got.append(tuple(by[:2]))
    ok = got == cmds and not bad
    return ok, f"packets {[(hex(x), hex(y)) for x, y in got]}, violations {bad[:3]}"


# ------------------------------------------------------------------ ADB --
@judge
def adb_host(mk):
    b = mk(nets=[("uio0",)])
    seen = []
    answers = {0x2C: (0x61A5, 200, 100), 0x3C: (0x8001, 145, 91), 0xFC: None, 0x2F: (0xFFFE, 255, 109)}

    def script(d):
        idle = -NEVER_AGO
        while True:
            yield lambda: d.wire("uio0") == 0
            t0 = d.t
            if t0 - idle < 200 * US:
                d.err("bus high for", (t0 - idle) / US)
            yield lambda: d.wire("uio0") == 1
            if not near(d.t - t0, 800, 24):
                d.err("attention of", (d.t - t0) / US)
            t1 = d.t
            v, prev = [], None
            for k in range(9):
                yield (lambda: d.wire("uio0") == 0, 400 * US)
                if k == 0 and not 60 * US <= d.t - t1 <= 75 * US:
                    d.err("sync of", (d.t - t1) / US)
                if prev is not None and not near(d.t - prev, 100, 5):
                    d.err("cell of", (d.t - prev) / US)
                prev = d.t
                yield (lambda: d.wire("uio0") == 1, 400 * US)
                n = d.t - prev
                if near(n, 35, 5):
                    v.append(1)
                elif near(n, 65, 5):
                    v.append(0)
                else:
                    d.err("low for", n / US)
                    return
            if v[8]:
                d.err("no stop bit")
            c = num_msb(v[:8])
            seen.append(c)
            idle = d.t
            if not answers.get(c):
                continue
            data, tlt, cell = answers[c]
            ok = yield (lambda: d.wire("uio0") == 0, tlt * US)
            if ok:
                d.err("host pulls before the answer")
            for x in [1] + bits_msb(data, 16) + [0]:
                low = int((0.35 if x else 0.65) * cell * US)
                d.drive("uio0", 0)
                yield low
                d.drive("uio0", None)
                if d.wire("uio0") == 0:
                    d.err("both sides pull")
                yield cell * US - low
            idle = d.t - int(0.35 * cell * US)
    b.stim = d = Device(b, script)
    b.push(0, 0x2C, 0x3C, 0xFC, 0x2F)
    b.run(4 * 4300 * US + 1500 * US)
    want = [0x61A5, 1, 0x8001, 1, 0, 0xFFFE, 1]
    ok = rx(b) == want and seen == [0x2C, 0x3C, 0xFC, 0x2F] and not d.bad
    return ok, f"commands {[hex(x) for x in seen]}, host got {[hex(x) for x in rx(b)]}, violations {d.bad[:3]}"


# ------------------------------------------------------------------ FlexRay --
def crc_msb(bits, poly, n, iv):
    r = iv
    for x in bits:
        f = r >> (n - 1) & 1 ^ x
        r = r << 1 & (1 << n) - 1 ^ (poly if f else 0)
    return r


def flexray_frame(fid, cycle, payload):
    """Static frame, channel A: header with CRC-11, payload, CRC-24."""
    head = [0, 0, 1, 1, 1] + bits_msb(fid, 11) + bits_msb(len(payload) // 2, 7)    # reserved, PPI, NFI, sync, startup
    h = head + bits_msb(crc_msb(head[3:], 0x385, 11, 0x1A), 11) + bits_msb(cycle, 6)
    f = h + [q for x in payload for q in bits_msb(x, 8)]
    f += bits_msb(crc_msb(f, 0x5D6DCB, 24, 0xFEDCBA), 24)
    return [num_msb(f[i:i + 8]) for i in range(0, len(f), 8)]


@judge
def flexray_tx(mk):
    b = mk()
    frames = [flexray_frame(17, 5, [0xDE, 0xAD, 0xBE, 0xEF]), flexray_frame(1023, 63, []), flexray_frame(1, 0, [0x00, 0xFF] * 4)]
    for f in frames:
        w = f + [0] * (len(f) & 1)
        b.push(0, len(f) - 1, *[w[i] << 8 | w[i + 1] for i in range(0, len(w), 2)])
    n = sum(24 * (6 + 10 * len(f) + 2 + 40) for f in frames)
    b.run(n + 12000, record=["uo0", "uo1"])
    tr, bad, got = b.trace, [], []
    i, L = 0, len(tr)
    s = next((k for k, x in enumerate(tr) if x & 3 == 3), 0)
    if s > 100:
        bad.append("not idle at the start")
    i, lastend = s, None
    while i < L:
        while i < L and tr[i] & 2:
            if not tr[i] & 1:
                bad.append("TxD low while TxEN# is high")
                break
            i += 1
        if i >= L or bad:
            break
        en = i
        if lastend is not None and en - lastend < 11 * 24:
            bad.append("frames too close")
        while i < L and tr[i] & 1:
            i += 1
        if i - en > 24:
            bad.append(f"TxD falls {i - en} clocks after TxEN#")
        t0 = i
        bit = lambda k: tr[t0 + 24 * k + 12] & 1                    # noqa: E731
        k = 0
        lvl = []
        while t0 + 24 * k + 23 < L and not tr[t0 + 24 * k + 12] & 2:
            if len({x & 1 for x in tr[t0 + 24 * k + 1:t0 + 24 * k + 23]}) != 1:
                bad.append(f"bit {k} is not steady")
                break
            lvl.append(bit(k))
            k += 1
        end = next((j for j in range(t0 + 24 * (k - 1), L) if tr[j] & 2), L)
        if abs(end - (t0 + 24 * k)) > 24:
            bad.append("TxEN# does not end with the frame")
        if lvl[:6] != [0] * 5 + [1]:
            bad.append(f"start sequence {lvl[:7]}")
        by, j = [], 6
        while lvl[j:j + 2] == [1, 0]:
            by.append(num_msb(lvl[j + 2:j + 10]))
            j += 10
        if lvl[j:] != [0, 1]:
            bad.append(f"end sequence {lvl[j:]}")
        got.append(by)
        i = lastend = end
        if bad:
            break
    a = b.decode([("ch", "uo0"), ("en", "uo1")], "flexray:channel=ch:bitrate=2500000:channel_type=A", "flexray")
    txt = " | ".join(a)
    ok = got == frames and not bad and txt.count("Header CRC") == 3 and txt.count("Frame CRC") == 3 and "bad" not in txt.lower()
    return ok, f"{len(got)} frames, violations {bad[:3]}, sigrok {[x for x in a if 'CRC' in x][:6]}"


# ------------------------------------------------------------------ bidirectional DShot --
GCR = [0x19, 0x1B, 0x12, 0x13, 0x1D, 0x15, 0x16, 0x17, 0x1A, 0x09, 0x0A, 0x0B, 0x1E, 0x0D, 0x0E, 0x0F]


def erpm_wire(v12):
    """12-bit eRPM value -> the 21 line levels an ESC sends."""
    c = ~(v12 ^ v12 >> 4 ^ v12 >> 8) & 15
    v = v12 << 4 | c
    g = 0
    for s in (12, 8, 4, 0):
        g = g << 5 | GCR[v >> s & 15]
    lv, out = 0, [0]
    for x in bits_msb(g, 20):                                      # a 1 changes the level
        lv ^= x
        out.append(lv)
    return out


def erpm_value(levels):
    g = [p ^ q for p, q in zip(levels, levels[1:])]
    v = 0
    for i in range(0, 20, 5):
        v = v << 4 | GCR.index(num_msb(g[i:i + 5]))
    c = ~(v >> 4 ^ v >> 8 ^ v >> 12) & 15
    return v >> 4 if c == v & 15 else None


@judge
def bidir_dshot(mk):
    b = mk()

    def frame(t):
        v = t << 1
        return v << 4 | ~(v ^ v >> 4 ^ v >> 8) & 15
    thr = [1046, 48, 2047, 0, 100]
    tele = [(0x123, 30, 1.0), (0xFFF, 26, 1.015), (0x000, 34, 0.985), None, (0xA5C, 30, 1.0)]
    seen = []

    def script(d):
        yield lambda: d.chip("uio0") == 1
        up = d.t
        for te in tele:
            v, prev = [], None
            for k in range(16):
                ok = yield (lambda: d.chip("uio0") == 0, 400 * US)
                if not ok:
                    return
                if k == 0 and d.t - up < 5 * US:
                    d.err("line taken back too soon")
                if prev is not None and abs(d.t - prev - 100) > 3:
                    d.err("bit of", d.t - prev, "clocks")
                prev = d.t
                yield (lambda: d.chip("uio0") != 0, 400)
                if d.chip("uio0") is None:
                    d.err("released inside the frame")
                n = d.t - prev
                v.append(1 if abs(n - 75) <= 3 else 0 if abs(n - 37.5) <= 3.5 else None)
            seen.append(num_msb(v) if None not in v else None)
            end = prev + 100
            ok = yield (lambda: d.chip("uio0") is None, 400)
            if not ok or not -1 <= d.t - end <= 2 * US:
                d.err("released", (d.t - end) / US, "us after the frame")
                return
            up = d.t
            if te is None:
                yield (lambda: d.chip("uio0") is not None, 60 * US)
                if d.chip("uio0") is not None:
                    d.err("gave up too soon")
                continue
            val, delay, rate = te
            yield end + delay * US - d.t
            t0 = d.t
            for k, x in enumerate(erpm_wire(val)):
                d.drive("uio0", x)
                yield max(1, t0 + round((k + 1) * 80 * rate) - d.t)
                if d.chip("uio0") is not None:
                    d.err("both sides drive")
                    return
            d.drive("uio0", None)
            up = d.t
    b.stim = d = Device(b, script)
    b.push(0, *[frame(t) for t in thr])
    b.run(5 * 200 * US)
    r = rx(b)
    want = [t[0] if t else None for t in tele]
    got, i = [], 0
    for te in tele:
        if te is None:
            got.append(None if r[i:i + 1] == [0xFFFF] else "?")
            i += 1
        elif i + 1 < len(r):
            try:
                got.append(erpm_value(bits_msb(r[i], 16) + bits_msb(r[i + 1], 5)))
            except ValueError:
                got.append("?")
            i += 2
    ok = seen == [frame(t) for t in thr] and got == want and len(r) == i and not d.bad
    return ok, f"ESC got {[hex(x) if x is not None else None for x in seen]}, telemetry {got}, violations {d.bad[:3]}"


# ------------------------------------------------------------------ X2444 --
@judge
def x2444_master(mk):
    b = mk()
    ram, st = {}, dict(wel=0)
    log = []

    def script(d):
        yield lambda: d.chip("uo0") == 0 and d.chip("uo1") == 0
        last = -NEVER_AGO
        while True:
            yield lambda: d.chip("uo0") == 1
            t0 = d.t
            if t0 - last < US:
                d.err("CE low for", (t0 - last) / US)
            v, prev, fall = [], None, None
            chg = dict(v=d.chip("uo2"), t=d.t)

            def di(level):
                if d.chip("uo2") != chg["v"]:
                    chg.update(v=d.chip("uo2"), t=d.t)
                    return True
                return d.chip("uo1") == level or d.chip("uo0") == 0
            out = None
            while True:
                while d.chip("uo1") == 0 and d.chip("uo0") == 1:
                    ok = yield (lambda: di(1), 60 * US)
                    if not ok:
                        break
                if d.chip("uo0") == 0 or d.chip("uo1") == 0:
                    break
                n = len(v)
                rd = n >= 8 and v[0] and v[5] and v[6]
                if n == 0 and d.t - t0 < 24:
                    d.err("CE set-up")
                if fall is not None and d.t - fall < 24:
                    d.err("SK low for", (d.t - fall) / US)
                if prev is not None and d.t - prev < US:
                    d.err("SK period of", (d.t - prev) / US)
                if d.t - chg["t"] < 24 and not rd and not (n >= 8 and out):
                    d.err("DI set-up")
                prev = d.t
                v.append(d.chip("uo2"))
                if out is not None and n >= 8:                     # the 9th rising edge brings the second bit
                    k = n - 8 + 1
                    ok = yield (lambda: d.chip("uo1") == 0, 22)    # 375 ns
                    d.drive("ui0", out[k] if k < 16 else 0)
                while d.chip("uo1") == 1:
                    ok = yield (lambda: di(0), 60 * US)
                    if not ok:
                        d.err("SK stuck high")
                        return
                if d.t - prev < 24:
                    d.err("SK high for", (d.t - prev) / US)
                if d.t - chg["t"] < d.t - prev and chg["t"] - prev < 24 and n < 24 and not rd:
                    d.err("DI hold")
                fall = d.t
                if len(v) == 8 and v[0] and v[5] and v[6]:
                    out = bits_msb(ram.get(num_msb(v[1:5]), 0xEEEE), 16)
                    ok = yield (lambda: d.chip("uo1") == 1, 22)
                    d.drive("ui0", out[0])
            if fall is not None and d.t - fall < 24:
                d.err("CE hold")
            last = d.t
            d.drive("ui0", 1)
            op, a = num_msb(v[:8]), num_msb(v[1:5])
            log.append((hex(op), len(v)))
            if len(v) == 8 and op & 0x87 == 0x84:
                st["wel"] = 1
            elif len(v) == 8 and op & 0x87 == 0x80:
                st["wel"] = 0
            elif len(v) == 24 and op & 0x87 == 0x83:
                if st["wel"]:
                    ram[a] = num_msb(v[8:24])
            elif not (len(v) == 24 and op & 0x86 == 0x86):
                d.err(f"instruction {op:#x} with {len(v)} clocks")
    b.stim = d = Device(b, script, ui0=1)
    b.push(0, 0x84, 0x100 | 0xAB, 0xBEEF, 0x100 | 0x83, 0x8001, 0x200 | 0xAE, 0x80, 0x100 | 0xAB, 0x1111, 0x200 | 0xAF, 0x200 | 0x86)
    b.run(8 * 45 * US + 300 * US, record=["uo0", "uo1", "uo2", "ui0"])
    a = b.decode([("cs", "uo0"), ("clk", "uo1"), ("mosi", "uo2"), ("miso", "ui0")],
                 "spi:cs=cs:clk=clk:mosi=mosi:miso=miso:cs_polarity=active-high,x2444m", "x2444m")
    txt = " | ".join(a)
    ok = rx(b) == [0xBEEF, 0xBEEF, 0x8001] and ram == {5: 0xBEEF, 0: 0x8001} and not d.bad and txt.count("0xbeef") == 3 and "WREN" in txt
    return ok, f"host got {[hex(x) for x in rx(b)]}, memory {({hex(k): hex(v) for k, v in ram.items()})}, violations {d.bad[:3]}, sigrok {a[:4]}"
