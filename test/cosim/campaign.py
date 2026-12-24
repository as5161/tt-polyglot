"""Bugs put into the RTL by machine, one at a time, and who notices.

    python3 test/cosim/campaign.py [--n 600] [--shard 0/20] [--seed 1] [--json OUT] [--list]
    python3 test/cosim/campaign.py --sum SHARD.json...

mutate.py holds 42 bugs chosen by hand.  Here every operator, constant,
condition, choice and register assignment of src/ is a candidate (comments and the
formal properties left out), and N of them are drawn at random.  For each one:

  1. Is it a bug at all?  Both designs are turned into gates and a SAT solver
     compares every register's next value, every output and every SRAM pin.  If all are
     equal for every state and input, and every register has the same value in reset, the
     change makes no difference and is not counted.
  2. The lock-step co-simulation against the golden model (run_cosim.py).
  3. If that sees nothing: programs on the whole chip, read from outside (test/rtl),
     then the same after a reset in the middle of another program (fpga/replay/make.py).

A survivor is a real change of behaviour that no test saw: the list to work on.

SPDX-License-Identifier: Apache-2.0
"""
import json
import os
import random
import re
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
SRC = os.path.join(ROOT, "src")
sys.path[:0] = [os.path.join(ROOT, "tools", "prove")]
FILES = ["pg_core.v", "pg_cluster.v", "pg_fifo.v", "pg_host_spi.v", "pg_bank.v", "project.v"]
LIBRARY = ["uart", "spi_", "i2c", "can_", "usb_", "modbus", "ps2", "mil1553", "swd", "manchester", "usb_pd", "ax25", "mdio", "sdcard", "servo",
           "stepper", "ws2812", "edge_capture", "wiegand", "quadrature", "tdm", "spdif", "dshot", "lin_", "eth", "jtag", "morse", "seven", "round3"]
RESET = ["uart_", "spi_", "i2c_", "manchester", "usb_", "can_"]          # programs whose recordings are cut short by a reset


def blank(text):
    """The code with everything that is not synthesised turned to spaces, position for position."""
    out = list(text)

    def wipe(a, b):
        for i in range(a, b):
            if out[i] != "\n":
                out[i] = " "
    for m in re.finditer(r"//[^\n]*|/\*.*?\*/|\(\*.*?\*\)", text, re.S):
        if not m.group(0).startswith("(*)"):
            wipe(m.start(), m.end())
    t = "".join(out)
    depth, start = 0, None
    for m in re.finditer(r"`(ifdef|ifndef|else|endif)\b[^\n]*", t):
        k = m.group(1)
        if k in ("ifdef", "ifndef"):
            depth += 1
            if start is None and k == "ifdef" and re.search(r"FORMAL|PG_SRAM_MACRO|SIM", m.group(0)):
                start = (depth, m.start())
        elif start and depth == start[0]:
            wipe(start[1], m.end())
            start = None
        if k == "endif":
            depth -= 1
    return "".join(out)


def candidates(name, text):
    """[(line, what, start, end, replacement)] for one file."""
    t = blank(text)
    out = []

    def add(m, new, what, a=0, b=None):
        out.append((text.count("\n", 0, m.start(a)) + 1, what, m.start(a), m.end(a if b is None else b), new))
    for old, new in (("==", "!="), ("!=", "=="), ("&&", "||"), ("||", "&&"), (">=", ">")):
        for m in re.finditer(r"(?<![=!<>&|])" + re.escape(old) + r"(?![=&|])", t):
            add(m, new, f"{old} becomes {new}")
    for m in re.finditer(r"(?<= )([+\-&|^])(?= )", t):
        new = {"+": "-", "-": "+", "&": "|", "|": "&", "^": "|"}[m.group(1)]
        add(m, new, f"{m.group(1)} becomes {new}")
    for m in re.finditer(r"(?<= )([<>])(?= )", t):
        add(m, m.group(1) + "=", f"{m.group(1)} becomes {m.group(1)}=")
    for m in re.finditer(r"[!~](?=[\w({])", t):
        add(m, "", f"{m.group(0)} dropped")
    for m in re.finditer(r"\b(\d+)'d(\d+)\b", t):
        w, v = int(m.group(1)), int(m.group(2))
        nv = (v + 1) % (1 << w)
        add(m, f"{w}'d{nv}", f"{m.group(0)} becomes {w}'d{nv}")
    for m in re.finditer(r"\b(\d+)'h([0-9a-fA-F]+)\b", t):
        new = f"{m.group(1)}'h{int(m.group(2), 16) ^ 1:x}"
        add(m, new, f"{m.group(0)} becomes {new}")
    for m in re.finditer(r"\b1'b([01])\b", t):
        add(m, f"1'b{1 - int(m.group(1))}", f"{m.group(0)} inverted")
    for m in re.finditer(r"\?\s*([^?:;(),]+?)\s*:\s*([^?:;(),]+?)\s*(?=[;,)])", t):
        a, b = m.group(1).strip(), m.group(2).strip()
        if a != b:
            add(m, f"? {b} : {a}", "the two sides of ?: swapped")
    for m in re.finditer(r"(?<![\w\])])([A-Za-z_]\w*(?:\[[^\]\n]*\])?)\s*<=\s*([^;<>=]+|[^;]*?);", t):
        if re.search(r"\b(if|for|while)\s*\([^;]*$", t[max(0, m.start() - 60):m.start()].split(";")[-1]) and t[m.end(1):m.end()].count(")") > t[m.end(1):m.end()].count("("):
            continue                                          # a comparison, not an assignment
        add(m, ";", f"{m.group(1)} is not assigned")
    return [(name, *c) for c in out]


# ------------------------------------------------------- is it the same chip? --
def gates(out, src=None):
    """A design as Gates, or None if it does not elaborate."""
    env = dict(os.environ, RESETS=out + ".il", **({"SRC": src} if src else {}))
    return None if run([os.path.join(ROOT, "tools", "prove", "chip_aig.sh"), out], env=env) else Gates(out)


class Gates:
    """An ASCII AIGER file with names, and the reset value of every register."""

    def __init__(self, path):
        with open(path + ".il") as f:
            self.resets = {}
            for cell in f.read().split("\n  end\n"):
                kind, q = re.search(r"cell (\$\w+)", cell), re.search(r"connect \\Q (.*)", cell)
                if q:
                    v = re.search(r"\\ARST_VALUE (\S+)", cell)
                    self.resets[q.group(1)] = (kind.group(1), v and v.group(1))
        self.ands = {}
        with open(path) as f:
            _, _, ni, nl, no, na = f.readline().split()
            ins = [int(f.readline()) for _ in range(int(ni))]
            lat = [[int(x) for x in f.readline().split()] for _ in range(int(nl))]
            outs = [int(f.readline()) for _ in range(int(no))]
            for _ in range(int(na)):
                a, b, c = f.readline().split()
                self.ands[int(a) >> 1] = (int(b), int(c))
            self.names = {"i": {}, "l": {}, "o": {}}                     # every alias -> index
            for line in f:
                m = re.match(r"([ilo])(\d+) (.*)$", line)
                if m:
                    for alias in m.group(3).split():
                        if m.group(1) != "o" or re.match(r"(uo_out|uio_out|uio_oe)\[|.*\.u_bank\.", alias):       # the others are wires inside
                            self.names[m.group(1)][alias] = int(m.group(2))
        self.var = {"i": [x >> 1 for x in ins], "l": [x[0] >> 1 for x in lat]}
        self.points = {"l": [x[1] for x in lat], "o": outs}

    def pairs(self, other, kind):
        """This design's points of a kind and the other's, joined by any name they share; None if one is left over.
        Only the temporaries of Verilog functions have no name."""
        mine, theirs = self.names[kind], other.names[kind]
        out = {k: theirs[alias] for alias, k in mine.items() if alias in theirs}
        return out if set(out) == set(mine.values()) and sorted(out.values()) == sorted(set(theirs.values())) else None


def same(a, b):
    """True if every register, output and SRAM pin of two designs is the same function."""
    from aig import Ctx
    if a.resets != b.resets:
        return False
    x = Ctx(a)
    ea, eb = ({v: x.var((side, v)) for k, v in enumerate(g.var["i"]) if k not in set(g.names["i"].values())} for side, g in (("a", a), ("b", b)))
    pts = []
    for kind in "ilo":
        ab = a.pairs(b, kind)
        if ab is None:
            return False                                       # a register or a pin has gone: certainly not the same
        for i, j in ab.items():
            if kind in a.var:
                ea[a.var[kind][i]] = eb[b.var[kind][j]] = x.var((kind, i))
            if kind in a.points:
                pts.append((a.points[kind][i], b.points[kind][j]))
    la = x.load([p for p, _ in pts], ea)
    x.chip = b
    lb = x.load([q for _, q in pts], eb)
    return all(p == q or x.sat([x.XOR(p, q)]) is None for p, q in zip(la, lb))


def run(cmd, seconds=900, **kw):
    """A return code; a changed design that runs for ever or eats the memory counts as a failure."""
    def limits():
        resource.setrlimit(resource.RLIMIT_AS, (6 << 30, 6 << 30))
        os.setsid()
    p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, preexec_fn=limits, **kw)
    try:
        return p.wait(seconds)
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        p.wait()
        return -1


def judge(m, ref):
    """'same', 'broken' (does not elaborate) or the layer that noticed, or 'survived'."""
    name, _, _, a, b, new = m
    tmp = tempfile.mkdtemp()
    try:
        src = os.path.join(tmp, "src")
        shutil.copytree(SRC, src)
        p = os.path.join(src, name)
        with open(p) as f:
            s = f.read()
        with open(p, "w") as f:
            f.write(s[:a] + new + s[b:])
        changed = gates(os.path.join(tmp, "m.aag"), src)
        if changed is None:
            return "broken"
        if same(ref, changed):
            return "same"
        if name in ("pg_core.v", "pg_cluster.v", "pg_fifo.v", "pg_bank.v"):
            for start, seeds in ((0, 6), (6, 54), (60, 140)):
                if run([sys.executable, os.path.join(HERE, "run_cosim.py"), "--seeds", str(seeds), "--start", str(start), "--cycles", "3000",
                        "--src", src, "--work", os.path.join(tmp, "work")], 600):
                    return "co-simulation"
        if run([os.path.join(ROOT, "test", "rtl", "build.sh"), os.path.join(tmp, "rtl")], env=dict(os.environ, SRC=src)):
            return "broken"
        lib = os.path.join(tmp, "rtl")
        for step in ([["test/rtl/run.py", lib, *LIBRARY[k:k + 10]] for k in range(0, len(LIBRARY), 10)] + [["test/rtl/fuzz.py", lib, "40"]]
                     + [["fpga/replay/make.py", os.path.join(tmp, "replay.bin"), "--rtl", lib, "--invented", "0", *RESET]]):
            if run([sys.executable, os.path.join(ROOT, step[0]), *step[1:]]):
                return "programs on the chip"
        return "survived"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def total(rows):
    count = {v: sum(r["verdict"] == v for r in rows) for v in ("co-simulation", "programs on the chip", "survived", "same", "broken")}
    bugs = count["co-simulation"] + count["programs on the chip"] + count["survived"]
    print(f"\n{bugs - count['survived']}/{bugs} bugs noticed ({count['co-simulation']} by the co-simulation, {count['programs on the chip']} by programs on the chip); "
          f"{count['same']} changes proved to make no difference, {count['broken']} do not compile")
    for r in rows:
        if r["verdict"] == "survived":
            print(f"survived: {r['file']}:{r['line']}: {r['change']}")
    return bugs, count


def main(argv):
    def opt(name, default, conv=int):
        if name in argv:
            i = argv.index(name)
            v = conv(argv[i + 1])
            del argv[i:i + 2]
            return v
        return default
    n, seed = opt("--n", 600), opt("--seed", 1)
    shard = opt("--shard", (0, 1), lambda s: tuple(map(int, s.split("/"))))
    out = opt("--json", None, str)
    if "--sum" in argv:                                        # put the shards of one campaign together
        rows = []
        for f in argv[argv.index("--sum") + 1:]:
            with open(f) as h:
                rows += json.load(h)
        rows.sort(key=lambda r: (r["file"], r["line"], r["change"]))
        total(rows)
        if out:
            with open(out, "w") as f:
                json.dump(rows, f, indent=1)
        return 0
    every = []
    for f in FILES:
        with open(os.path.join(SRC, f)) as h:
            every += candidates(f, h.read())
    random.Random(seed).shuffle(every)
    drawn = every[:n]
    print(f"{len(every)} possible changes in {len(FILES)} files; {len(drawn)} drawn, shard {shard[0]} of {shard[1]}", flush=True)
    mine = [m for i, m in enumerate(drawn) if i % shard[1] == shard[0]]
    if "--list" in argv:
        for m in mine:
            print(f"{m[0]}:{m[1]}: {m[2]}")
        return 0
    tmp = tempfile.mkdtemp()
    ref = gates(os.path.join(tmp, "ref.aag"))
    rows, t0 = [], time.time()
    for m in mine:
        t = time.time()
        v = judge(m, ref)
        rows.append(dict(file=m[0], line=m[1], change=m[2], verdict=v))
        print(f"{v:<22} {m[0]}:{m[1]}: {m[2]}  ({time.time() - t:.0f} s)", flush=True)
    total(rows)
    print(f"({time.time() - t0:.0f} s)")
    if out:
        with open(out, "w") as f:
            json.dump(rows, f, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
