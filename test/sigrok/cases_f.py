"""Protocol cases, part 6: the limits in the standards and datasheets.

A decoder is forgiving: it reads a bus whose clock is low for 2.9 us where the
standard wants 4.7.  Here the pins are measured, and every time has to be inside
the limits that the other side is guaranteed.  (Written after the mutation study
of the programs; it found that i2c_master itself was too quick around START and STOP.)

SPDX-License-Identifier: Apache-2.0
"""
from polyglot.bench import pin

from cases_d import *  # noqa: F401,F403
from cases_d import extend

INF = float("inf")


def pulses(b, name):
    """[(level, start, length)] of a recorded pin in microseconds, the first and last run left out."""
    k, us = b.chans.index(pin(name)), b.every / 60
    out, at, last = [], 0, b.trace[0] >> k & 1
    for i, x in enumerate(b.trace):
        v = x >> k & 1
        if v != last:
            out.append((last, at * us, (i - at) * us))
            last, at = v, i
    return out[1:]


def within(seen, limits):
    """seen: {what: [microseconds]}; limits: {what: (least, most)}."""
    bad = [f"{k} {v:.2f} us, not {limits[k][0]} to {limits[k][1]}" for k, vs in seen.items() for v in vs
           if not limits[k][0] - 1e-6 <= v <= limits[k][1] + 1e-6]
    missing = [k for k in limits if not seen.get(k)]
    if missing:
        bad.append(f"never seen: {missing}")
    return not bad, "; ".join(bad[:3]) if bad else "limits kept: " + ", ".join(f"{k} {min(v):.2f}" for k, v in seen.items())


# --------------------------------------------------- I2C, UM10204 table 10, standard mode --
I2C = {"tLOW": (4.7, INF), "tHIGH": (4.0, INF), "tHD;STA": (4.0, INF), "tSU;STA": (4.7, INF), "tSU;STO": (4.0, INF), "tBUF": (4.7, INF),
       "tSU;DAT": (0.25, INF), "tHD;DAT": (0.3, INF)}


def i2c_times(b, scl, sda):
    c, d = ([x >> b.chans.index(pin(p)) & 1 for x in b.trace] for p in (scl, sda))
    seen = {k: [] for k in I2C}
    fall = rise = data = start = stop = None
    busy = False
    for i in range(1, len(c)):
        if c[i] != c[i - 1]:
            if c[i]:
                if fall is not None:
                    seen["tLOW"].append((i - fall) / 60)
                if data is not None and fall is not None and data > fall:
                    seen["tSU;DAT"].append((i - data) / 60)
                rise = i
            else:
                if rise is not None and busy and start is None:
                    seen["tHIGH"].append((i - rise) / 60)
                if start is not None:
                    seen["tHD;STA"].append((i - start) / 60)
                    start = None
                fall = i
        if d[i] != d[i - 1]:
            if c[i] and c[i - 1]:
                if not d[i]:
                    if stop is not None:
                        seen["tBUF"].append((i - stop) / 60)
                        stop = None
                    if rise is not None:
                        seen["tSU;STA"].append((i - rise) / 60)
                    start, busy = i, True
                else:
                    seen["tSU;STO"].append((i - rise) / 60)
                    stop, busy = i, False
            elif not c[i]:
                if fall is not None and busy:
                    seen["tHD;DAT"].append((i - fall) / 60) if data is None or data < fall else None
                data = i
    return seen


def i2c_limits(which):
    """Two transactions with a repeated START, two bytes each way, and the host late with the second byte to send."""
    def fn(patch):
        if which == "master":
            b = i2c_bench(patch_master=patch)  # noqa: F405
            scl, sda = "uio4", "uio5"
        else:
            m = open(os.path.join(ROOT, P + "i2c_master.pga")).read()  # noqa: F405
            m = m.replace(".define SCL 4", ".define SCL 6").replace(".side    uio4 1", ".side    uio6 1") \
                 .replace(".set     uio5 1", ".set     uio7 1").replace(".out     uio5 1", ".out     uio7 1").replace(".in      uio5", ".in      uio7")
            b = Bench(nets=[("uio4", "uio6"), ("uio5", "uio7")])  # noqa: F405
            b.load(0, m)
            b.load(1, P + "i2c_target.pga", patch=patch)  # noqa: F405
            scl, sda = "uio4", "uio5"
        b.push(1, 0x5A)
        b.push(0, 0xA120, 0x37A0, 0x2AE0, 0xA160, 0x3FC0, 0x7FE0)
        b.run(150_000, record=[scl, sda])
        b.push(1, 0xA5, 0x3C)                                        # the target has been holding SCL for this
        b.push(0, 0xA120, 0x6AE0, 0xA160, 0x7FE0)
        b.run(200_000, record=[scl, sda])
        ok, msg = within(i2c_times(b, scl, sda), I2C)
        d = [x for x in ann(b, [("SCL", scl), ("SDA", sda)], "i2c:scl=SCL:sda=SDA", "i2c") if x.startswith("Data")]  # noqa: F405
        want = ["Data write: DE", "Data write: AB", "Data read: 5A", "Data read: A5", "Data write: AB", "Data read: 3C"]
        got = [w & 0xFF for w in b.rx[1]]
        return ok and d == want and got == [0xDE, 0xAB, 0xAB], f"I2C {msg}" + ("" if d == want else f"; read {d}")
    return fn


extend("i2c_master", i2c_limits("master"))
extend("i2c_target", i2c_limits("target"))


# ----------------------------------------------------------- one-pin protocols, by pulse --
def timed(prog, words, us, pin_, sort, limits, every=1):
    """Run a transmitter and sort each pulse of one pin into a named limit (or None: free)."""
    def fn(patch):
        b = Bench()  # noqa: F405
        b.load(0, P + prog, patch=patch)  # noqa: F405
        b.push(0, *words)
        b.run(int(us * 60), record=[pin_], every=every)
        seen = {}
        for lv, _, d in pulses(b, pin_):
            k = sort(lv, d)
            if k:
                seen.setdefault(k, []).append(d)
        return within(seen, limits)
    return fn


extend("lin_tx", timed("lin_tx.pga", [0x100, 0x3C, 0x11, 0x22], 4000, "uo1",
                       lambda lv, d: "break" if not lv and d > 600 else "delimiter or bits" if lv else None,
                       {"break": (13 * 52.083 - 1, 20 * 52.083), "delimiter or bits": (52.0, INF)}))
extend("dmx512_tx", timed("dmx512_tx.pga", [0x100, 0x55, 0x55, 0xFF], 1000, "uo0",
                          lambda lv, d: "BREAK" if not lv and d > 60 else None, {"BREAK": (92, 1e6)}))


# ---------------------------------------------------------------- NEC remote, carrier and all --
def nec(patch):
    """Every burst is an unbroken 38 kHz carrier, one third on, and every burst and space has its length."""
    from test_ir_nec import words_for
    b = Bench()  # noqa: F405
    b.load(0, P + "ir_nec_tx.pga", patch=patch)  # noqa: F405
    b.push(0, *words_for(0x59, 0x16), *words_for(0xA1, 0xE0))
    b.run(int(0.19 * 60e6), record=["uo2"], every=2)
    r = pulses(b, "uo2")
    bursts, cur = [], None
    for lv, at, d in r:
        if lv:
            if cur and abs(at - cur["last"] - 26.3) < 0.2:
                cur["n"] += 1
            else:
                cur = {"at": at, "n": 1}
                bursts.append(cur)
            cur["last"] = at
            if not 8.6 <= d <= 8.95:
                return False, f"a carrier pulse of {d:.2f} us"
    marks = [x["n"] * 26.3 for x in bursts]
    gaps = [q["at"] - p["last"] - 26.3 for p, q in zip(bursts, bursts[1:])]
    if len(bursts) != 68:
        return False, f"{len(bursts)} bursts, not 2 x 34"
    vals = []
    for f in (0, 34):
        if not 8900 <= marks[f] <= 9100 or not 4400 <= gaps[f] <= 4600 or any(not 540 <= m <= 585 for m in marks[f + 1:f + 34]):
            return False, f"leader {marks[f]:.0f} + {gaps[f]:.0f} us, bursts {min(marks[f + 1:f + 34]):.0f} to {max(marks[f + 1:f + 34]):.0f}"
        bits = [0 if 530 <= g <= 595 else 1 if 1650 <= g <= 1725 else None for g in gaps[f + 1:f + 33]]
        if None in bits:
            return False, "a space that is neither 0 nor 1"
        vals.append([sum(x << i for i, x in enumerate(bits[k:k + 8])) for k in range(0, 32, 8)])
    ok = vals == [[0x59, 0xA6, 0x16, 0xE9], [0xA1, 0x5E, 0xE0, 0x1F]] and gaps[33] >= 39_000
    return ok, f"carrier unbroken, leader {marks[0]:.0f} + {gaps[0]:.0f} us, {vals}, {gaps[33] / 1000:.1f} ms between frames"


extend("ir_nec_tx", nec)
