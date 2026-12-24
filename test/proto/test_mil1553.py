"""MIL-STD-1553B: programs/mil1553_rt.pga and mil1553_bc.pga against an
independent encoder and decoder of whole messages (syncs, contiguous words,
odd parity, response time), written from the standard.

    python3 test/proto/test_mil1553.py

SPDX-License-Identifier: Apache-2.0
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..", "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))

from polyglot.bench import Bench  # noqa: E402

HALF = 30        # 0.5 us at 60 MHz
P = "programs/"


def odd_parity(w):
    return 1 ^ (bin(w & 0xFFFF).count("1") & 1)


def encode(words, bad=None):
    """Bus+ levels of contiguous words [(is_command_or_status, word)] as (level, clocks).
    `bad` = index of a word sent with the wrong parity."""
    seg = []
    for n, (cs, w) in enumerate(words):
        seg += [(1, 3 * HALF), (0, 3 * HALF)] if cs else [(0, 3 * HALF), (1, 3 * HALF)]
        for b in [(w >> i) & 1 for i in range(15, -1, -1)] + [odd_parity(w) ^ (n == bad)]:
            seg += [(b, HALF), (1 - b, HALF)]
    return seg + [(0, 10)]


def steps(seg, t, pin):
    """(time, {pin: level}) list for a bench stimulus, and the time after it."""
    ev = []
    for lvl, dur in seg:
        ev.append((t, {pin: lvl}))
        t += dur
    return ev, t


def decode(tr):
    """Messages on the wire from per-clock samples {bit 0 = Bus+, bit 1 = Bus-}:
    [(first clock, last clock, [(is_command_or_status, word)])], or a string saying what is wrong."""
    out, i, n = [], 0, len(tr)
    while True:
        while i < n and tr[i] == 0:
            i += 1
        if i >= n:
            return out
        start, words = i, []
        while i < n and tr[i] != 0:
            half = [tr[i + k * HALF + d] for k in range(40) for d in (4, HALF // 2, HALF - 5)] \
                if i + 40 * HALF <= n else []
            if not half:
                return f"message cut short at {i}"
            if any(len(set(half[3 * k:3 * k + 3])) != 1 or half[3 * k] not in (1, 2) for k in range(40)):
                return f"level changes inside a half bit after {i}"
            h = half[::3]
            if h[:6] == [1, 1, 1, 2, 2, 2]:
                cs = 1
            elif h[:6] == [2, 2, 2, 1, 1, 1]:
                cs = 0
            else:
                return f"bad sync {h[:6]} at {i}"
            bits = []
            for a, b in zip(h[6::2], h[7::2]):
                if a == b:
                    return f"no transition in the middle of a bit after {i}"
                bits.append(1 if a == 1 else 0)
            w = sum(b << (15 - k) for k, b in enumerate(bits[:16]))
            if bits[16] != odd_parity(w):
                return f"even parity on {w:04X}"
            words.append((cs, w))
            i += 40 * HALF
        out.append((start, i, words))


def response_us(end_of_command, start_of_status):
    """Response time as the standard measures it: from the middle of the last
    parity bit to the middle of the status sync."""
    return (start_of_status + 3 * HALF - (end_of_command - HALF)) / 60


def main():
    from polyglot.asm import assemble
    fails = 0

    def check(name, ok, detail=""):
        nonlocal fails
        print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))
        fails += not ok

    def terminal(patch=None, rt=5, msg=((1, 0x2C42),), answer=(2, 0x2800, 0x1234, 0xFFFF), bad=None):
        """One message to the terminal: (words the host got, messages it sent, response time, flags)."""
        ev, end = steps(encode(list(msg), bad), 300, 16)

        class Stim:
            def __call__(s, t):
                v = 0
                for t0, x in ev:
                    if t0 <= t:
                        v = x[16]
                return {16: v}
        b = Bench(stim=Stim())
        src = lambda s: (patch or (lambda q: q))(s.replace("RT 1 ", f"RT {rt} "))  # noqa: E731
        b.load(0, P + "mil1553_rt.pga", patch=src)
        b.push(0, *answer)
        b.run(end + 3 * 40 * HALF + 2000, record=["uo4", "uo5"])
        d = decode([x & 3 for x in b.trace])
        t0 = d[0][0] if isinstance(d, list) and d else None
        lat = None if t0 is None else response_us(end - 10, t0 + b.t0)
        return [w & 0xFFFF for w in b.rx[0]], d, lat, b.flags

    rx, d, lat, fl = terminal()
    ok = rx == [0x2C42] and isinstance(d, list) and [m[2] for m in d] == [[(1, 0x2800), (0, 0x1234), (0, 0xFFFF)]] \
        and 4 <= lat <= 12 and fl & 14 == 6
    check("transmit command: status and two data words, contiguous, in time", ok, f"{lat and round(lat, 2)} us")
    rx, d, lat, fl = terminal(msg=((1, 0x2823), (0, 0), (0, 0xFFFF), (0, 0xAAAA)), answer=(0, 0x2800))
    ok = rx == [0x2823, 0, 0xFFFF, 0xAAAA] and isinstance(d, list) and [m[2] for m in d] == [[(1, 0x2800)]] and 4 <= lat <= 12
    check("receive command with three data words: all delivered, then the status", ok, f"{lat and round(lat, 2)} us")
    rx, d, lat, fl = terminal(msg=((1, 0x3023), (0, 0), (0, 0xFFFF), (0, 0xAAAA)))
    check("command and data for another terminal: silent", d == [] and rx == [0x3023])
    rx, d, lat, fl = terminal(bad=0)
    check("command with even parity: silent, error flag", d == [] and rx == [] and fl & 8)
    rx, d, lat, fl = terminal(msg=((1, 0x2822), (0, 7), (0, 9)), bad=2)
    check("data word with even parity: silent, error flag", d == [] and rx == [0x2822, 7] and fl & 8)
    rx, d, lat, fl = terminal(answer=())
    check("no answer queued: silent", d == [] and rx == [0x2C42])

    src = open(os.path.join(ROOT, P, "mil1553_rt.pga"), encoding="utf-8").read()
    for name, a, c in [("clock divider 6", ".clkdiv  5", ".clkdiv  6"),
                       ("IEEE polarity", "manchester thomas", "manchester ieee"),
                       ("status sync of 0.5 us", "set pins, 1     [17]         ; its sync", "set pins, 1     [5]         ; its sync"),
                       ("LSB first", ".shift   out left", ".shift   out right"),
                       ("parity not inverted", "mov osr, !crc", "mov osr, crc"),
                       ("answers at once", "set x, 14", "set x, 0"),
                       ("answers any address", "jmp x!=y idle", "nop")]:
        assert a in src
        assemble(src.replace(a, c), "mutant")
        p = lambda s, a=a, c=c: s.replace(a, c)  # noqa: E731
        rx, d, lat, _ = terminal(p)
        good = isinstance(d, list) and [m[2] for m in d] == [[(1, 0x2800), (0, 0x1234), (0, 0xFFFF)]] and 4 <= lat <= 12
        rx, d2, _, _ = terminal(p, msg=((1, 0x3023),))
        rx3, d3, _, _ = terminal(p, msg=((1, 0x2823), (0, 0), (0, 0xFFFF), (0, 0xAAAA)), answer=(0, 0x2800))
        good = good and d2 == [] and rx3 == [0x2823, 0, 0xFFFF, 0xAAAA]
        check(f"mutant caught: {name}", not good)
    print("mil1553:", "all passed" if not fails else f"{fails} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
