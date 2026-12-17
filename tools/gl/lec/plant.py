#!/usr/bin/env python3
"""Plant one bug in the tapeout netlist; print a description."""
import re, sys, random
src, dst, kind, seed = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
t = open(src).read()
r = random.Random(seed)
def pick(pat):
    ms = list(re.finditer(pat, t))
    return ms[r.randrange(len(ms))]
if kind == "nand_to_nor":
    m = pick(r"sg13cmos5l_nand2_1 (\S+) ")
    t = t[:m.start()] + "sg13cmos5l_nor2_1 " + m.group(1) + " " + t[m.end():]
    desc = f"{m.group(1)}: nand2 -> nor2"
elif kind == "a21oi_to_o21ai":
    m = pick(r"sg13cmos5l_a21oi_1 (\S+) ")
    t = t[:m.start()] + "sg13cmos5l_o21ai_1 " + m.group(1) + " " + t[m.end():]
    desc = f"{m.group(1)}: a21oi -> o21ai"
elif kind == "buf_to_inv":
    m = pick(r"sg13cmos5l_buf_1 (\S+) \(\.A\(([^)]*)\),\s*\.X\(")
    t = t[:m.start()] + f"sg13cmos5l_inv_1 {m.group(1)} (.A({m.group(2)}),\n    .Y(" + t[m.end():]
    desc = f"{m.group(1)}: buffer -> inverter"
elif kind == "mux_swap":
    m = pick(r"sg13cmos5l_mux2_1 (\S+) \(\.A0\(([^)]*)\),\s*\.A1\(([^)]*)\)")
    t = t[:m.start()] + f"sg13cmos5l_mux2_1 {m.group(1)} (.A0({m.group(3)}),\n    .A1({m.group(2)})" + t[m.end():]
    desc = f"{m.group(1)}: mux inputs swapped"
elif kind == "tie_flip":
    m = pick(r"sg13cmos5l_tiehi (\S+) ")
    t = t[:m.start()] + "sg13cmos5l_tielo " + m.group(1) + " " + t[m.end():]
    desc = f"{m.group(1)}: tie-high -> tie-low"
elif kind == "xor_to_xnor":
    m = pick(r"sg13cmos5l_xor2_1 (\S+) ")
    t = t[:m.start()] + "sg13cmos5l_xnor2_1 " + m.group(1) + " " + t[m.end():]
    desc = f"{m.group(1)}: xor2 -> xnor2"
elif kind == "ff_d_swap":
    ms = list(re.finditer(r"sg13cmos5l_dfrbpq_1 (\S+) \(\.RESET_B\(([^)]*)\),\s*\.D\(([^)]*)\)", t))
    a, b = r.sample(range(len(ms)), 2); a, b = sorted((a, b))
    ma, mb = ms[a], ms[b]
    def rep(m, d):
        return f"sg13cmos5l_dfrbpq_1 {m.group(1)} (.RESET_B({m.group(2)}),\n    .D({d})"
    t = t[:ma.start()] + rep(ma, mb.group(3)) + t[ma.end():mb.start()] + rep(mb, ma.group(3)) + t[mb.end():]
    desc = f"{ma.group(1)} / {mb.group(1)}: D inputs swapped"
elif kind == "ff_reset_open":
    m = pick(r"sg13cmos5l_dfrbpq_1 (\S+) \(\.RESET_B\(([^)]*)\)")
    t = t[:m.start()] + f"sg13cmos5l_dfrbpq_1 {m.group(1)} (.RESET_B(1'b1)" + t[m.end():]
    desc = f"{m.group(1)}: reset disconnected"
elif kind == "ff_reset_open_real":
    ties = set(re.findall(r"sg13cmos5l_tiehi \S+ \(\.L_HI\(([^)]*)\)", t))
    ms = [m for m in re.finditer(r"sg13cmos5l_dfrbpq_1 (\S+) \(\.RESET_B\(([^)]*)\)", t) if m.group(2) not in ties]
    m = ms[r.randrange(len(ms))]
    t = t[:m.start()] + f"sg13cmos5l_dfrbpq_1 {m.group(1)} (.RESET_B(1'b1)" + t[m.end():]
    desc = f"{m.group(1)}: reset disconnected (a flop with a real reset)"
elif kind == "sram_din_swap":
    m = pick(r"\.A_DIN\[(\d+)\]|A_DIN\(\{")
    # swap two DIN bit nets on one macro instance
    i = t.index(".A_DIN(", r.choice([x.start() for x in re.finditer(r"RM_IHPSG13_1P_256x32_c2_bm_bist ", t)]))
    j = t.index("})", i)
    nets = t[i + 8:j].split(",")
    p, q = r.sample(range(len(nets)), 2)
    nets[p], nets[q] = nets[q], nets[p]
    t = t[:i + 8] + ",".join(nets) + t[j:]
    desc = f"SRAM A_DIN bits {31 - p} / {31 - q} swapped"
else:
    sys.exit("unknown kind")
open(dst, "w").write(t)
print(desc)
