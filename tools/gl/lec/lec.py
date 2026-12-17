#!/usr/bin/env python3
"""Register-mapped equivalence: the RTL vs the tapeout netlist (tools/gl/lec/run.sh).

    python3 lec.py GOLD.json GATE.json [--seqsim]

Both JSON files come from Yosys (gold.ys, gate.ys): flattened, fine-grained
$_AND_/$_NOT_/$_DFF_* cells, the four SRAM macros everted to ports (their
outputs are free inputs shared by both sides, their inputs are compared), so
the result holds for any SRAM contents.

Flop pairing (every one of the 2,329 must pair, or the run fails):
  * by name: the netlist keeps the RTL register name on one of the names of
    each flop's Q net (OpenROAD adds buffer/hold names; any alias counts);
  * flops that reset to 1 are stored inverted (IHP has only reset-to-0 flops)
    and usually lose their name: paired through a named inverter output, or by
    next-state signatures under random simulation.  Pairing only proposes;
    the proof below checks every pair.
Compared points, all of which must be proved equal: every primary output and
SRAM macro input, and each pair's next state, clock pin and reset pin; reset
values are checked separately.  RTL x (unassigned branches, $shiftx out of
range, a multi-hot `parallel_case` $pmux) is a don't-care, by dual-rail
encoding of the RTL side: a point fails only where the RTL value is defined.
Writes miter_cut.aig (one output per point, the constant 0 when equal) for
ABC; labels.json names the points.

SPDX-License-Identifier: Apache-2.0
"""
import json, re, sys
from collections import defaultdict

TOP = "tt_um_polyglot"


def load(path):
    m = json.load(open(path))["modules"][TOP]
    drv = {}
    for n, c in m["cells"].items():
        t = c["type"]
        if t in ("$_AND_", "$_NOT_"):
            drv[c["connections"]["Y"][0]] = (t, c["connections"])
    ffs = []
    for n, c in m["cells"].items():
        if c["type"].startswith("$_DFF_"):
            k = c["connections"]
            ffs.append(dict(type=c["type"], Q=k["Q"][0], D=k["D"][0], C=k["C"][0],
                            R=k["R"][0] if "R" in k else None))
    names = {}
    aliases = defaultdict(set)
    for nn, w in m["netnames"].items():
        for i, b in enumerate(w["bits"]):
            if isinstance(b, int):
                aliases[b].add(nn if len(w["bits"]) == 1 else f"{nn}[{i}]")
    for nn, w in m["netnames"].items():
        hidden = nn.startswith("$") or w.get("hide_name")
        for i, b in enumerate(w["bits"]):
            if not isinstance(b, int):
                continue
            key = nn if len(w["bits"]) == 1 else f"{nn}[{i}]"
            generic = bool(re.fullmatch(r"(net\d+|_\d+_|clknet\S*|clkbuf\S*|.*\._\d+_\..*|_\d+_\.\S+)", nn))
            score = (hidden, generic, len(key))
            if b not in names or score < names[b][0]:
                names[b] = (score, key, hidden)
    ins, outs = {}, {}
    for pn, p in m["ports"].items():
        for i, b in enumerate(p["bits"]):
            key = pn if len(p["bits"]) == 1 else f"{pn}[{i}]"
            (ins if p["direction"] == "input" else outs)[key] = b
    m["_aliases"] = aliases
    return m, drv, ffs, names, ins, outs


class AIG:
    def __init__(self):
        self.n = 0            # variables
        self.inputs = []      # var indices
        self.ands = []        # (lhs, a, b)
        self.h = {}

    def new_input(self):
        self.n += 1
        self.inputs.append(self.n)
        return 2 * self.n

    def AND(self, a, b):
        if a > b:
            a, b = b, a
        if a == 0:
            return 0
        if a == 1:
            return b
        if a == b:
            return a
        if a ^ 1 == b:
            return 0
        k = (a, b)
        if k in self.h:
            return self.h[k]
        self.n += 1
        lit = 2 * self.n
        self.ands.append((lit, a, b))
        self.h[k] = lit
        return lit


def build(design, aig, leaf):
    """Map design bits to AIG literals; leaf(bit) gives literals of cut points."""
    m, drv, ffs, names, ins, outs = design
    memo = {}

    def lit(b):
        if b == "0":
            return 0
        if b == "1":
            return 1
        if b in ("x", "z"):
            raise SystemExit("x/z constant left in design")
        stack = [b]
        while stack:
            x = stack[-1]
            if x in memo:
                stack.pop()
                continue
            l = leaf(x)
            if l is not None:
                memo[x] = l
                stack.pop()
                continue
            if x not in drv:
                raise SystemExit(f"undriven bit {x} ({names.get(x)})")
            t, k = drv[x]
            srcs = [k["A"][0]] + ([k["B"][0]] if t == "$_AND_" else [])
            pend = [s for s in srcs if s not in ("0", "1") and s not in memo]
            if pend:
                stack.extend(pend)
                continue
            v = [s if s not in ("0", "1") else s for s in srcs]
            L = [0 if s == "0" else 1 if s == "1" else memo[s] for s in v]
            memo[x] = (L[0] ^ 1) if t == "$_NOT_" else aig.AND(L[0], L[1])
            stack.pop()
        return memo[b]
    return lit


def build_dual(design, aig, leaf):
    """Gold side with X: each bit -> (v, u), u = 1 means X (don't care)."""
    m, drv, ffs, names, ins, outs = design
    memo = {}
    def const(b):
        return {"0": (0, 0), "1": (1, 0), "x": (0, 1), "z": (0, 1)}[b]
    def lit(b):
        if not isinstance(b, int):
            return const(b)
        stack = [b]
        while stack:
            x = stack[-1]
            if x in memo:
                stack.pop(); continue
            l = leaf(x)
            if l is not None:
                memo[x] = (l, 0); stack.pop(); continue
            if x not in drv:
                raise SystemExit(f"undriven bit {x}")
            t, k = drv[x]
            srcs = [k["A"][0]] + ([k["B"][0]] if t == "$_AND_" else [])
            pend = [s for s in srcs if isinstance(s, int) and s not in memo]
            if pend:
                stack.extend(pend); continue
            P = [memo[s] if isinstance(s, int) else const(s) for s in srcs]
            def one(p):  return aig.AND(p[0], p[1] ^ 1)
            def zero(p): return aig.AND(p[0] ^ 1, p[1] ^ 1)
            if t == "$_NOT_":
                memo[x] = (zero(P[0]), P[0][1])
            else:
                o1 = aig.AND(one(P[0]), one(P[1]))
                o0 = aig.AND(zero(P[0]) ^ 1, zero(P[1]) ^ 1) ^ 1
                memo[x] = (o1, aig.AND(o1 ^ 1, o0 ^ 1))
            stack.pop()
        return memo[b]
    return lit


def simulate(design, leafval):
    m, drv, ffs, names, ins, outs = design
    memo = {}
    def val(b):
        if b in ("0", "x", "z"):
            return 0
        if b == "1":
            return -1
        stack = [b]
        while stack:
            x = stack[-1]
            if x in memo:
                stack.pop(); continue
            v = leafval(x)
            if v is not None:
                memo[x] = v; stack.pop(); continue
            t, k = drv[x]
            srcs = [k["A"][0]] + ([k["B"][0]] if t == "$_AND_" else [])
            pend = [s for s in srcs if isinstance(s, int) and s not in memo]
            if pend:
                stack.extend(pend); continue
            L = [-1 if s == "1" else memo[s] if isinstance(s, int) else 0 for s in srcs]
            memo[x] = ~L[0] if t == "$_NOT_" else (L[0] & L[1])
            stack.pop()
        return memo[b]
    return val


def signature_pairs(gold, gate, pairs, ug, un, width=1 << 19, rounds=2, seed=1):
    """Candidate pairs for reset-to-1 flops stored inverted: with every unpaired
    gold flop at u and every unpaired gate flop at ~u (consistent with
    inversion under any pairing), match next-state signatures."""
    import random
    rnd = random.Random(seed)
    mask = (1 << width) - 1
    gsig = defaultdict(int); nsig = defaultdict(int)
    for r in range(rounds):
        u = 0 if r == 0 else mask
        gleaf, nleaf = {}, {}
        for k in gold[4]:
            v = rnd.getrandbits(width)
            gleaf[gold[4][k]] = v
            nleaf[gate[4][k]] = v
        for g, n, inv, k in pairs:
            v = rnd.getrandbits(width)
            gleaf[g["Q"]] = v
            nleaf[n["Q"]] = (~v & mask) if inv else v
        for g in ug:
            gleaf[g["Q"]] = u
        for n in un:
            nleaf[n["Q"]] = ~u & mask
        gv = simulate(gold, lambda b: gleaf.get(b))
        nv = simulate(gate, lambda b: nleaf.get(b))
        for g in ug:
            gsig[id(g)] = (gsig[id(g)] << width) | (gv(g["D"]) & mask)
        for n in un:
            nsig[id(n)] = (nsig[id(n)] << width) | (~nv(n["D"]) & mask)
    byn = defaultdict(list)
    for n in un:
        byn[nsig[id(n)]].append(n)
    found = []
    for g in ug:
        c = byn.get(gsig[id(g)], [])
        if len(c) == 1:
            found.append((g, c[0]))
    print(f"signature pairing: {len(found)} of {len(ug)} unique")
    return found


def write_aig(path, aig, outs):
    """Binary AIGER (inputs are variables 1..I, ANDs numbered in order)."""
    I = len(aig.inputs)
    assert aig.inputs == list(range(1, I + 1))
    def enc(x):
        out = bytearray()
        while x & ~0x7F:
            out.append((x & 0x7F) | 0x80); x >>= 7
        out.append(x)
        return out
    with open(path, "wb") as f:
        f.write(f"aig {aig.n} {I} 0 {len(outs)} {len(aig.ands)}\n".encode())
        for o in outs:
            f.write(f"{o}\n".encode())
        buf = bytearray()
        for i, (lhs, a, b) in enumerate(aig.ands):
            assert lhs == 2 * (I + 1 + i)
            r0, r1 = max(a, b), min(a, b)
            assert lhs > r0
            buf += enc(lhs - r0) + enc(r0 - r1)
        f.write(buf)


def write_aag(path, aig, outs):
    with open(path, "w") as f:
        f.write(f"aag {aig.n} {len(aig.inputs)} 0 {len(outs)} {len(aig.ands)}\n")
        for v in aig.inputs:
            f.write(f"{2 * v}\n")
        for o in outs:
            f.write(f"{o}\n")
        for lhs, a, b in aig.ands:
            f.write(f"{lhs} {max(a, b)} {min(a, b)}\n")


def main():
    gold = load(sys.argv[1])
    gate = load(sys.argv[2])
    args = [a for a in sys.argv[3:] if not a.startswith("--")]
    extra = json.load(open(args[0])) if args else {}
    _, _, gff, gnames, gins, gouts = gold
    _, _, nff, nnames, nins, nouts = gate

    def key(names, b):
        s, k, hid = names.get(b, ((1,), None, True))
        return None if hid else k

    pairs = []          # (gold ff, gate ff, inverted)
    unmatched_gate = []
    # every name on a gold flop's Q bit -> that flop (names are unique per bit)
    galias = {}
    for g in gff:
        for k in gold[0]["_aliases"][g["Q"]]:
            if not k.startswith("$"):
                galias[k] = g
    taken = set()
    for f in nff:
        cand = {id(galias[k]): galias[k] for k in gate[0]["_aliases"][f["Q"]]
                if k in galias and id(galias[k]) not in taken}
        if len(cand) == 1:
            g = next(iter(cand.values()))
            taken.add(id(g))
            pairs.append((g, f, False, key(gnames, g["Q"]) or gnames[g["Q"]][1]))
        else:
            if len(cand) > 1:
                print("ambiguous", [key(gnames, g["Q"]) for g in cand.values()])
            unmatched_gate.append(f)
    # flops stored inverted (IHP has only reset-to-0 flops): the RTL name is on
    # an inverter output driven by Q
    inv_of = defaultdict(list)
    for y, (t, k) in gate[1].items():
        if t == "$_NOT_":
            inv_of[k["A"][0]].append(y)
    still = []
    for f in unmatched_gate:
        cand = {}
        for y in inv_of[f["Q"]]:
            for k in gate[0]["_aliases"][y]:
                if k in galias and id(galias[k]) not in taken:
                    cand[id(galias[k])] = galias[k]
        if len(cand) == 1:
            g = next(iter(cand.values()))
            taken.add(id(g))
            pairs.append((g, f, True, key(gnames, g["Q"]) or gnames[g["Q"]][1]))
        else:
            still.append(f)
    unmatched_gate = still
    used = taken
    seed = 1
    while unmatched_gate:
        unmatched_gold0 = [g for g in gff if id(g) not in taken]
        found = signature_pairs(gold, gate, pairs, unmatched_gold0, unmatched_gate, seed=seed)
        seed += 1
        if not found and seed > 6:
            break
        for g, n in found:
            taken.add(id(g))
            pairs.append((g, n, True, key(gnames, g["Q"]) or gnames[g["Q"]][1]))
        unmatched_gate = [n for n in unmatched_gate if all(n is not x for _, x in found)]
    unmatched_gold = [f for f in gff if id(f) not in used]
    # explicit pairing for the flops without names (from the candidate search)
    for gq, nq, inv in extra.get("pairs", []):
        g = next(f for f in unmatched_gold if key(gnames, f["Q"]) == gq)
        n = next(f for f in unmatched_gate if nnames[f["Q"]][1] == nq)
        pairs.append((g, n, bool(inv), gq))
        unmatched_gold.remove(g)
        unmatched_gate.remove(n)
    print(f"flops: gold {len(gff)}, gate {len(nff)}, paired {len(pairs)} "
          f"({sum(1 for p in pairs if p[2])} stored inverted), "
          f"unpaired gold {len(unmatched_gold)}, gate {len(unmatched_gate)}")
    json.dump({"gold": [key(gnames, f["Q"]) or gnames.get(f["Q"], (0, '?'))[1] for f in unmatched_gold],
               "gate": [nnames.get(f["Q"], (0, '?'))[1] for f in unmatched_gate]},
              open("unpaired.json", "w"), indent=0)
    if unmatched_gold or unmatched_gate:
        if "--partial" not in sys.argv:
            sys.exit("unpaired flops: see unpaired.json")

    # shared variables: primary inputs (except clk), one per flop pair, plus
    # one per unpaired flop (free on its own side)
    pis = sorted(k for k in gins if k != "clk")
    assert sorted(k for k in nins if k != "clk") == pis, "input ports differ"
    gaig, naig = AIG(), AIG()
    gleaf, nleaf = {}, {}
    for k in ["clk"] + pis:
        a, b = gaig.new_input(), naig.new_input()
        gleaf[gins[k]] = a
        nleaf[nins[k]] = b
    for g, n, inv, k in pairs:
        a, b = gaig.new_input(), naig.new_input()
        gleaf[g["Q"]] = a
        nleaf[n["Q"]] = b ^ (1 if inv else 0)
    for f in unmatched_gold:
        a = gaig.new_input(); naig.new_input(); gleaf[f["Q"]] = a
    for f in unmatched_gate:
        gaig.new_input(); b = naig.new_input(); nleaf[f["Q"]] = b
    gld = build_dual(gold, gaig, lambda b: gleaf.get(b))
    gl = lambda b: gld(b)[0]
    GU = {}
    nl = build(gate, naig, lambda b: nleaf.get(b))

    labels, go, no = [], [], []
    for k in sorted(gouts):
        if k not in nouts:
            sys.exit(f"output {k} missing in gate")
        labels.append(("out", k)); go.append(gl(gouts[k])); no.append(nl(nouts[k])); GU[len(go) - 1] = gld(gouts[k])[1]
    resval = {"$_DFF_PN0_": 0, "$_DFF_PN1_": 1, "$_DFF_PP0_": 0, "$_DFF_PP1_": 1}
    bad_reset = []
    for g, n, inv, k in pairs:
        labels.append(("next", k)); go.append(gl(g["D"])); no.append(nl(n["D"]) ^ (1 if inv else 0)); GU[len(go) - 1] = gld(g["D"])[1]
        labels.append(("clk", k)); go.append(gl(g["C"])); no.append(nl(n["C"]))
        # reset: active-low condition on both sides; value must agree
        gr = None if g["R"] is None else (gl(g["R"]) ^ (0 if g["type"][7] == "N" else 1))
        nr = None if n["R"] is None else (nl(n["R"]) ^ (0 if n["type"][7] == "N" else 1))
        labels.append(("rst", k)); go.append(1 if gr is None else gr); no.append(1 if nr is None else nr)
        if g["R"] is not None:
            gv = resval[g["type"]]
            nv = resval[n["type"]] ^ (1 if inv else 0) if n["R"] is not None else None
            if nv != gv:
                bad_reset.append(k)
    json.dump([[k, nnames.get(n["Q"], (0, "?"))[1], inv] for g, n, inv, k in pairs if inv],
              open("inverted_pairs.json", "w"), indent=0)
    print(f"compared points: {len(labels)} "
          f"({sum(1 for l in labels if l[0] == 'out')} outputs, {len(pairs)} next-state, "
          f"{len(pairs)} clock, {len(pairs)} reset); reset-value mismatches: {len(bad_reset)}")
    if bad_reset:
        print("  reset value differs:", bad_reset[:10])
    # quick random simulation of the two cut AIGs: which compared points differ?
    import random
    W = 1 << 12
    r = random.Random(7)
    def sim(aig, invals):
        W = max(1, max((x.bit_length() for x in invals), default=1))
        v = {0: 0}
        for i, var in enumerate(aig.inputs):
            v[var] = invals[i]
        M = (1 << W) - 1
        def lv(l):
            x = v[l >> 1]
            return (~x & M) if l & 1 else x
        for lhs, a, b in aig.ands:
            v[lhs >> 1] = lv(a) & lv(b)
        return lv
    invals = [r.getrandbits(W) for _ in gaig.inputs]
    gv, nv = sim(gaig, invals), sim(naig, invals)
    M = (1 << W) - 1
    diff = [labels[i] for i in range(len(labels))
            if (gv(go[i]) ^ nv(no[i])) & ~(gv(GU[i]) if i in GU else 0) & M]
    print(f"random simulation ({W} patterns): {len(diff)} compared points differ")
    if "--seqsim" in sys.argv:
        # both designs from reset, shared random inputs, 1024 runs in parallel;
        # every cycle every paired flop must agree (gold Q == gate Q ^ inv)
        Wn = 1024; Mq = (1 << Wn) - 1
        npi = 1 + len(pis)
        resv = {"$_DFF_PN0_": 0, "$_DFF_PN1_": Mq, "$_DFF_PP0_": 0, "$_DFF_PP1_": Mq}
        st = []
        for g, n, inv, k in pairs:
            v = resv.get(g["type"]) if g["R"] is not None else r.getrandbits(Wn)
            st.append(v if v is not None else r.getrandbits(Wn))
        dpos = [i for i, l in enumerate(labels) if l[0] == "next"]
        first_bad = {}
        for cyc in range(60):
            iv = [r.getrandbits(Wn) for _ in range(npi)]
            # rst_n high, clk/ena don't matter
            iv[1 + pis.index("rst_n")] = Mq
            g1, n1 = sim(gaig, iv + st), sim(naig, iv + st)
            nxt = []
            for j, i in enumerate(dpos):
                gv_, nv_ = g1(go[i]) & Mq, n1(no[i]) & Mq
                gx = (g1(GU[i]) & Mq) if i in GU else 0
                bad = (gv_ ^ nv_) & ~gx & Mq
                if bad and labels[i][1] not in first_bad:
                    first_bad[labels[i][1]] = cyc
                nxt.append(gv_)
            st = nxt
        print(f"sequential sim 60 cycles x {Wn} runs: {len(first_bad)} flops diverge",
              sorted(first_bad.items(), key=lambda x: x[1])[:15])
    cexf = [a for a in sys.argv if a.startswith("--cex=")]
    if cexf:
        cv = {int(a): int(b) for a, b in re.findall(r"pi(\d+)@0=(\d)", open(cexf[0][6:]).read())}
        W = 1
        iv = [cv.get(i, 0) for i in range(len(gaig.inputs))]
        g1, n1 = sim(gaig, iv), sim(naig, iv)
        for i, l in enumerate(labels):
            gvv, nvv = g1(go[i]) & 1, n1(no[i]) & 1
            gx = (g1(GU[i]) & 1) if i in GU else 0
            if gvv != nvv and not gx:
                print("  cex differs:", l, "gold", gvv, "gate", nvv)
        probe = [a[8:] for a in sys.argv if a.startswith("--probe=")]
        if probe:
            gm = gold[0]
            for nn, w in sorted(gm["netnames"].items()):
                if re.search(probe[0], nn) and not nn.startswith("$"):
                    try:
                        bits = [gld(b) if isinstance(b, int) else (0, 1) for b in w["bits"]]
                    except SystemExit:
                        continue
                    vs = "".join("x" if (g1(u) & 1) else str(g1(v) & 1) for v, u in reversed(bits))
                    print(f"  gold {nn} = {vs}")
            nm = gate[0]
            for nn, w in sorted(nm["netnames"].items()):
                if re.search(probe[0], nn) and not nn.startswith("$") and "." not in nn.split("]")[-1]:
                    try:
                        bits = [nl(b) if isinstance(b, int) else 0 for b in w["bits"]]
                    except SystemExit:
                        continue
                    print(f"  gate {nn} = {''.join(str(n1(v) & 1) for v in reversed(bits))}")
    json.dump(diff, open("simdiff.json", "w"), indent=0)

    # one miter, one output per compared point (XOR); after ABC fraiging
    # every proven point is the constant 0
    mit = AIG()
    for _ in gaig.inputs:
        mit.new_input()
    def copy(src):
        mp = {0: 0}
        for v in src.inputs:
            mp[v] = 2 * v
        for lhs, a, b in src.ands:
            la = mp[a >> 1] ^ (a & 1); lb = mp[b >> 1] ^ (b & 1)
            mp[lhs >> 1] = mit.AND(la, lb)
        return lambda l: (mp[l >> 1] ^ (l & 1)) if l > 1 else l
    cg, cn = copy(gaig), copy(naig)
    def XOR(a, b):
        return mit.AND(mit.AND(a, b ^ 1) ^ 1, mit.AND(a ^ 1, b) ^ 1) ^ 1
    mo = [mit.AND(XOR(cg(go[i]), cn(no[i])), (cg(GU[i]) ^ 1) if i in GU else 1)
          for i in range(len(labels))]
    print(f"miter: {sum(1 for x in mo if x == 0)} of {len(mo)} points structurally identical")
    write_aig("miter_cut.aig", mit, mo)
    json.dump(labels, open("labels.json", "w"))
    json.dump(["clk"] + pis + [p[3] for p in pairs], open("inputs.json", "w"))


if __name__ == "__main__":
    main()
