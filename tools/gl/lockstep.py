#!/usr/bin/env python3
"""Random lock-step simulation: RTL (src/) vs a gate-level netlist of tt_um_polyglot.

Both designs run side by side in one Icarus simulation (tools/gl/tb_lockstep.v)
on the same per-cycle pin stimulus.  On every cycle the testbench compares
uo_out / uio_out / uio_oe and, in addition, every RTL register whose name
survives in the netlist (Yosys keeps register names on flop outputs; about
2,450 bits, i.e. nearly all state outside the SRAMs), so a difference is
caught when it happens, not only when it reaches a pin.  X on one side only
also fails.  The stimulus goes through the real host SPI port:

  * the four SRAM banks of both sides start with the same random, correctly
    predecoded instruction words (biased towards meaningful encodings, as in
    test/cosim/run_cosim.py), so all cores run defined programs from anywhere;
  * the host traffic of test/cosim/run_cosim.py (random configuration of all
    four cores, CTRL start/restart/divsync/FIFO clear, TX pushes, RX pops,
    random register reads, EXEC injection, PC writes, single-step, flags,
    loopback, reconfiguration while running, bank writes to running and
    stopped cores) is sent as SPI frames: writes to consecutive addresses as
    bursts, reads of 1-3 words, peeks aborted mid-word, and some frames cut
    short (CS released mid-header or mid-word);
  * SCK half-periods vary between 4 and 6 clocks (the port's limit is clk/8);
  * ui_in[4:0] and uio_in random-walk at a per-seed toggle rate;
  * some seeds assert rst_n again in the middle of the run;
  * about 30 % of the seeds stress the FIFOs: every bank repeats
    {PULL, PUSH, PUSH, random} (non-blocking) and most host frames push TX
    words or pop RX words in bursts of up to 8.

    python3 tools/gl/lockstep.py --netlist gate.v --pdk $PDK_ROOT/ihp-sg13cmos5l \
        --seeds 8 --cycles 200000

The netlist may be the post-PnR netlist of the GDS flow (with or without
VPWR/VGND ports) or a plain Yosys mapping.  The cell models are made
functional (tools/gl/make_functional_models.sh) because Icarus does not drive
the delayed_* nets of the IHP flops.

SPDX-License-Identifier: Apache-2.0
"""
import argparse
import os
import random
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "test", "cosim"))
from run_cosim import gen, rand_instr  # noqa: E402

RTL = ["pg_host_spi.v", "pg_cluster.v", "pg_core.v", "pg_fifo.v", "pg_bank.v"]
BANK = 0x400


def spi_frames(ops, r):
    """Group run_cosim host operations into SPI frames.

    Returns a list of (write, addr, words, cut) where words is the data for a
    write burst or the number of words for a read, and cut is None or the
    number of SCK bits after which CS is released early."""
    frames = []
    i = 0
    while i < len(ops):
        hw, hr, addr, data, pk = ops[i]
        if hw:
            words = [data]
            fifo = addr < 0x100 and (addr & 0xE7) == 0x85
            j = i + 1
            while j < len(ops) and ops[j][0] and len(words) < 64:
                nxt = addr if fifo else addr + len(words)
                if ops[j][2] != nxt:
                    break
                words.append(ops[j][3])
                j += 1
            cut = r.randrange(1, 16 + 24 * len(words)) if r.random() < 0.02 else None
            frames.append((1, addr, words, cut))
            i = j
        elif hr:
            frames.append((0, addr, r.choice([1, 1, 1, 2, 3]), None))
            i += 1
        elif pk:
            frames.append((0, addr, 1, 16 + r.randrange(24)))   # peek, aborted mid-word
            i += 1
        else:
            i += 1
    return frames


def host_traffic(r, mode, wts, fifo=False):
    """Random host frames after the configuration: (write, addr, words|n, cut).
    fifo: FIFO-stress seeds, most frames push TX words or pop RX words."""
    c = r.randrange(4)
    b = 0x80 + 8 * c
    if fifo and r.random() < 0.7:
        if r.random() < 0.4:
            return (1, b + 5, [r.getrandbits(24) for _ in range(r.randrange(1, 9))], None)
        return (0, b + 5, r.randrange(1, 9), None)
    k = r.random()
    if k < 0.28:
        return (1, b + 5, [r.getrandbits(24) for _ in range(r.randrange(1, 5))], None)   # push TX
    if k < 0.46:
        return (0, b + 5, r.randrange(1, 5), None)                                       # pop RX
    if k < 0.53:
        return (1, b + 7, [rand_instr(r, mode, wts)], None)                              # EXEC
    if k < 0.61:
        return (1, b + 6, [r.randrange(256)], None)                                      # PC
    if k < 0.66:
        en = 0xF if r.random() < 0.7 else r.getrandbits(4)
        return (1, 0xA0, [en | (r.getrandbits(12) & r.getrandbits(12) & r.getrandbits(12)) << 4], None)
    if k < 0.68:
        return (1, 0xA1, [r.getrandbits(4)], None)                                       # STEP
    if k < 0.70:
        return (1, 0xA2, [r.getrandbits(8)], None)                                       # FLAGS
    if k < 0.71:
        return (1, 0xA7, [r.getrandbits(8)], None)                                       # loopback
    if k < 0.75:
        n = r.randrange(5)
        w = r.choice([0, 1, 2, 3]) | r.choice([0, 0, 128, r.randrange(256)]) << 16 if n == 0 else r.getrandbits(24)
        return (1, b + n, [w], None)                                                     # reconfigure
    if k < 0.78:
        return (1, BANK + 0x100 * c + r.randrange(264), [rand_instr(r, mode, wts)], None)  # bank write
    if k < 0.80:
        return (0, r.choice([r.randrange(0x80, 0xB8), r.getrandbits(15)]), 1, None)      # any read
    if k < 0.97:
        return r.choice([(0, b + 6, 2, None),                       # PC, status
                         (0, 0xA2, 5, None),                        # FLAGS FIFOSTAT PINS ID TIME
                         (0, 0xAC + 4 * r.randrange(3), 4, None)])  # X, Y or CRC of every core
    fr = host_traffic(r, mode, wts)
    n = 16 + (24 * len(fr[2]) if fr[0] else 24 * fr[2])
    return fr[:3] + (r.randrange(1, n),)                                                 # cut short


def make_stim(seed, cycles):
    """Per-cycle (rst_n, ui_in, uio_in) and the SRAM image."""
    r = random.Random(seed * 7919 + 1)
    mode = random.Random(seed).choice(["fast", "normal", "normal", "side"])
    # configuration from run_cosim (all four cores, POLY, loopback, CTRL),
    # without its initial bank load (the banks are preloaded) except a sample
    ops = [o[:5] for o in gen(seed, 3000)]
    ctrl = next(k for k, o in enumerate(ops) if o[0] and o[2] == 0xA0)
    ops = [o for o in ops[:ctrl + 1] if not (o[0] and o[2] >= BANK and r.random() > 0.01)]
    frames = spi_frames(ops, r)
    # fewer blocking instructions (WAIT, PUSH/PULL) than run_cosim: SPI host
    # traffic is ~100x sparser than the cluster-level bus, so stalls resolve
    # less often; a per-seed mix keeps some seeds wait-heavy
    wts = r.choice([[14, 0, 12, 5, 0, 12, 5, 12, 8, 1], [14, 0, 12, 8, 1, 12, 5, 12, 8, 1],
                    [14, 1, 12, 8, 1, 12, 5, 12, 8, 1],
                    [14, 6, 12, 12, 8, 12, 5, 12, 8, 2]])
    fifo = r.random() < 0.3
    if fifo:   # FIFO stress: no WAIT in the random words
        wts = [8, 0, 10, 10, 10, 6, 2, 6, 4, 0]
    sram = [rand_instr(r, mode, wts) & 0xFFFFFF for _ in range(1024)]
    if fifo:
        # every bank repeats {PULL noblock, PUSH noblock, PUSH noblock, random}:
        # wherever a core runs, its TX FIFO drains and its RX FIFO fills, so
        # the host's pushes and pops race the cores' pulls and pushes
        pull, push = (4 << 20) | (1 << 10), 4 << 20
        sram = [[pull, push, push, sram[k]][k % 4] for k in range(1024)]

    tog = r.choice([0.01, 0.05, 0.2])
    pins = r.getrandbits(13)
    reset_at = r.randrange(cycles // 4, cycles) if r.random() < 0.3 else None
    out = []

    def tick(rst, cs, sck, mosi):
        nonlocal pins
        if r.random() < tog:
            pins ^= 1 << r.randrange(13)
        ui = (cs << 7) | (sck << 6) | (mosi << 5) | (pins & 0x1F)
        out.append((rst << 16) | (ui << 8) | (pins >> 5))

    for _ in range(12):
        tick(0, 1, 0, 0)
    fi = 0
    while len(out) < cycles:
        if reset_at is not None and len(out) >= reset_at:
            for _ in range(r.randrange(1, 6)):
                tick(0, r.getrandbits(1), r.getrandbits(1), r.getrandbits(1))
            reset_at = None
            continue
        if fi < len(frames):
            wr, addr, words, cut = frames[fi]
            fi += 1
        else:
            wr, addr, words, cut = host_traffic(r, mode, wts, fifo)
        bits = [(wr << 15 | addr) >> (15 - k) & 1 for k in range(16)]
        if wr:
            for w in words:
                bits += [w >> (23 - k) & 1 for k in range(24)]
        else:
            bits += [r.getrandbits(1) for _ in range(24 * words)]
        if cut is not None:
            bits = bits[:cut]
        # CS low with MOSI set up, then mode-0 bits: MOSI changes while SCK is low
        for _ in range(r.randrange(1, 4)):
            tick(1, 0, 0, bits[0])
        for b in bits:
            for _ in range(r.randrange(4, 7)):
                tick(1, 0, 0, b)
            for _ in range(r.randrange(4, 7)):
                tick(1, 0, 1, b)
        for _ in range(r.randrange(1, 4)):
            tick(1, 0, 0, 0)
        for _ in range(r.randrange(2, 12) if fifo or r.random() < 0.9 else r.randrange(50, 2000)):
            tick(1, 1, 0, 0)
    return out[:cycles], sram, fifo


def sram_paths(netlist):
    """Hierarchical paths of the four SRAM macros in the netlist, by core."""
    names = {}
    with open(netlist) as f:
        for line in f:
            m = re.match(r"\s*RM_IHPSG13_1P_256x32_c2_bm_bist\s+(\\\S+\s|\S+)", line)
            if m:
                name = m.group(1).strip()
                c = re.search(r"g_core\[(\d)\]", name)
                if c:
                    names[int(c.group(1))] = name
    if sorted(names) != [0, 1, 2, 3]:
        sys.exit(f"lockstep: could not find the 4 SRAM macros in {netlist}: {names}")
    return [f"gl.{names[c]} .i_SRAM_1P_behavioral_bm_bist.memory" if names[c].startswith("\\")
            else f"gl.{names[c]}.i_SRAM_1P_behavioral_bm_bist.memory" for c in range(4)]


def rtl_registers(work):
    """Every named RTL register (flattened name, width), one name per flop bit."""
    sram = "RM_IHPSG13_1P_256x32_c2_bm_bist"
    stub = os.path.join(work, "sram_stub.v")
    with open(stub, "w") as f:
        f.write(f"(* blackbox *) module {sram}(input A_CLK, A_MEN, A_WEN, A_REN, input [7:0] A_ADDR,"
                " input [31:0] A_DIN, input A_DLY, output [31:0] A_DOUT, input [31:0] A_BM,"
                " input A_BIST_CLK, A_BIST_EN, A_BIST_MEN, A_BIST_WEN, A_BIST_REN,"
                " input [7:0] A_BIST_ADDR, input [31:0] A_BIST_DIN, input [31:0] A_BIST_BM);\nendmodule\n")
    js = os.path.join(work, "rtl_flat.json")
    src = " ".join(os.path.join(ROOT, "src", s) for s in ["project.v"] + RTL)
    subprocess.run(["yosys", "-q", "-p", f"read_verilog {stub}; read_verilog -DPG_SRAM_MACRO "
                    f"-I {os.path.join(ROOT, 'src')} {src}; hierarchy -top tt_um_polyglot; proc; "
                    f"flatten; opt_clean; write_json {js}"], check=True)
    import json
    m = json.load(open(js))["modules"]["tt_um_polyglot"]
    q = set()
    for c in m["cells"].values():
        if c["type"].startswith("$") and "dff" in c["type"]:
            q.update(b for b in c["connections"]["Q"] if isinstance(b, int))
    seen, regs = set(), []
    # deepest names first: the register itself rather than a port alias
    for n, v in sorted(m["netnames"].items(), key=lambda kv: (-kv[0].count("."), kv[0])):
        bits = v["bits"]
        if v.get("hide_name") or not all(isinstance(b, int) and b in q for b in bits):
            continue
        if set(bits) - seen:
            regs.append((n, len(bits), v.get("offset", 0)))
            seen.update(bits)
    return regs, len(q)


def gl_wires(netlist):
    wires = {}
    with open(netlist) as f:
        for line in f:
            m = re.match(r"\s*wire\s+(?:\[(\d+):(\d+)\]\s+)?(\\\S+|\w+)\s*;", line)
            if m:
                raw = m.group(3)
                n = raw[1:].replace("\\[", "[").replace("\\]", "]") if raw.startswith("\\") else raw
                wires[n] = (abs(int(m.group(1)) - int(m.group(2))) + 1 if m.group(1) else 1, raw)
    return wires


def match_state(regs, wires):
    """Pair RTL registers with netlist nets by name.

    A Yosys netlist keeps each register as a vector; the post-PnR netlist
    (OpenROAD) writes every bit as its own escaped net, \\name[k], and
    renames some (buffered) nets.  Returns (rtl_expr, gl_expr, labels) per
    compared slice, labels LSB first."""
    def gref(n):
        raw = wires[n][1]
        return f"gl.{raw} " if raw.startswith("\\") else f"gl.{raw}"
    out, kinds = [], {"vector": 0, "bits": 0, "partial": 0, "missing": 0}
    for n, w, off in regs:
        if n in wires and wires[n][0] == w and (w > 1 or f"{n}[{off}]" not in wires):
            out.append((f"rtl.{n}", gref(n), [f"{n}[{off + k}]" for k in range(w)]))
            kinds["vector"] += 1
            continue
        have = [k for k in range(w) if f"{n}[{off + k}]" in wires]
        if w == 1 and not have:
            kinds["missing"] += 1
            continue
        if not have:
            kinds["missing"] += 1
            continue
        kinds["bits" if len(have) == w else "partial"] += 1
        for k in reversed(have):   # MSB first within the concatenation
            b = f"{n}[{off + k}]"
            out.append((f"rtl.{n}" if w == 1 else f"rtl.{n}[{off + k}]", gref(b), [b]))
    return out, kinds


def write_state(work, pairs):
    """state_cmp.vh: every paired register bit of both sides as one vector each."""
    if not pairs:   # nothing paired: compare a constant so the testbench still builds
        pairs = [("1'b0", "1'b0", ["none"])]
    with open(os.path.join(work, "state_cmp.vh"), "w") as f:
        nb = sum(len(lb) for _, _, lb in pairs)
        f.write(f"  localparam NST = {nb};\n")
        f.write("  wire [NST-1:0] st_r = {\n" + ",\n".join(f"    {r}" for r, _, _ in pairs) + "};\n")
        f.write("  wire [NST-1:0] st_g = {\n" + ",\n".join(f"    {g}" for _, g, _ in pairs) + "};\n")
    with open(os.path.join(work, "state_names.txt"), "w") as f:
        # bit index (LSB = 0) -> name[bit]
        idx = []
        for _, _, lb in reversed(pairs):
            idx += lb
        f.write("\n".join(idx) + "\n")


def write_init(work, gl_paths):
    lines = ["  reg [23:0] tb_pdw;", "  wire [7:0] tb_pdo;", "  reg [23:0] sram_words [0:1023];",
             "  reg init_done = 1'b0;", "  integer k;",
             "  pg_predecode u_tb_pd (.w(tb_pdw), .pd(tb_pdo));", "  initial begin",
             "    $readmemh(\"sram.hex\", sram_words);"]
    for c in range(4):
        lines += ["    for (k = 0; k < 256; k = k + 1) begin",
                  f"      tb_pdw = sram_words[{c * 256} + k]; #0.001;",
                  f"      rtl.u_cluster.g_core[{c}].u_bank.sram.i_SRAM_1P_behavioral_bm_bist.memory[k] = {{tb_pdo, tb_pdw}};",
                  f"      {gl_paths[c]}[k] = {{tb_pdo, tb_pdw}};",
                  "    end"]
    lines += ["    init_done = 1'b1;", "  end"]
    with open(os.path.join(work, "sram_init.vh"), "w") as f:
        f.write("\n".join(lines) + "\n")


def build(ns, work):
    os.makedirs(work, exist_ok=True)
    models = os.path.join(work, "models")
    subprocess.run(["sh", os.path.join(HERE, "make_functional_models.sh"), ns.pdk, models], check=True)
    sram = os.path.join(ns.pdk, "libs.ref", "sg13cmos5l_sram", "verilog")
    # RTL top renamed so both tops coexist
    with open(os.path.join(ROOT, "src", "project.v")) as f:
        top = f.read().replace("module tt_um_polyglot (", "module tt_um_polyglot_rtl (")
    with open(os.path.join(work, "project_rtl.v"), "w") as f:
        f.write(top)
    with open(ns.netlist) as f:
        power = re.search(r"module\s+tt_um_polyglot\s*\([^;]*\bVPWR\b", f.read()) is not None
    write_init(work, sram_paths(ns.netlist))
    regs, nff = rtl_registers(work)
    wires = gl_wires(ns.netlist)
    pairs, kinds = match_state(regs, wires)
    nb = sum(len(lb) for _, _, lb in pairs)
    print(f"lockstep: {nb} register bits compared by name, of {sum(w for _, w, _ in regs)} in "
          f"{len(regs)} RTL registers ({nff} RTL flop bits); registers found as vectors "
          f"{kinds['vector']}, bit by bit {kinds['bits']}, partly {kinds['partial']}, "
          f"not found {kinds['missing']}")
    if nb < ns.min_state_bits:
        sample = sorted(k for k in wires if "u_core.crc" in k)[:12]
        sys.exit(f"lockstep: only {nb} register bits paired (--min-state-bits {ns.min_state_bits}); "
                 f"{len(wires)} netlist nets, e.g. {sample}")
    write_state(work, pairs)
    srcs = [os.path.join(work, "project_rtl.v")] + [os.path.join(ROOT, "src", s) for s in RTL]
    srcs += [os.path.join(models, "sg13cmos5l_udp.v"), os.path.join(models, "sg13cmos5l_stdcell.v"),
             os.path.join(sram, "RM_IHPSG13_1P_256x32_c2_bm_bist.v"),
             os.path.join(sram, "RM_IHPSG13_1P_core_behavioral_bm_bist.v"),
             ns.netlist, os.path.join(HERE, "tb_lockstep.v")]
    args = ["iverilog", "-g2012", "-o", os.path.join(work, "ls.vvp"), "-s", "tb_lockstep",
            "-DFUNCTIONAL", "-DSIM", "-DPG_SRAM_MACRO", f"-DNCYC={ns.cycles}", "-I", work,
            "-I", os.path.join(ROOT, "src")]
    if power:
        args.append("-DGL_POWER_PINS")
    subprocess.run(args + srcs, check=True)


def run(seed, ns, top):
    work = os.path.join(top, f"seed{seed}")
    os.makedirs(work, exist_ok=True)
    stim, sram, fifo = make_stim(seed, ns.cycles)
    with open(os.path.join(work, "stim.hex"), "w") as f:
        f.write("\n".join(f"{v:05x}" for v in stim) + "\n")
    with open(os.path.join(work, "sram.hex"), "w") as f:
        f.write("\n".join(f"{w:06x}" for w in sram) + "\n")
    p = subprocess.run(["vvp", "-n", os.path.join(top, "ls.vvp")], cwd=work, capture_output=True, text=True)
    out = p.stdout
    m = re.search(r"LOCKSTEP cycles=(\d+) mismatch_bits=(\d+) gl_only_x=(\d+) rtl_only_x=(\d+) "
                  r"output_changes=(\d+) first_mismatch=(-?\d+) host_writes=(\d+) fifo_pops=(\d+) "
                  r"running_cycles=(\d+) instructions=(\d+)", out)
    sm = re.search(r"STATE bits=(\d+) excluded=(\d+) mismatch_cycles=(\d+) gl_only_x_cycles=(\d+) "
                   r"first_mismatch=(-?\d+) first_bit=(-?\d+) first_x=(-?\d+) first_x_bit=(-?\d+)", out)
    if not m or not sm:
        print(out[-3000:], p.stderr[-3000:])
        return False, None
    v = dict(zip(["cycles", "mism", "xg", "xr", "changes", "first", "hw", "hr", "run", "pc"],
                 map(int, m.groups())))
    st = dict(zip(["bits", "excl", "mism", "xg", "first", "bit", "xfirst", "xbit"], map(int, sm.groups())))
    pm = re.search(r"PUSHES (\d+) (\d+) (\d+) (\d+)", out)
    v["push"] = list(map(int, pm.groups()))
    ok = v["mism"] == 0 and v["xg"] == 0 and v["xr"] == 0 and st["mism"] == 0 and st["xg"] == 0
    # a seed that compared nothing is not a pass: require activity, and the state floor after exclusions
    vacuous = [k for k in ("pc", "changes", "hw") if v[k] == 0]
    if vacuous:
        print(f"seed {seed}: no activity ({', '.join(vacuous)} = 0): counted as a failure")
        ok = False
    if st["bits"] - st["excl"] < ns.min_state_bits:
        print(f"seed {seed}: only {st['bits'] - st['excl']} state bits compared after exclusions "
              f"(--min-state-bits {ns.min_state_bits}): counted as a failure")
        ok = False
    print(f"seed {seed}{' (FIFO stress)' if fifo else ''}: {'ok' if ok else 'FAIL'}  {v['cycles']} cycles, mismatching bits {v['mism']}, "
          f"X only on gate side {v['xg']}, X only on RTL side {v['xr']}, output changes {v['changes']}, "
          f"host writes {v['hw']}, FIFO pops {v['hr']}, cycles with a core running {v['run']}, "
          f"instructions completed {v['pc']}; internal state: {st['bits'] - st['excl']} bits "
          f"({st['excl']} names undriven in the netlist, excluded), mismatching cycles "
          f"{st['mism']}, sampled cycles with X only on the gate side {st['xg']}; RX FIFO pushes by core {v['push']}")
    names = open(os.path.join(top, "state_names.txt")).read().split()
    und = [names[int(x)] for x in re.findall(r"UNDRIVEN (\d+)", out)]
    if und:
        print(f"  undriven netlist names (excluded): {', '.join(und[:12])}{' ...' if len(und) > 12 else ''}")
    if st["mism"]:
        print(f"  first internal mismatch at cycle {st['first']}: {names[st['bit']]}")
    if st["xg"]:
        print(f"  first register X on the gate side only at cycle {st['xfirst']}: {names[st['xbit']]}")
    if not ok:
        for line in out.splitlines():
            if line.startswith("MISMATCH"):
                print("  " + line)
    return ok, v


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--netlist", required=True)
    ap.add_argument("--pdk", required=True, help="path to ihp-sg13cmos5l (contains libs.ref)")
    ap.add_argument("--seeds", type=int, default=4)
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--cycles", type=int, default=100000)
    ap.add_argument("--min-state-bits", type=int, default=0,
                    help="fail if fewer register bits can be paired by name")
    ap.add_argument("--jobs", type=int, default=os.cpu_count() or 1)
    ap.add_argument("--work", default=os.path.join(ROOT, "tools", "gl", "work"))
    ns = ap.parse_args()
    build(ns, ns.work)
    fails, tot = 0, {"cycles": 0, "changes": 0, "hw": 0, "hr": 0, "run": 0, "pc": 0}
    push = [0] * 4
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=ns.jobs) as ex:
        for ok, v in ex.map(lambda s: run(s, ns, ns.work), range(ns.start, ns.start + ns.seeds)):
            fails += not ok
            if v:
                for k in tot:
                    tot[k] += v[k]
                push = [a + b for a, b in zip(push, v["push"])]
    print(f"lockstep: {ns.seeds - fails}/{ns.seeds} seeds passed, {tot['cycles']} cycles compared "
          f"(outputs changed on {tot['changes']}, {tot['hw']} host writes, {tot['hr']} FIFO pops, "
          f"{tot['run']} cycles with a core running, {tot['pc']} instructions completed, "
          f"RX FIFO pushes by core {push})")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
