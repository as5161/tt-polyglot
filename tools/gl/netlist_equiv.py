#!/usr/bin/env python3
"""Formal equivalence: RTL (src/) vs a gate-level netlist of tt_um_polyglot.

    python3 tools/gl/netlist_equiv.py NETLIST.v LIBERTY.lib [--workdir DIR]

WORK IN PROGRESS.  On a local IHP synthesis of the design (same 2,329 flops as
the chip) this proves 1,906 of 2,970 $equiv cells (host interface, all
configuration registers, PC, dividers); the core datapath and FIFOs are still
unproven.  An induction counterexample shows a FIFO push on one side only with
all paired state equal, so some state or logic is still unpaired.

Both designs are flattened.  The gate side gets its cell functions from the
liberty file.  The four SRAM macros are cut out on both sides (`expose -evert`):
their outputs become shared free inputs and their inputs become compared outputs,
so the proof holds for any SRAM contents.  Registers are paired by name
(synthesis keeps RTL register names on flop outputs).  A register that resets to 1
is stored inverted by the IHP reset-to-0 flops, and its name is usually lost; those
flops are paired with the unmatched RTL register bits by comparing the named
registers and inputs that feed their next-state logic, and added as inverted
equivalences.  The pairing only proposes candidates: every pair is proven
by `equiv_induct` like the name matches, and an equivalence that is not proven fails the
run.  Exit 0 only if every $equiv cell (all registers, all outputs, all SRAM
inputs) is proven.

Runs with yosys or YoWASP (`YOSYS=yowasp-yosys`), which only sees files under
the current directory: run it from the repository root with a work directory
inside it.

SPDX-License-Identifier: Apache-2.0
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from collections import defaultdict

RTL = ["src/project.v", "src/pg_host_spi.v", "src/pg_cluster.v", "src/pg_core.v",
       "src/pg_fifo.v", "src/pg_bank.v"]
MACRO = "src/macros/RM_IHPSG13_1P_256x32_c2_bm_bist.v"
TOP = "tt_um_polyglot"


def yosys(script, log, wd):
    exe = os.environ.get("YOSYS") or ("yosys" if shutil.which("yosys") else "yowasp-yosys")
    path = os.path.join(wd, os.path.basename(log) + ".ys")
    open(path, "w").write(script)
    r = subprocess.run([exe, "-q", "-l", log, path], capture_output=True, text=True)
    if r.returncode:
        sys.exit(f"yosys failed ({log}):\n{r.stdout[-2000:]}{r.stderr[-2000:]}")


def gold_front():
    return (f"read_verilog -lib {MACRO}\n"
            f"read_verilog -DPG_SRAM_MACRO {' '.join(RTL)}\n"
            f"hierarchy -top {TOP}\nproc\nflatten\nmemory -nomap\nmemory_map\nopt_clean\nopt -sat\nopt_clean\n"
            f"expose -evert c:*u_bank.sram\n")


def gate_front(net, lib):
    return (f"read_verilog -lib {MACRO}\nread_liberty -ignore_miss_func {lib}\n"
            f"read_verilog {net}\nhierarchy -top {TOP}\nflatten\nopt_clean\nopt -sat\nopt_clean\n"
            f"expose -evert c:*u_bank.sram\n")


# ------------------------------------------------------------------ pairing --
def load(path):
    m = json.load(open(path))["modules"][TOP]
    driver = {}                    # bit -> (cell name, port)
    for n, c in m["cells"].items():
        for p, d in c.get("port_directions", {}).items():
            if d == "output":
                for b in c["connections"][p]:
                    if isinstance(b, int):
                        driver[b] = (n, p)
    names = defaultdict(list)      # bit -> [(netname, index)]
    for nn, info in m["netnames"].items():
        if nn.startswith("$") or info.get("hide_name"):
            continue
        for i, b in enumerate(info["bits"]):
            if isinstance(b, int):
                names[b].append((nn, i))
    ports = {}
    for pn, info in m["ports"].items():
        for i, b in enumerate(info["bits"]):
            if isinstance(b, int) and info["direction"] == "input":
                ports[b] = f"{pn}[{i}]"
    return m, driver, names, ports


def is_ff(t):
    return "dff" in t.lower()


def ff_bits(m):
    """bit of Q -> (cell, index, reset value or None)."""
    out = {}
    for n, c in m["cells"].items():
        if not is_ff(c["type"]):
            continue
        q = c["connections"]["Q"]
        rv = None
        if "ARST_VALUE" in c.get("parameters", {}):
            v = c["parameters"]["ARST_VALUE"]
            rv = [int(x) for x in reversed(v)] if isinstance(v, str) else [(int(v) >> i) & 1 for i in range(len(q))]
        elif c["type"].startswith("$_DFF_P") and len(c["type"]) == 10:
            rv = [int(c["type"][-2])] * len(q)          # $_DFF_PP0_ / $_DFF_PN1_ ...
        for i, b in enumerate(q):
            out[b] = (n, i, rv[i] if rv else None)
    return out


def support(m, driver, ffq, bit, cache):
    """Register outputs and input-port bits feeding `bit` combinationally."""
    if bit in cache:
        return cache[bit]
    res, stack, seen = set(), [bit], set()
    while stack:
        b = stack.pop()
        if b in seen or not isinstance(b, int):
            continue
        seen.add(b)
        if b in ffq:
            res.add(("ff", b))
            continue
        d = driver.get(b)
        if d is None:
            res.add(("in", b))
            continue
        c = m["cells"][d[0]]
        for p, dirn in c["port_directions"].items():
            if dirn == "input":
                stack.extend(c["connections"][p])
    cache[bit] = frozenset(res)
    return cache[bit]


def ff_inputs(c, i):
    """Input bits that decide bit i of a (possibly multi-bit) flop: D[i] and
    every control input (enable, resets), never the clock."""
    w = len(c["connections"]["Q"])
    out = []
    for p, bs in c["connections"].items():
        if p in ("Q", "CLK", "C") or c["port_directions"].get(p) != "input":
            continue
        out += [bs[i]] if len(bs) == w and w > 1 else bs
    return out


def pair(wd):
    gm, gdrv, gnames, gports = load(os.path.join(wd, "gold.json"))
    tm, tdrv, tnames, tports = load(os.path.join(wd, "gate.json"))
    gff, tff = ff_bits(gm), ff_bits(tm)

    keep = {ln.split("/", 1)[1].strip() for ln in open(os.path.join(wd, "keep.sel")) if "/" in ln}

    def gname(b):                       # the RTL register name of a gold flop bit
        own = [n for n in gnames[b] if n[0] in keep]
        return min(own or gnames[b])
    gold_reg = {b: gname(b) for b in gff if gnames.get(b)}
    gold_by_name = {v: b for b, v in gold_reg.items()}
    # gate flop bits that carry an RTL register name
    tmap = {}
    for b in tff:
        for nm in tnames.get(b, []):
            if nm in gold_by_name:
                tmap[b] = nm
                break
    t_un = [b for b in tff if b not in tmap]
    g_un = [b for b in gold_reg if gold_reg[b] not in set(tmap.values())]
    paired = {}                          # gate bit -> (gold name, inverted)

    def sig(m, drv, ports, ffq, b, label, cache):
        c = m["cells"][ffq[b][0]]
        s = set()
        for ib in ff_inputs(c, ffq[b][1]):
            for kind, x in support(m, drv, ffq, ib, cache):
                if kind == "in":
                    s.add(ports.get(x, "?"))
                elif x == b:
                    s.add("SELF")
                else:
                    s.add(label(x))
        return frozenset(s)

    gcache, tcache = {}, {}

    def fanout(m, drv, ffq, cache):
        """flop bit -> labels of the flops whose next state it feeds."""
        out = defaultdict(set)
        for b, (cn, i, _) in ffq.items():
            for ib in ff_inputs(m["cells"][cn], i):
                for kind, x in support(m, drv, ffq, ib, cache):
                    if kind == "ff" and x != b:
                        out[x].add(b)
        return out
    gfan = fanout(gm, gdrv, gff, gcache)
    tfan = fanout(tm, tdrv, tff, tcache)
    for _ in range(4):                   # repeat: a new pair can resolve another's support
        rev = {v[0]: k for k, v in paired.items()}

        def glab(x):
            return gold_reg.get(x, f"gold?{x}")

        def tlab(x):
            if x in tmap:
                return tmap[x]
            if x in paired:
                return paired[x][0]
            return f"gate?{x}"
        gs = {b: sig(gm, gdrv, gports, gff, b, glab, gcache) for b in g_un if gold_reg[b] not in rev}
        new = 0
        for tb in t_un:
            if tb in paired:
                continue
            ts = sig(tm, tdrv, tports, tff, tb, tlab, tcache)
            hits = [gb for gb, s in gs.items() if s == ts]
            tf = frozenset(tlab(x) for x in tfan[tb])

            def jac(a, b):
                return len(a & b) / max(1, len(a | b))

            def score(gb):
                gf = frozenset(glab(x) for x in gfan[gb])
                return jac(gs[gb], ts) + jac(gf, tf)
            if len(hits) > 1 or (not hits and _ > 0):
                # same (or, once exact pairs are done, nearly the same) inputs:
                # take the clear best match on inputs + fanout; the proof decides
                pool = hits or list(gs)
                sc = sorted(((score(gb), gb) for gb in pool), key=lambda x: x[0], reverse=True)
                ok = sc and sc[0][0] >= 1.5 and (len(sc) == 1 or sc[0][0] - sc[1][0] >= 0.2)
                hits = [sc[0][1]] if ok else []
            if len(hits) == 1:
                gb = hits[0]
                inv = gff[gb][2] != tff[tb][2]
                paired[tb] = (gold_reg[gb], inv)
                del gs[gb]
                new += 1
        if not new and _ > 0:
            break
    left_t = [b for b in t_un if b not in paired]
    left_g = [gold_reg[b] for b in g_un if gold_reg[b] not in {v[0] for v in paired.values()}]
    return paired, left_t, left_g, tff, tm


# ------------------------------------------------------------------ main --
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("netlist")
    ap.add_argument("liberty")
    ap.add_argument("--workdir", default="eqwork")
    a = ap.parse_args()
    wd = a.workdir
    os.makedirs(wd, exist_ok=True)
    net = os.path.join(wd, "gate_in.v")
    lib = os.path.join(wd, "cells.lib")
    if os.path.abspath(a.netlist) != os.path.abspath(net):
        shutil.copy(a.netlist, net)
    if os.path.abspath(a.liberty) != os.path.abspath(lib):
        shutil.copy(a.liberty, lib)

    yosys(gold_front()
          + f"select -set keep x:* t:*dff* %co1 w:* %i %u\nselect -write {wd}/keep.sel @keep\n"
          + f"techmap\nopt_clean\nwrite_json {wd}/gold.json\n",
          f"{wd}/dump_gold.log", wd)
    yosys(gate_front(net, lib) + f"write_json {wd}/gate.json\n", f"{wd}/dump_gate.log", wd)

    paired, left_t, left_g, tff, tm = pair(wd)
    print(f"register bits paired structurally: {len(paired)} "
          f"(inverted {sum(1 for v in paired.values() if v[1])}); "
          f"unpaired gate flops {len(left_t)}, unpaired RTL bits {len(left_g)}")
    for g in left_g[:20]:
        print("  RTL register bit with no gate partner:", g)

    # name each paired gate flop (inverted where needed) in a patched netlist
    text = open(net).read()
    # find the netlist flop instance driving each paired bit via its JSON cell name
    adds, eq_lines = [], []
    for k, (b, (gnm, inv)) in enumerate(sorted(paired.items())):
        cell = tff[b][0]                          # e.g. "$flatten\_44084_.$auto$...$create_ff"
        m = re.match(r"\$flatten\\?(\S+?)\.\$", cell)
        inst = m.group(1) if m else None
        q = None
        if inst:
            mm = re.search(r"\s" + re.escape(inst) + r"\s*\((.*?)\);", text, re.S)
            if mm:
                qq = re.search(r"\.Q\(([^)]*)\)", mm.group(1))
                q = qq.group(1).strip() if qq else None
        if not q:
            sys.exit(f"cannot locate the netlist flop for {cell}")
        w = f"\\__pq{k} "
        adds.append(f"  (* keep *) wire {w};\n  assign {w} = {'~' if inv else ''}{q};\n")
        eq_lines.append(f"equiv_add -try \\{gnm[0]}_gold[{gnm[1]}] \\__pq{k}_gate")
    text = re.sub(r"\nendmodule\s*$", "\n" + "".join(adds) + "endmodule\n", text.rstrip() + "\n")
    patched = os.path.join(wd, "gate_pq.v")
    open(patched, "w").write(text)

    script = (gold_front()
              + "select -set keep x:* t:*dff* %co1 w:* %i %u\nasync2sync\n"
              + "rename -hide w:* @keep %d\nopt_clean\nrename tt_um_polyglot gold\ndesign -stash gold\n"
              + gate_front(patched, lib)
              + f"select -read {wd}/keep.sel\nselect -set keep % w:__pq* %u\nselect -clear\nasync2sync\n"
              + "rename -hide w:* @keep %d\nopt_clean\nrename tt_um_polyglot gate\ndesign -stash gate\n"
              + "design -copy-from gold -as gold gold\ndesign -copy-from gate -as gate gate\n"
              + "equiv_make gold gate equiv\nhierarchy -top equiv\ncd equiv\n"
              + "\n".join(eq_lines) + "\ncd ..\n"
              + "equiv_induct -seq 2\ntee -o " + wd + "/status.txt equiv_status\n")
    yosys(script, f"{wd}/equiv.log", wd)
    st = open(os.path.join(wd, "status.txt")).read()
    m = re.search(r"Found (\d+) \$equiv cells.*?Of those cells (\d+) are proven and (\d+) are unproven", st, re.S)
    if not m:
        m2 = re.search(r"Found (\d+) \$equiv cells", st)
        tot = int(m2.group(1)) if m2 else 0
        ok = "Equivalence successfully proven" in st
        print(st.strip().splitlines()[-1] if st.strip() else "no status")
        print(f"$equiv cells: {tot}, all proven: {ok}")
        sys.exit(0 if ok and tot and not left_g else 1)
    tot, pr, un = map(int, m.groups())
    print(f"$equiv cells: {tot}, proven {pr}, unproven {un}")
    for line in st.splitlines():
        if "Unproven" in line:
            print(" ", line.strip()[:160])
    sys.exit(0 if un == 0 and not left_g else 1)


if __name__ == "__main__":
    main()
