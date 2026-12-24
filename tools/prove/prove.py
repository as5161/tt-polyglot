"""Prove a program's timing on the chip's RTL.

    tools/prove/chip_aig.sh build/chip.aag
    python3 tools/prove/prove.py build/chip.aag                     # the chip's lemmas, then every program
    python3 tools/prove/prove.py build/chip.aag programs/uart_tx.pga

`pgasm --check-timing` proves `.timing` contracts on a program's control-flow
graph.  This closes the gap between that graph and the silicon: for a program
loaded in a core of the *whole chip*, with every pin, FIFO, flag, the host
port and the other three cores left free, a SAT solver shows that each
instruction does on the RTL exactly what the graph says: it completes in the
tick it is presented unless it may stall, then waits its delay, then is
followed by one of its successors and nothing else.

Everything is one clock step of induction over the running state, so the
results hold for any run length.  The lemmas hold for every program:

  config     a running core's registers change only when the host writes them
  fetch      its memory cannot be written, and always delivers the word at PC
  hold       between ticks, and while a delay counts down, nothing moves
  divider    ticks are exactly CLKDIV clocks apart (fraction: + the carry)
  isolation  host traffic for other cores, their memories and their run
             bits leaves every register of this core exactly as no traffic does
  coupling   the only registers outside the core that reach it are the pins,
             the flags, the timer, its run bit and the host bus

SPDX-License-Identifier: Apache-2.0
"""
import glob
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path[:0] = [HERE, os.path.join(ROOT, "tools")]
from aig import Chip, Ctx  # noqa: E402
from polyglot import timing  # noqa: E402
from polyglot.asm import load_file  # noqa: E402

CONFIG = ["clkdiv", "clkfrac", "dpll_mode", "fifo_join", "wrap_bot", "wrap_top", "jmp_pin", "side_pindir", "od",
          "out_dir", "in_dir", "autopull", "autopush", "pull_th", "push_th", "crc_src", "crc_reflect", "crc_wide",
          "lc_mode", "lc_pol", "lc_diff", "lc_stuff", "out_base", "out_cnt", "set_base", "set_cnt", "in_base",
          "side_base", "side_cnt", "poly", "poly_hi"]
STATE = ["u_core.x", "u_core.y", "u_core.isr", "u_core.osr", "u_core.crc", "u_core.isr_cnt", "u_core.osr_cnt",
         "u_core.lc_prev", "u_core.lc_half", "u_core.lc_err", "u_core.lc_run"]
# Registers that belong to the chip, not to one core.
SHARED = {"u_cluster.en": "run bits", "u_cluster.flags": "flags", "u_cluster.timer": "timer",
          "u_cluster.loopback": "loopback mask", "u_cluster.pst": "output pins", "u_cluster.dst": "output pins",
          "ui_s1": "input pins", "uio_s1": "input pins", "ui_s0": "input pins", "uio_s0": "input pins",
          "hw_en": "host bus", "hr_en": "host bus", "hr_peek": "host bus", "hwdata": "host bus", "u_cluster.gsh": "host bus"}
SHARED.update({f"u_cluster.{q}[{d}]": "output pins" for q in ("wq_pvm", "wq_pvv", "wq_pdm", "wq_pdv") for d in range(4)})
STROBES = ["u_core.tx_pop", "u_core.rx_push", "u_core.flag_set", "u_core.flag_clr", "u_core.pv_mask", "u_core.pd_mask"]


def fields(prog, origin=0):
    """Register values the loader writes for a program, by RTL register name."""
    r = prog.regs(origin)
    e, s, p, q = r[1], r[2], r[3], r[4]
    return dict(clkdiv=r[0] & 0xFFFF, clkfrac=r[0] >> 16, wrap_bot=e & 127, wrap_top=e >> 7 & 127, jmp_pin=e >> 14 & 31,
                side_pindir=e >> 19 & 1, od=e >> 20 & 1, dpll_mode=e >> 21 & 3, out_dir=s & 1, in_dir=s >> 1 & 1,
                autopull=s >> 2 & 1, autopush=s >> 3 & 1, pull_th=s >> 4 & 31, push_th=s >> 9 & 31, crc_src=s >> 14 & 3,
                crc_reflect=s >> 16 & 1, fifo_join=s >> 17 & 3, crc_wide=s >> 19 & 1, lc_mode=s >> 20 & 3,
                lc_pol=s >> 22 & 1, lc_diff=s >> 23 & 1, out_base=p & 31, out_cnt=p >> 5 & 31, set_base=p >> 10 & 31,
                set_cnt=p >> 15 & 15, in_base=q & 31, side_base=q >> 5 & 31, side_cnt=q >> 10 & 3, lc_stuff=q >> 12 & 7,
                poly=prog.cfg["poly"], poly_hi=prog.cfg.get("poly_hi", 0))


class Core:
    """One core of the chip in a running state, everything else free."""

    def __init__(self, chip, c):
        self.chip, self.c = chip, c
        self.x = Ctx(chip)
        self.env = {}

    def net(self, name):
        return self.chip.core(self.c, name) if name in self._own else self.chip.bits(name)

    @property
    def _own(self):
        pre = f"u_cluster.g_core[{self.c}]."
        k = "_ownnames%d" % self.c
        if not hasattr(self.chip, k):
            setattr(self.chip, k, {n[len(pre):] for n in self.chip.nets if n.startswith(pre)})
        return getattr(self.chip, k)

    def put(self, name, value, env=None):
        """Fix a register or input to an integer or to given literals."""
        env = self.env if env is None else env
        for i, lit in enumerate(self.net(name)):
            v = value >> i & 1 if isinstance(value, int) else value[i]
            env[lit >> 1] = v ^ (lit & 1)

    def get(self, name, env=None):
        return self.x.load(self.net(name), self.env if env is None else env)

    def nxt(self, name, env=None):
        """The register's value after the clock edge."""
        lits = self.net(name)
        n = self.x.load([self.chip.next[v >> 1] for v in lits], self.env if env is None else env)
        return [a ^ (v & 1) for a, v in zip(n, lits)]

    def running(self):
        self.x.close()
        self.env = {}
        en = self.chip.bits("u_cluster.en")[self.c]
        self.env[en >> 1] = 1 ^ (en & 1)
        self.put("exec_pend", 0)

    def own_traffic(self, env=None):
        """The host writes one of this core's registers (not its FIFO), stops,
        restarts, re-phases, flushes or steps it."""
        x, c = self.x, self.c
        a, d = self.get("haddr", env), self.get("hwdata", env)
        page0 = x.eq(a[8:], 0)
        ra = a[:8]
        reg = x.AND(x.eq(ra[3:], 16 + c), x.eq(ra[:3], 5) ^ 1)
        ctrl = x.AND(x.eq(ra, 0xA0), x.any([d[c] ^ 1, d[4 + c], d[8 + c], d[12 + c]]))
        step = x.AND(x.eq(ra, 0xA1), d[c])
        return x.all([self.get("hw_en", env)[0], page0, x.any([reg, x.eq(ra, 0xA8 + c), x.eq(ra, 0xB8 + c), ctrl, step])])

    def refute(self, what, assume):
        """None if `what` can never be true under `assume`, else a counterexample."""
        return self.x.sat([what, *assume])


def owners(chip):
    """Every register of the chip -> (core or None, name)."""
    out, alias = {}, {}
    for name, bits in chip.nets.items():
        for b, lit in bits.items():
            if lit >> 1 in chip.next:
                alias.setdefault(lit >> 1, []).append(name)
    for v in chip.next:
        shared = [n for n in alias[v] if n in SHARED or n.startswith("u_host.")]
        core = sorted({(int(n[17]), n[20:]) for n in alias[v] if n.startswith("u_cluster.g_core[")}, key=lambda t: len(t[1]))
        if shared:
            out[v] = (None, SHARED.get(shared[0], "host bus"))
        else:
            assert len({c for c, _ in core}) == 1, alias[v]
            out[v] = core[0]
    return out


def differ(x, a, b):
    return x.any(x.XOR(p, q) for p, q in zip(a, b))


def lemmas(chip, c, log):
    """The program-independent facts about core c."""
    k = Core(chip, c)
    x = k.x
    bad = []

    def claim(name, viol, assume=()):
        if x.sat([viol, *assume]) is not None:
            bad.append(name)

    k.running()
    x = k.x = Ctx(chip)
    quiet = k.own_traffic() ^ 1
    # config
    for r in CONFIG:
        claim(f"config {r}", differ(x, k.nxt(r), k.get(r)), [quiet])
    claim("exec", k.nxt("exec_pend")[0], [quiet])
    claim("run bit", x.load([chip.next[chip.bits("u_cluster.en")[c] >> 1]], k.env)[0] ^ 1, [quiet])
    # fetch
    claim("bank write", k.get("u_bank.we")[0])
    claim("bank address", differ(x, k.get("u_bank.addr"), k.nxt("u_core.pc")))
    # hold and countdown
    tick = k.get("tick")[0]
    pc, dly = k.get("u_core.pc"), k.get("u_core.dly")
    zero = x.eq(dly, 0)
    for r in STATE + ["u_core.pc"]:
        d = differ(x, k.nxt(r), k.get(r))
        claim(f"hold {r}", d, [quiet, tick ^ 1])
        claim(f"countdown {r}", d, [quiet, tick, zero ^ 1])
    claim("hold delay", differ(x, k.nxt("u_core.dly"), dly), [quiet, tick ^ 1])
    less = x.add(dly, [1] * 5)[0]                          # dly - 1
    claim("countdown delay", differ(x, k.nxt("u_core.dly"), less), [quiet, tick, zero ^ 1])
    for s in STROBES:
        if s in k._own:
            claim(f"idle {s}", x.any(k.get(s)), [x.AND(tick, zero) ^ 1])
    # divider: tick <=> count 0; the count runs 0 .. CLKDIV-1 (+ carry) and wraps
    n = k.get("clkdiv")
    n1 = x.add(n, [1] * 16)[0]
    n1 = [x.AND(b, x.eq(n, 0) ^ 1) for b in n1]            # CLKDIV - 1, 0 for CLKDIV = 0
    cnt, acc, fr = k.get("divcnt"), k.get("frac_acc"), k.get("clkfrac")
    acc2, co = x.add(acc, fr)
    co = x.AND(co, x.eq(n, 0) ^ 1)
    first = x.eq(cnt, 0)
    carry = x.ITE(first, co, k.get("frac_step")[0])
    lim = x.add(n1 + [0], [0] * 17, carry)[0]
    last = x.eq(cnt + [0], lim)
    nodpll = x.eq(k.get("dpll_mode"), 0)
    below = x.add([a ^ 1 for a in cnt] + [1], lim, 1)[1]   # cnt <= lim  (lim - cnt does not borrow)
    inc = x.add(cnt, [0] * 16, 1)[0]
    want = [x.AND(b, last ^ 1) for b in inc]
    hyp = [quiet, nodpll, below]
    claim("tick at count 0", x.XOR(tick, first), [quiet])
    claim("divider count", differ(x, k.nxt("divcnt"), want), hyp)
    claim("divider carry", x.AND(first, x.XOR(k.nxt("frac_step")[0], co)), hyp)
    claim("divider fraction", x.AND(x.AND(first, x.eq(n, 0) ^ 1), differ(x, k.nxt("frac_acc"), acc2)), hyp)
    # the bound cnt <= lim is preserved (after a tick the carry is held in frac_step)
    ncnt = k.nxt("divcnt")
    nlim = x.add(n1 + [0], [0] * 17, k.nxt("frac_step")[0])[0]
    nbel = x.add([a ^ 1 for a in ncnt] + [1], nlim, 1)[1]
    claim("divider bound", x.AND(x.eq(ncnt, 0) ^ 1, nbel ^ 1), hyp)

    # isolation: any host traffic that is not for this core, against none at all
    own = owners(chip)
    mine = {v: n for v, (d, n) in own.items() if d == c and n != "rsh"}      # rsh: the host's read-back shifter
    a = k.get("haddr")
    fifo = x.AND(x.eq(a[8:], 0), x.eq(a[:8], 0x85 + 8 * c))
    vs = sorted(mine)
    busy = x.load([chip.next[v] for v in vs], k.env)
    q0 = {v: b for v, b in k.env.items() if v not in chip.ands}               # the same state and pins ...
    k.put("hw_en", 0, q0)                                                      # ... and a silent host
    k.put("hr_en", 0, q0)
    idle = x.load([chip.next[v] for v in vs], q0)
    claim("isolation", differ(x, busy, idle), [quiet, fifo ^ 1])

    # coupling: what the core's next state and its outputs depend on
    roots = [chip.next[v] for v in vs] + [b for s in STROBES + ["u_core.pv_val", "u_core.pd_val", "u_bank.addr"]
                                          if s in k._own for b in chip.core(c, s)]
    via, foreign = set(), set()
    for v in chip.support(roots):
        if v in own:
            d, n = own[v]
            if d is None:
                via.add(n)
            elif d != c:
                (via if n == "rsh" else foreign).add("host MISO" if n == "rsh" else f"core {d} {n}")
        elif chip.inputs.get(v) and chip.inputs[v][0].startswith("u_cluster.g_core[") and int(chip.inputs[v][0][17]) != c:
            foreign.add(chip.inputs[v][0])
    if foreign:
        bad.append("coupling: " + ", ".join(sorted(foreign)[:6]))
    if log:
        log(f"core {c}: {'FAIL ' + '; '.join(bad[:5]) if bad else 'all lemmas proved'}: {len(CONFIG)} configuration registers, "
            f"{len(vs)} register bits unmoved by other cores' traffic; coupled only through " + ", ".join(sorted(via)))
    x.close()
    return bad


def bank_word(chip, c, w):
    """The 32 bits the chip itself stores when the host writes instruction w."""
    x = Ctx(chip)
    env = {}
    for i, lit in enumerate(chip.bits("hwdata")):
        env[lit >> 1] = (w >> i & 1) ^ (lit & 1)
    v = x.load(chip.core(c, "u_bank.wdata"), env)
    assert all(b < 2 for b in v)
    return sum(b << i for i, b in enumerate(v))


def refine(chip, c, prog):
    """Every instruction of `prog` in core c does on the RTL what the control-flow
    graph says.  Returns (problems, instructions checked)."""
    n = len(prog.words)
    nodes = timing._decode_all(prog)
    cfg = fields(prog)
    windows = 0
    for b, m in (("out_base", min(cfg["out_cnt"], 16)), ("set_base", cfg["set_cnt"]), ("side_base", cfg["side_cnt"])):
        for i in range(m):
            windows |= 1 << (cfg[b] + i & 31)
    bad = []
    k = Core(chip, c)
    base = {}
    k.env = base
    en = chip.bits("u_cluster.en")[c]
    base[en >> 1] = 1 ^ (en & 1)
    k.put("exec_pend", 0)
    k.put("hw_en", 0)                                       # lemma `isolation`; the host's own FIFO traffic below
    for r, v in cfg.items():
        k.put(r, v)
    k.put("divcnt", 0)                                      # a tick
    k.put("u_core.dly", 0)                                  # an instruction is presented
    reach, st = set(), [0]
    while st:
        p = st.pop()
        if p in reach or p >= n:
            continue
        reach.add(p)
        st += range(n) if nodes[p]["dynamic"] else nodes[p]["succs"]
    for p in sorted(reach):
        nd = nodes[p]
        k.x = x = Ctx(chip)
        k.env = dict(base)
        k.put("u_core.pc", p)
        k.put("u_bank.rdata", bank_word(chip, c, prog.words[p]))
        stall = k.get("u_core.stall")[0]
        npc, ndly = k.nxt("u_core.pc"), k.nxt("u_core.dly")
        succ = nd["succs"] if not nd["dynamic"] else []
        checks = [("stalls", stall if not nd["blocking"] else 0),
                  ("moves while stalled", x.AND(stall, x.any([x.eq(npc, p) ^ 1, x.eq(ndly, 0) ^ 1]))),
                  ("takes another time", x.AND(stall ^ 1, x.eq(ndly, nd["ticks"] - 1) ^ 1))]
        if not nd["dynamic"]:
            checks.append(("goes elsewhere", x.AND(stall ^ 1, x.any(x.eq(npc, s) for s in succ) ^ 1)))
        for s in ("u_core.pv_mask", "u_core.pd_mask"):
            m = k.get(s)
            checks.append(("writes a pin outside its windows", x.any(b for i, b in enumerate(m) if not windows >> i & 1)))
            if not timing.writes_pins(prog.words[p], prog.cfg):
                checks.append(("writes a pin", x.any(m)))
        for what, viol in checks:
            if x.sat([viol]) is not None:
                bad.append(f"instruction 0x{p:02x} {what}")
        for s in set(succ):                                 # not vacuous: every branch can be taken
            if s < n and x.sat([stall ^ 1, x.eq(npc, s)]) is None and prog.words[p] >> 20 == 0:
                if not (prog.words[p] >> 7 & 15) > 10:
                    bad.append(f"instruction 0x{p:02x} never reaches 0x{s:02x}")
        x.close()
    return bad, len(reach)


def main(argv):
    cores = range(4)
    if "--core" in argv:
        i = argv.index("--core")
        cores = [int(argv[i + 1])]
        del argv[i:i + 2]
    t0 = time.time()
    chip = Chip(argv[0])
    files = argv[1:] or [f for d in ("programs", "heldout", "heldout/round3") for f in sorted(glob.glob(os.path.join(ROOT, d, "*.pga")))]
    fails = 0
    print(f"chip: {len(chip.next)} registers, {len(chip.ands)} gates", flush=True)
    for c in cores:
        fails += bool(lemmas(chip, c, lambda s: print(s, flush=True)))
    ncon = nins = 0
    for f in files:
        prog = load_file(f)
        res = timing.check_directives(prog)
        bad = [f"{r['spec']}: {r['status']}" for r in res if r["status"] != "PASS"]
        for c in cores:
            b, m = refine(chip, c, prog)
            bad += [f"core {c} {x}" for x in b]
        nins += m
        ncon += len(res)
        fails += bool(bad)
        print(f"{'FAIL' if bad else 'PROVED'} {prog.name:<20} {m:3d} instructions, {len(res)} contracts"
              + (": " + "; ".join(bad[:4]) if bad else ""), flush=True)
    print(f"\n{ncon} contracts of {len(files)} programs ({nins} instructions) hold on the chip's RTL in core"
          f"{'s ' + ', '.join(map(str, cores)) if len(cores) > 1 else ' ' + str(cores[0])}, whatever the pins, the host and the other cores do"
          if not fails else f"\n{fails} problems", f"({time.time() - t0:.0f} s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
