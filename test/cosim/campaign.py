"""Bugs put into the RTL by machine, one at a time, and who notices.

    python3 test/cosim/campaign.py [--n 600] [--shard 0/20] [--seed 1] [--json OUT] [--list]
    python3 test/cosim/campaign.py --sum SHARD.json...

mutate.py holds 42 bugs chosen by hand.  Here every operator, constant,
condition, choice and register assignment of src/ is a candidate (comments and the
formal properties left out), and N of them are drawn at random.  For each one:

  1. Is it a bug at all?  Both designs are turned into gates and a SAT solver
     compares every register's next value, every output and every SRAM pin.  If all are
     equal for every state and input, and every register has the same value in reset, the
     change makes no difference and is not counted.  Nor if a register differs only while
     nobody reads it, like the instruction to inject when none is pending; that is proved too.
  2. The lock-step co-simulation against the golden model (run_cosim.py).
  3. If that sees nothing: the whole chip through its pins, with random SPI frames against the
     register map and with programs read from outside (test/rtl), then the same programs after
     a reset in the middle of another one (fpga/replay/make.py).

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
FILES = ["pg_core.v", "pg_cluster.v", "pg_fifo.v", "pg_host_spi.v", "project.v"]       # pg_bank.v is the SRAM macro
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
    return None if run([os.path.join(ROOT, "tools", "prove", "chip_aig.sh"), out], 240, env=env) else Gates(out)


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

    def reset(self, names):
        """The reset value of the register bit with these names: 0, 1 or None."""
        for n in names:
            m = re.fullmatch(r"(.*?)(?:\[(\d+)\])?", n)
            for reg, k in ((n, 0), (m[1], int(m[2] or 0))):
                if "\\" + reg in self.resets:
                    v = self.resets["\\" + reg][1]
                    return None if v is None else int(v[-1 - k]) if "'" in v else int(v) >> k & 1      # 32 bits are written as a number
        raise KeyError(names)

    def pairs(self, other, kind):
        """This design's points of a kind and the other's, joined by any name they share; None if one is left over.
        Only the temporaries of Verilog functions have no name."""
        mine, theirs = self.names[kind], other.names[kind]
        out = {k: theirs[alias] for alias, k in mine.items() if alias in theirs}
        return out if set(out) == set(mine.values()) and sorted(out.values()) == sorted(set(theirs.values())) else None


# Registers that count only while something else says so: what they hold otherwise, nobody reads.
def _bits(v, name, n):
    return [v(f"{name}[{k}]") for k in range(n)]


CORE, HOST = r"(chip\.u_cluster\.g_core\[\d\])\.", r"(chip\.u_host)\."
READ_WHILE = [
    (CORE + r"exec_ir\[\d+\]", lambda x, v, m: v(m[1] + ".exec_pend")),
    (CORE + r"frac_step", lambda x, v, m: x.any(_bits(v, m[1] + ".divcnt", 16))),
    (CORE + r"jmp_pin_prev", lambda x, v, m: x.any(_bits(v, m[1] + ".dpll_mode", 2))),
    (CORE + r"u_fifos\.(tx|rx)_[rw]p\[2\]", lambda x, v, m: x.eq(_bits(v, m[1] + ".fifo_join", 2), 1 if m[2] == "tx" else 2)),
    (HOST + r"(?:hwdata|waddr)\[\d+\]", lambda x, v, m: v(m[1] + ".hw_en")),
    (HOST + r"shin\[(\d+)\]", lambda x, v, m: x.any(x.eq(_bits(v, m[1] + ".bitcnt", 5), n) for n in range(int(m[2]) + 1, 32))),
    (HOST + r"(?:wr|rd_req|addr\[\d+\])", lambda x, v, m: v(m[1] + ".hdr") ^ 1),
    (HOST + r"rd_next", lambda x, v, m: x.any([v(m[1] + ".hdr") ^ 1, *_bits(v, m[1] + ".bitcnt", 5)])),
    (HOST + r"peek_valid", lambda x, v, m: x.any(v(m[1] + "." + n) for n in ("hdr", "rd_next", "rd_req", "wr")) ^ 1),
]
# What is true in every state that the chip can be in (proved along the way): the host port fetches
# the next word within the first bit, and never while it receives an address.
ALWAYS = [
    lambda x, v: x.OR(v("chip.u_host.hdr") ^ 1, x.any(v("chip.u_host." + n) for n in ("rd_next", "rd_req", "hr_en")) ^ 1),
    lambda x, v: x.OR(v("chip.u_host.hdr") ^ 1, v("chip.u_host.hw_en") ^ 1),
    lambda x, v: x.OR(v("chip.u_host.rd_next") ^ 1, x.eq(_bits(v, "chip.u_host.bitcnt", 5), 0)),
    lambda x, v: x.OR(v("chip.u_host.rd_req") ^ 1, x.any(_bits(v, "chip.u_host.bitcnt", 5)[1:]) ^ 1),
]


def compare(a, b):
    """'same' if every register, output and SRAM pin of two designs is the same function and every
    register has the same reset value.  'unseen' if no pin can ever tell them apart: three clocks
    after the reset both are in the same state, whatever comes in, but for registers that nobody
    reads just then; and from such a pair of states every clock leads to another one.  Otherwise None.
    Taken for granted: the SRAM gives words that were written through the chip, and the host leaves CS
    high for the first clocks after a reset."""
    from aig import Ctx
    x = Ctx(a)
    pair = {kind: a.pairs(b, kind) for kind in "ilo"}
    if None in pair.values():
        return None                                            # a register or a pin has gone: certainly not the same
    shown = {}                                                 # {bank: its read data differs}
    alias, pin, reg = {}, {i: n for n, i in a.names["o"].items()}, a.names["l"]
    for n, i in reg.items():
        alias.setdefault(i, []).append(n)
    odd = {i for i in alias if a.reset(alias[i]) != b.reset(alias[i])}

    def clock(sa, sb, tag, split=(), quiet=False):
        """Both designs for one clock, with the same inputs.  States are {register: literal}; the read data
        of the banks in `split` may differ; quiet: CS is high.  Returns the next states and the pins."""
        ea, eb = ({g.var["l"][k]: v for k, v in s.items()} for g, s in ((a, sa), (b, {pair["l"][i]: v for i, v in sb.items()})))
        for side, g, env in (("a", a, ea), ("b", b, eb)):
            named = set(g.names["i"].values())
            env.update({v: x.var((side, tag, v)) for k, v in enumerate(g.var["i"]) if k not in named})
        for n, i in a.names["i"].items():
            m = re.search(r"g_core\[(\d)\]\.u_bank", n)
            ea[a.var["i"][i]] = v = x.var((tag, n))
            eb[b.var["i"][pair["i"][i]]] = x.var((tag, n, "other")) if m and int(m[1]) in split else v
            if quiet and n == "ui_in[7]":
                facts.append(v)
        out = []
        for g, env, idx in ((a, ea, lambda i: i), (b, eb, None)):
            x.chip = g
            ls = [(i, g.points["l"][i if idx else pair["l"][i]]) for i in alias]
            os_ = [(i, g.points["o"][i if idx else pair["o"][i]]) for i in pin]
            v = x.load([p for _, p in ls + os_], env)
            out.append(({i: p for (i, _), p in zip(ls, v)}, {pin[i]: p for (i, _), p in zip(os_, v[len(ls):])}))
        # the words in the SRAM carry the predecode that the chip wrote with them
        x.chip = a
        for c in range(4):
            word = [ea[a.var["i"][a.names["i"][f"chip.u_cluster.g_core[{c}].u_bank.rdata[{k}]"]]] for k in range(32)]
            pd = x.load([a.points["o"][a.names["o"][f"chip.u_cluster.g_core[{c}].u_bank.wdata[{24 + k}]"]] for k in range(8)],
                        {a.var["l"][reg[f"chip.u_host.hwdata[{k}]"]]: word[k] for k in range(24)})
            facts.append(x.eq(word[24:], pd))
        for c in split:
            idx = [a.names["i"][f"chip.u_cluster.g_core[{c}].u_bank.rdata[{k}]"] for k in range(32)]
            shown[c] = x.any(x.XOR(ea[a.var["i"][i]], eb[b.var["i"][pair["i"][i]]]) for i in idx)
        return out

    def apart(p, q, *given):
        return p != q and x.sat([x.XOR(p, q), *given, *facts]) is not None

    def pins_apart(pa, pb, *given):
        """Pins that can differ; the SRAM looks at its data only when it writes."""
        return [n for n in pa if apart(pa[n], pb[n], *given, *([pa[n.rsplit(".", 1)[0] + ".we"]] if ".u_bank.wdata" in n else []))]
    at = lambda s: lambda n: s[reg[n]]  # noqa: E731
    facts = []
    now = {i: x.var(("l", i)) for i in alias}
    (na, pa), (nb, pb) = clock(now, now, "any")
    if not odd and not any(apart(na[i], nb[i]) for i in alias) and not pins_apart(pa, pb):
        return "same"
    # From the reset: a register without a reset holds anything.
    held = {i: x.var(("held", i)) for i in alias}
    sa, sb = ({i: held[i] if g is a and v is None else x.var(("held", "b", i)) if v is None and i in odd else held[i] if v is None else v
               for i, v in ((i, g.reset(alias[i])) for i in alias)} for g in (a, b))
    assert all(f(x, at(sa)) == 1 for f in ALWAYS)
    split = set()
    for k in range(3):
        (sa, pa), (sb, pb) = clock(sa, sb, f"clock {k}", split, True)
        bad = pins_apart(pa, pb)
        split = {int(re.search(r"g_core\[(\d)\]", n)[1]) for n in bad if ".u_bank.addr" in n}
        if any(".u_bank.addr" not in n for n in bad):
            return None
    if split:
        return None
    facts_reset, facts = facts, facts[:4]
    assert x.sat(facts_reset) is not None
    given = [f(x, at(now)) for f in ALWAYS]
    after = {i for i in alias if sa[i] != sb[i] and x.sat([x.XOR(sa[i], sb[i]), *facts_reset]) is not None}
    loose, more = {}, after | {i for i in alias if apart(na[i], nb[i], *given)}
    # The word that the SRAM of a stopped core shows is of no use while the host sends an address.
    idle, stale = lambda v, c: x.AND(v("chip.u_host.hdr"), v(f"chip.u_cluster.en[{c}]") ^ 1), set()
    while True:
        for i in more:
            loose[i] = next(((m, f) for n in alias[i] for r, f in READ_WHILE if (m := re.fullmatch(r, n))), None)
            if loose[i] is None:
                return None
        # Two states that agree but for the loose registers, which agree while they are read.
        now2 = {i: x.var(("other", i)) if i in loose else v for i, v in now.items()}
        facts = []
        (na, pa), (nb, pb) = clock(now, now2, "again", stale)
        given = [f(x, at(now)) for f in ALWAYS] + [x.AND(f(x, at(now), m), x.XOR(now[i], now2[i])) ^ 1 for i, (m, f) in loose.items()]
        given += [x.OR(idle(at(now), c), shown[c] ^ 1) for c in stale]
        assert x.sat([*given, *facts]) is not None             # there are such states
        assert not any(x.sat([f(x, at(na)) ^ 1, *given, *facts]) for f in ALWAYS)
        bad = {n: int(m[1]) if (m := re.search(r"g_core\[(\d)\]\.u_bank\.addr", n)) else None for n in pins_apart(pa, pb, *given)}
        if any(c is None or apart(pa[n], pb[n], *given, idle(at(na), c) ^ 1) for n, c in bad.items()):
            return None
        if any(apart(na[i], nb[i], *given, f(x, at(na), m)) for i, (m, f) in loose.items()):
            return None
        more = {i for i in alias if i not in loose and apart(na[i], nb[i], *given)}      # they pass it on
        if not more and set(bad.values()) <= stale:
            break
        stale |= set(bad.values())
    if any(x.sat([x.XOR(sa[i], sb[i]), f(x, at(sa), m), *facts_reset]) is not None for i, (m, f) in loose.items()):
        return None                                            # it is read at once
    return "unseen"


def run(cmd, seconds=900, **kw):
    """A return code; a changed design that runs for ever or eats the memory counts as a failure."""
    def limits():
        resource.setrlimit(resource.RLIMIT_AS, (4 << 30, 4 << 30))
        os.setsid()
    p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, preexec_fn=limits, **kw)
    try:
        return p.wait(seconds)
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        p.wait()
        return -1


def judge(m, ref):
    """'same', 'unseen', 'broken' (does not elaborate), the layer that noticed, or 'survived'."""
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
        equal = compare(ref, changed)
        if equal:
            return equal
        if name in ("pg_core.v", "pg_cluster.v", "pg_fifo.v", "pg_bank.v"):
            for start, seeds in ((0, 6), (6, 54), (60, 140)):
                if run([sys.executable, os.path.join(HERE, "run_cosim.py"), "--seeds", str(seeds), "--start", str(start), "--cycles", "3000",
                        "--src", src, "--work", os.path.join(tmp, "work")], 600):
                    return "co-simulation"
        if run([os.path.join(ROOT, "test", "rtl", "build.sh"), os.path.join(tmp, "rtl")], env=dict(os.environ, SRC=src)):
            return "broken"
        lib = os.path.join(tmp, "rtl")
        for step in ([["test/rtl/host.py", lib]] + [["test/rtl/run.py", lib, *LIBRARY[k:k + 10]] for k in range(0, len(LIBRARY), 10)] + [["test/rtl/fuzz.py", lib, "40"]]
                     + [["fpga/replay/make.py", os.path.join(tmp, "replay.bin"), "--rtl", lib, "--invented", "0", *RESET]]):
            if run([sys.executable, os.path.join(ROOT, step[0]), *step[1:]]):
                return "the chip at its pins"
        return "survived"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def total(rows):
    count = {v: sum(r["verdict"] == v for r in rows) for v in ("co-simulation", "the chip at its pins", "survived", "same", "unseen", "broken")}
    bugs = count["co-simulation"] + count["the chip at its pins"] + count["survived"]
    print(f"\n{bugs - count['survived']}/{bugs} bugs noticed ({count['co-simulation']} by the co-simulation, {count['the chip at its pins']} by tests at the chip's pins); "
          f"{count['same'] + count['unseen']} changes proved to make no difference at any pin, {count['broken']} do not compile")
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
