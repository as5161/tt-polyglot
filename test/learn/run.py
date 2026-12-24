"""Learn a protocol from its waveform on the chip, prove the program that comes
out, and speak the protocol with data that was never seen.

    test/rtl/build.sh build/rtl
    python3 test/learn/run.py build/rtl [--aig build/chip.aag] [names]

For every unknown transmitter: core 0 plays it (a library program the learner
never looks at), core 3 captures the line with run_capture.pga, the host learns the
coding from a few frames (tools/polyglot/learn.py) and writes a program.  Then the
transmitter sends data that was not in those frames; the learned program is given
the same bits and both waveforms go to the same external decoder.

SPDX-License-Identifier: Apache-2.0
"""
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path[:0] = [os.path.join(ROOT, "tools"), os.path.join(ROOT, "test", "rtl"), os.path.join(ROOT, "test", "sigrok"),
                os.path.join(ROOT, "tools", "prove")]
import rtl_bench as rb  # noqa: E402
from polyglot import bench, learn, timing  # noqa: E402
from polyglot.asm import assemble  # noqa: E402

bench.Bench = rb.ChipBench
P = "programs/"
CAP = "tools/polyglot/run_capture.pga"


def capture(u, values):
    """One frame per value on ui3, captured by core 3: [(level, clocks)]."""
    if callable(u.source):
        ev, t = [], 6000
        for v in values:
            at = t
            for lv, us in u.source(v):
                ev.append((at, {19: lv}))
                at += round(us * 60)
            ev.append((at, {19: u.idle}))
            t += int(u.ms * 60_000)
        b = rb.ChipBench(stim=bench.Steps(ev, {19: u.idle}))
        b.load(3, CAP)
        b.run(t)
    else:
        name, pin, words = u.source
        b = rb.ChipBench(nets=[(pin, "ui3")])
        b.load(0, P + name + ".pga")
        b.load(3, CAP)
        b.run(6000)
        for v in values:
            b.push(0, *(words(v) if words else [v]))
            b.run(int(u.ms * 60_000))
    return learn.capture_runs([w & 0xFFFF for w in b.rx[3]])


def original(u, values, every):
    """The unknown transmitter's own waveform for these values, as a bench trace."""
    b = rb.ChipBench()
    if callable(u.source):
        b.load(0, ".program quiet\n.side uo2 1\nx:\n    jmp x side 0\n")
        b.run(10, record=["uo2"], every=every)
        tr = bytearray([u.idle] * (60_000 // every))
        for v in values:
            t, k = 0.0, 0
            for lv, us in u.source(v):
                t += us * 60
                m = round(t / every)
                tr += bytes([lv]) * (m - k)
                k = m
            tr += bytes([u.idle]) * max(0, int(u.ms * 60_000) // every - k)
        b.trace = tr
        return b
    name, pin, words = u.source
    b.load(0, P + name + ".pga")
    b.run(6000, record=[pin], every=every)
    for v in values:
        b.push(0, *(words(v) if words else [v]))
        b.run(int(u.ms * 60_000), record=[pin], every=every)
    return b


def spoken(src, frames, ms, every):
    """The learned program in core 3 sending these frames (host words)."""
    b = rb.ChipBench()
    b.load(3, src)
    b.run(int(ms * 30_000), record=["uo2"], every=every)       # decoders want to see the line idle first
    for w in frames:
        b.push(3, *w)
        b.run(int(ms * 60_000), record=["uo2"], every=every)
    return b


def read(u, b):
    if u.judge is None:                                      # no outside decoder: compare the runs themselves
        r = learn_runs(b)
        return [f"{lv}:{round(d / 60 / 50)}" for lv, d in r]
    if u.judge == "vpw":
        from cases_b import vpw_decode
        return [bytes(f).hex() for f in vpw_decode(b.trace, 60 / b.every)[0]]
    return b.decode([("D", b.pinname)], *u.judge)


def learn_runs(b):
    v = [x & 1 for x in b.trace]
    e = [i for i in range(1, len(v)) if v[i] != v[i - 1]]
    return [(v[a], (c - a) * b.every) for a, c in zip(e, e[1:]) if (c - a) * b.every < 600_000]


def main(argv):
    from unknown import UNKNOWN
    rb.open_lib(argv.pop(0))
    chip = None
    if "--aig" in argv:
        i = argv.index("--aig")
        from aig import Chip
        chip = Chip(argv[i + 1])
        del argv[i:i + 2]
    show = "--show" in argv
    argv = [a for a in argv if a != "--show"]
    bad = 0
    for u in UNKNOWN:
        if argv and not any(a.lower() in u.name.lower() for a in argv):
            continue
        rng = random.Random(u.name)
        train, test = [u.values(rng) for _ in range(4)], [u.values(rng) for _ in range(5)]
        try:
            p = learn.learn(capture(u, train))
            src = learn.write_program(p)
            prog = assemble(src, "learned")
        except Exception as e:
            print(f"FAIL {u.name:<14} {type(e).__name__}: {e}")
            bad += 1
            continue
        if show:
            print(src)
        # Frames never seen: read them with the learned coding, then let the learned program say them.
        _, frames = learn.frames_of(capture(u, test))
        bits = [p.bits(f) for f in frames]
        ok = len(frames) == len(test) and all(b is not None for b in bits)
        want = got = []
        if ok:
            every = 60 if u.ms > 3 else 6
            ref = original(u, test, every)
            ref.pinname = "uo2" if callable(u.source) else u.source[1]
            new = spoken(src, [learn.host_words(p, b) for b in bits], u.ms, every)
            new.pinname = "uo2"
            want, got = read(u, ref), read(u, new)
            if u.judge is None:
                ok = len(want) == len(got) > 0
            else:
                ok = want == got and len(want) > 0
        con = timing.check_directives(prog)
        proved = bool(con) and all(r["status"] == "PASS" for r in con)
        note = f"{len(con)} contracts"
        if chip:
            import prove
            pb, _ = prove.refine(chip, 3, prog)
            proved = proved and not pb
            note += " proved on the RTL" if proved else f" NOT proved {pb[:2]}"
        ok = ok and proved
        bad += not ok
        print(f"{'PASS' if ok else 'FAIL'} {u.name:<14} {p!r}; {len(prog.words)} words, {note}; {len(frames)}/{len(test)} new frames, "
              f"decoder: {[x for x in got if len(x) > 2][:4]}" + ("" if ok else f" want {[x for x in want if len(x) > 2][:4]}"), flush=True)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
