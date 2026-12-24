"""Record what goes into the chip in every test, for replay on a Basys 3.

    ./pg test uart_tx                                  # builds build/rtl
    python3 fpga/replay/make.py build/replay.bin [--invented 100] [--rtl build/rtl] [names]

Runs the library, the blind rounds and invented protocols on the RTL, and keeps
for each bench the SPI frames and the levels of the other inputs, clock for clock, and a
32-bit digest of all 24 outputs on every clock.  Each recording is played back into
the RTL twice: into a new chip, and into one that was reset in the middle of
another recording, at any clock, SPI frame or not.  The same digest both times
means that the reset clears everything that could reach a pin.

SPDX-License-Identifier: Apache-2.0
"""
import ctypes as C
import json
import os
import random
import struct
import sys
import time
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path[:0] = [os.path.join(ROOT, *p.split("/")) for p in ("tools", "test/rtl", "test/sigrok", "test/learn")]
import rtl_bench as rb  # noqa: E402
from polyglot import bench  # noqa: E402

MAGIC = b"PGR1"


def opened(path):
    rb.open_lib(path)
    L, p, i, u = rb.LIB, C.c_void_p, C.c_int, C.c_uint32
    for name, res, args in [("chip_tap", None, [i]), ("chip_tap_end", i, [p]), ("chip_tap_n", i, [p, i]), ("chip_tap_words", None, [p, i, C.c_char_p]),
                            ("chip_tap_digest", u, [p]), ("chip_tap_clocks", C.c_uint64, [p]), ("play_new", p, []),
                            ("play_run", C.c_uint64, [p, C.c_char_p, i, C.c_char_p, i, C.c_uint64])]:
        f = getattr(L, name)
        f.restype, f.argtypes = res, args
    return L


def words(L, c, which):
    n = L.chip_tap_n(c, which)
    buf = C.create_string_buffer(4 * n + 1)
    L.chip_tap_words(c, which, buf)
    return buf.raw[:4 * n]


def main(argv):
    def opt(name, default):
        if name not in argv:
            return default
        i = argv.index(name)
        v = argv[i + 1]
        del argv[i:i + 2]
        return v
    n, rtl = int(opt("--invented", 100)), opt("--rtl", os.path.join(ROOT, "build", "rtl"))
    out, names = argv[0], argv[1:]
    L = opened(rtl)
    bench.Bench = rb.ChipBench
    L.chip_tap(1)
    taken = []
    close = rb.ChipBench.close

    def closing(self):                                     # a bench gives up its recording when it closes
        if self.c:
            L.chip_tap_end(self.c)
            taken.append((words(L, self.c, 0), words(L, self.c, 1), L.chip_tap_digest(self.c), L.chip_tap_clocks(self.c)))
        close(self)
    rb.ChipBench.close = closing
    import invent
    import runner
    from run import module
    todo = [(c["name"], lambda f=c["fn"]: f(None)[0]) for c in runner.load_cases()]
    todo += [(f.__name__, lambda f=f: f()[0]) for f in module("heldout_run", "heldout/run.py").CASES]
    todo += [(k, lambda f=f: f()[0]) for k, _, f in module("round3_run", "heldout/round3/run.py").cases()]
    todo += [(f"invented {s}", lambda s=s: invent.round_trip(s)["ok"]) for s in range(1000, 1000 + n)]
    used, before, r = L.play_new(), None, random.Random(1)
    index, blob, bad, t0 = [], bytearray(), 0, time.time()
    for name, test in todo:
        if names and not any(x in name for x in names):
            continue
        taken.clear()
        ok = test()
        for b in rb.LIVE:
            b.close()
        rb.LIVE.clear()
        for k, (a, b, digest, clocks) in enumerate(taken):
            fresh = L.play_run(L.play_new(), a, len(a) // 4, b, len(b) // 4, 0)
            a0, b0, n0 = before or (a, b, clocks)
            L.play_run(used, a0, len(a0) // 4, b0, len(b0) // 4, r.randrange(12, n0))
            again = L.play_run(used, a, len(a) // 4, b, len(b) // 4, 0)
            before = a, b, clocks
            same = fresh == again and fresh & 0xFFFFFFFF == digest
            bad += not (ok and same)
            index.append(dict(name=name + (f" ({k + 1} of {len(taken)})" if len(taken) > 1 else ""), a=len(a) // 4, b=len(b) // 4, digest=digest, clocks=clocks))
            blob += a + b
            if not same or not ok:
                print(f"PROBLEM {name}: test {'passes' if ok else 'FAILS'}, digests {digest:08x} {fresh:016x} {again:016x}", flush=True)
    head = json.dumps(index).encode()
    body = zlib.compress(bytes(blob), 9)
    with open(out, "wb") as f:
        f.write(MAGIC + struct.pack("<II", len(head), len(body)) + head + body)
    print(f"{len(index)} recordings of {len(todo) if not names else len(names)} tests, {sum(x['clocks'] for x in index):,} clocks, "
          f"{len(blob) / 1e6:.1f} MB for the board, {os.path.getsize(out) / 1e6:.1f} MB in {out}; {bad} problems ({time.time() - t0:.0f} s)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
