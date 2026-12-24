"""Every remote control of a public collection, learned by the chip from its recordings.

    test/rtl/build.sh build/rtl; tools/prove/chip_aig.sh build/chip.aag
    test/learn/remotes.sh build/ir                   # fetches the recordings and builds the judge
    python3 test/learn/remotes.py build/rtl build/ir [--aig build/chip.aag] [--shard K/N] [--json FILE] [names]
    python3 test/learn/remotes.py --sum FILE ...     # the tables of all shards
    ./pg hear FILE.ir [BUTTON ...]                   # one remote, with everything about it

The recordings are the raw signals of the Flipper-IRDB (CC0): what an infrared
receiver showed while somebody pressed a button of a real remote control, with
all its jitter, glitches and repeat codes.  Each one is played to pin ui3 of the
chip's RTL.  Core 3 records the edges; the host finds the coding from the edges
alone (learn.hear), writes a program with timing contracts, has it proved on the
chip's RTL and loads it into core 3, which sends the message on uo2.  Then

  - every time on uo2 is compared with the one in the recording;
  - IRremoteESP8266, the infrared library of the Arduino world, reads both.  It
    knows more than 120 protocols by name; the learner knows none.

Of every remote the program learned from the first button is also asked to say
the others, and once more after it has heard the first one that it cannot say.

SPDX-License-Identifier: Apache-2.0
"""
import collections
import glob
import json
import math
import multiprocessing
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path[:0] = [os.path.join(ROOT, "tools"), os.path.join(ROOT, "test", "rtl"), os.path.join(ROOT, "tools", "prove")]
import rtl_bench as rb  # noqa: E402
from polyglot import bench, learn, timing  # noqa: E402
from polyglot.asm import assemble  # noqa: E402

US = 60                                           # clocks in a microsecond
DIV = 60                                          # the recorder's tick: 1 us, so that runs up to 65 ms have a length
REST = 70_000                                     # microseconds: longer rests of a recording are cut to this
CAPTURE = "tools/polyglot/run_capture.pga"


def raw_signals(path):
    """[(button, [mark, space, mark ... in microseconds])] of a Flipper Zero's .ir file."""
    out, name, raw = [], None, False
    for line in open(path, errors="replace"):
        key, _, value = line.strip().partition(":")
        if key == "name":
            name = value.strip()
        elif key == "type":
            raw = value.strip() == "raw"
        elif key == "data" and raw:
            try:
                out.append((name, [int(x) for x in value.split()]))
            except ValueError:
                pass
    return out


def recordings(root):
    """{file: its raw signals}, every signal once."""
    out, seen = {}, set()
    for path in sorted(glob.glob(os.path.join(glob.escape(root), "**", "*.ir"), recursive=True)):
        for name, d in raw_signals(path):
            if tuple(d) not in seen:
                seen.add(tuple(d))
                out.setdefault(os.path.relpath(path, root), []).append((name, d))
    return out


def clean(d):
    """[(1 for a mark or 0, microseconds)]: runs of no length and the rests at both ends left out."""
    out = []
    for i, x in enumerate(d):
        if x > 0:
            if out and out[-1][0] != i & 1:
                out[-1] = (out[-1][0], out[-1][1] + x)
            else:
                out.append((1 - (i & 1), x))
    while out and not out[0][0]:
        out.pop(0)
    while out and not out[-1][0]:
        out.pop()
    return [(lv, min(x, REST) if not lv else x) for lv, x in out]


def runs_of(trace):
    """[(mark, microseconds)] of uo2 sampled every microsecond; a mark is low, as at the receiver."""
    out, last, at = [], trace[0] & 1, 0
    for i, v in enumerate(trace):
        if v & 1 != last:
            out.append((1 - last, i - at))
            last, at = v & 1, i
    return out + [(1 - last, len(trace) - at)]


def learn_one(d, prover, log=lambda s: None):
    """One recording, start to finish.  Returns (result, protocol or None, what was heard)."""
    sig = clean(d)
    if not sig:
        return dict(why="nothing in it"), None, None
    total = sum(x for _, x in sig)
    if total > 8_000_000 or len(sig) < 3:
        return dict(why="a single pulse" if len(sig) < 3 else "longer than 8 s"), None, None
    ev, t = [], 1000 * US
    for lv, x in sig:
        ev.append((t, {19: 1 - lv}))
        t += x * US
    ev.append((t, {19: 1}))
    b = rb.ChipBench(stim=bench.Steps(ev, {19: 1}))
    log("listening")
    try:
        b.load(3, CAPTURE, patch=lambda s: s.replace(".clkdiv  15", f".clkdiv  {DIV}"))
        b.run(t + REST * US)
        log("learning")
        try:
            p, said = learn.hear(learn.capture_runs([w & 0xFFFF for w in b.rx[3]], DIV))
        except ValueError as e:
            return dict(why=str(e)), None, None
        try:
            src = learn.write_program(p)
            prog = assemble(src, "learned")
        except Exception as e:
            return dict(why=f"no program: {str(e)[:60]}", kind=p.kind), None, None
        con = timing.check_directives(prog)
        r = dict(kind=p.kind, protocol=repr(p), words=len(prog.words), contracts=len(con), heard=len(said), sent=0, runs=0, why="")
        if not con or any(c["status"] != "PASS" for c in con):
            r["why"] = "a contract does not hold"
            return r, p, said
        r.update(src=src, checks=[dict(spec=c["spec"], status=c["status"], detail=c["detail"]) for c in con])
        log("proving")
        if prover and (bad := prover(prog)):
            r["why"] = f"not proved: {bad[:2]}"
            return r, p, said
        # Say everything that could be read, with the rests of the recording.
        log("speaking")
        b.swap(3, src)
        want, div, say = [], prog.cfg["clkdiv"], []
        for frame, rest, head, bits in said:
            if bits is not None:
                say.append((learn.host_words(p, bits, head), [(lv, max(1, round(x / div)) * div) for lv, x in p.parts(bits, head)]))
                want.append([[(1 - lv, x / US) for lv, x in frame], rest and rest / US])
            elif want:
                want[-1][1] = None                   # something is missing here: no matter for how long
        still = lambda parts: next(i for i, (lv, _) in enumerate(parts) if lv != p.idle)  # noqa: E731
        b.run(200 * US, record=["uo2"], every=US, drain=False)
        for i, ((words, parts), (_, rest)) in enumerate(zip(say, want)):
            b.push(3, *words)
            wait = min(rest, REST) * US if rest else max(REST * US, p.gap + 1000 * US)        # not before the program is ready
            wait -= sum(x for _, x in parts[::-1][:still(parts[::-1])])
            if i + 1 < len(say):
                wait -= sum(x for _, x in say[i + 1][1][:still(say[i + 1][1])])
            else:
                wait = 2000 * US
            b.run(round(sum(x for _, x in parts) + wait), record=["uo2"], every=US, drain=False)
        b.run(1000 * US, record=["uo2"], every=US, drain=False)
        out = runs_of(b.trace)[1:-1]
        r.update(sent=len(want), clocks=b.t)
        k, worst, far = 0, 0, 0
        dev = collections.Counter()
        for frame, rest in want:
            got = out[k:k + len(frame)]
            r["out"] = out
            if [lv for lv, _ in got] != [lv for lv, _ in frame]:
                r["why"] = "the chip sent something else"
                return r, p, said
            for (_, x), (_, y) in zip(got, frame):
                q = abs(x - y)
                worst = max(worst, q)
                far += q > 100 and q > y / 4
                dev[min(30, math.ceil(100 * q / y))] += 1
            if k + len(frame) < len(out) and rest and abs(out[k + len(frame)][1] - rest) > max(200, rest / 50):
                r["why"] = f"a rest of {out[k + len(frame)][1]} us for {rest:.0f}"
                return r, p, said
            k += len(frame) + 1
            r["runs"] += len(frame)
        if k != len(out) + 1:
            r["why"] = "the chip sent more than that"
        r.update(worst=round(worst, 1), far=far, dev=dict(dev))
        # The same frames as numbers, for the judge: from the recording and from the pin.
        r["lines"], r["out"] = messages(want, out), out
        return r, p, said
    finally:
        b.close()


def messages(want, out):
    """[(recorded, sent)]: what lies between two rests of 50 ms or more, in microseconds."""
    pairs, a, b, k = [], [], [], 0
    for frame, rest in want:
        a += [round(x) for _, x in frame]
        b += [x for _, x in out[k:k + len(frame)]]
        k += len(frame) + 1
        if rest and rest < 50_000 and k <= len(out):
            a.append(round(rest))
            b.append(out[k - 1][1])
        else:
            pairs.append((a, b))
            a, b = [], []
    if a:
        pairs.append((a[:-1], b[:-1]))
    return pairs


def judge(reader, lines):
    """[(protocol, bits, value, plain words)] that IRremoteESP8266 reads in lists of microseconds."""
    if not lines:
        return []
    text = "".join("x " + " ".join(map(str, x)) + "\n" for x in lines)
    out = subprocess.run([reader], input=text, capture_output=True, text=True, check=True).stdout
    return [tuple((x.split("\t") + ["", ""])[1:5]) for x in out.splitlines()]


def says(p, sig):
    """What the program learned for p can say of another recording: [(its frame, the chip's)] or None."""
    said = p.read([(1, None)] + [(1 - lv, x * US) for lv, x in sig] + [(1, None)])
    return said and [([round(x / US) for _, x in f], [round(x / US) for _, x in p.runs(b, h)]) for f, _, h, b in said if b is not None]


def remote(job):
    """All buttons of one remote."""
    path, buttons = job
    res, learned = [], []
    for name, d in buttons:
        t0 = time.time()
        r, p, said = learn_one(d, PROVER)
        if "lines" in r:
            first, cut = [], clean(d)
            for lv, x in cut:                        # the whole first message of the recording, as it is
                if not lv and x >= 50_000:
                    break
                first.append(x)
            pairs = r.pop("lines")
            got = judge(READER, [first] + [x for y in pairs for x in y])
            r["read"] = got[0][:3]
            r["pairs"] = [(got[1 + 2 * i], got[2 + 2 * i]) for i in range(len(pairs))]
        for k in ("src", "checks", "out"):
            r.pop(k, None)
        r.update(file=path, button=name, seconds=round(time.time() - t0, 1))
        res.append(r)
        if p and not r["why"]:
            learned.append((name, clean(d), p))
    # What the first button teaches about the others, and the first and one more.
    cross = []
    if len(learned) > 1:
        p, taught = learned[0][2], {0}
        for step in range(3):
            left = [i for i in range(len(learned)) if i not in taught]
            can = {i: s for i in left if (s := says(p, learned[i][1]))}
            got = judge(READER, [x for i in can for x in max(can[i], key=lambda y: len(y[0]))])
            same = sum(a[:3] == b[:3] for a, b in zip(got[::2], got[1::2]) if named(a))
            cross.append((step + 1, len(left), len(can), sum(named(a) for a in got[::2]), same))
            rest = [i for i in left if i not in can]
            if not rest:
                break
            taught.add(rest[0])
            try:
                runs = [(1, None)] + [(1 - lv, x * US) for lv, x in learned[rest[0]][1]] + [(1, None)]
                q, _ = learn.hear(runs, p.frames)
                assemble(learn.write_program(q), "learned")
                p = q
            except Exception:
                pass
    return path, res, cross


def named(x):
    return x[0] not in ("", "-", "UNKNOWN") and x[1] != "0"


def setup(lib, aig, reader):
    global PROVER, READER
    rb.open_lib(lib)
    PROVER, READER = None, reader
    if aig:
        import prove
        from aig import Chip
        chip = Chip(aig)
        PROVER = lambda prog: prove.refine(chip, 3, prog)[0]  # noqa: E731


def table(data):
    res = [r for d in data for _, rs, _ in d for r in rs]
    good = [r for r in res if not r["why"]]
    print(f"{len(res)} recordings of {sum(len(d) for d in data)} remotes; {len(good)} learned, proved and sent by the chip "
          f"({100 * len(good) / len(res):.1f} %), {sum(r['clocks'] for r in good) / 1e9:.1f} billion clocks")
    for why, n in collections.Counter(r["why"] for r in res if r["why"]).most_common():
        print(f"  not: {n:4d}  {why}")
    print("codings: " + ", ".join(f"{k} {n}" for k, n in collections.Counter(r["kind"] for r in good).most_common())
          + f"; at most {max(r['words'] for r in good)} words; {sum(r['contracts'] for r in good)} contracts")
    print(f"frames: {sum(r['heard'] for r in good)} heard, {sum(r['sent'] for r in good)} sent")
    dev = collections.Counter()
    for r in good:
        for k, n in r["dev"].items():
            dev[int(k)] += n
    n = sum(dev.values())
    print(f"times: {n} compared with the recording; " + ", ".join(
        f"{100 * sum(v for k, v in dev.items() if k <= lim) / n:.2f} % within {lim} %" for lim in (5, 10, 20)))
    near = [r for r in good if not r["far"]]
    print(f"  all of them within 25 % or 100 us in {len(near)} recordings; {sum(r['far'] for r in good)} are not, in the other {len(good) - len(near)}")
    know = [r for r in good if any(named(a) for a, _ in r["pairs"])]
    same = [r for r in know if all(a[:3] == b[:3] for a, b in r["pairs"] if named(a))]
    more = [r for r in know if r not in same and all(a[:3] == b[:3] or a[2] and b[2].lower().startswith(a[2].lower()) for a, b in r["pairs"] if named(a))]
    kinds = collections.Counter(next(a[0] for a, _ in r["pairs"] if named(a)) for r in know)
    lost = [r for r in good if named(r["read"]) and r not in know]
    print(f"IRremoteESP8266 finds one of its protocols in {len(know)} of the recordings and reads the same from the chip in {len(same)}, "
          f"the same and the frame after it in {len(more)}")
    print(f"  only from the chip, not from the recording: {sum(not any(named(a) for a, _ in r['pairs']) and any(named(b) for _, b in r['pairs']) for r in good)}")
    print(f"  only from the recording: {len(know) - len(same) - len(more) + len(lost)}")
    print(f"  {len(kinds)} protocols: " + ", ".join(f"{k} {n}" for k, n in kinds.most_common()))
    for r in [r for r in know if r not in same and r not in more] + lost:
        print("   ", r["file"], "|", r["button"], "|", next(((a[:3], b[:3]) for a, b in r["pairs"] if a[:3] != b[:3]), r["read"]))
    x = [c for d in data for _, _, c in d if c]
    for step in range(3):
        c = [y[min(step, len(y) - 1)] for y in x]
        full = sum(y[1] == y[2] for y in c)
        print(f"taught {step + 1} button{'s' * (step > 0)} of a remote: says {sum(y[2] for y in c)} of the {sum(y[1] for y in c)} others; "
              f"{full} of {len(x)} remotes complete; the judge reads {sum(y[4] for y in c)} of {sum(y[3] for y in c)}")


def hear(path, names, lib, aig):
    """One file for a reader: what the chip makes of its buttons."""
    setup(lib, aig, None)
    bad = 0
    for name, d in raw_signals(path):
        if names and name not in names:
            continue
        r, p, said = learn_one(d, PROVER)
        bad += bool(r["why"])
        print(f"{name}: {r.get('protocol', '')}")
        if r["why"]:
            print(f"    {r['why']}")
            continue
        for bits, n in collections.Counter("".join(map(str, b)) for *_, b in said if b).items():
            print(f"    {len(bits)} bits {int(bits, 2):0{(len(bits) + 3) // 4}X}" + (f", {n} times" if n > 1 else ""))
        print(f"    {r['words']} words, {r['contracts']} contracts proved; {r['runs']} times sent, the farthest {r['worst']:.0f} us from the recording")
        if len(names) == 1:
            print("\n" + r["src"])
    return 1 if bad else 0


def main(argv):
    def opt(name, default=None):
        if name in argv:
            i = argv.index(name)
            v = argv[i + 1]
            del argv[i:i + 2]
            return v
        return default
    if argv[:1] == ["--sum"]:
        table([json.load(open(f)) for f in argv[1:]])
        return 0
    if argv[:1] == ["--hear"]:
        return hear(argv[3], argv[4:], argv[1], argv[2])
    aig, shard, out = opt("--aig"), opt("--shard", "0/1"), opt("--json")
    jobs, limit = int(opt("--jobs", os.cpu_count())), int(opt("--limit", 0))
    lib, ir, *names = argv
    k, n = map(int, shard.split("/"))
    todo = [(f, b[:limit] if limit else b) for f, b in recordings(os.path.join(ir, "irdb")).items() if not names or any(x in f for x in names)]
    todo.sort(key=lambda j: -sum(sum(min(x, REST) for x in d) for _, d in j[1]))
    todo = todo[k::n]
    data, t0 = [], time.time()
    with multiprocessing.Pool(jobs, setup, (lib, aig, os.path.join(ir, "irread"))) as pool:
        for path, res, cross in pool.imap_unordered(remote, todo):
            data.append((path, res, cross))
            ok = sum(not r["why"] for r in res)
            print(f"{ok:3d}/{len(res):<3d} {path}" + "".join(f"\n        {r['button']}: {r['why']}" for r in res if r["why"]), flush=True)
    if out:
        json.dump(data, open(out, "w"))
    print()
    table([data])
    print(f"{time.time() - t0:.0f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
