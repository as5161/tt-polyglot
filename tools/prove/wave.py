"""Whole transfers proved on the chip's RTL, for every data word at once.

    python3 tools/prove/wave.py build/chip.aag [names]

A program is executed symbolically: each instruction is one step of the RTL of
the whole chip (aig.py) with the data word, the input pins and everything
outside the core left as unknowns; branches that depend on data are followed
both ways and merged where they meet again.  The waveform that comes out, tick
by tick, is compared with the protocol's by a SAT solver.  Each proof starts at a
label in any register state that satisfies its precondition and ends there with
the precondition true again, so it holds for every transfer in a stream.

prove.py shows that nothing moves between the instructions and that ticks are
CLKDIV clocks apart.

SPDX-License-Identifier: Apache-2.0
"""
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path[:0] = [HERE, os.path.join(ROOT, "tools")]
from aig import Chip, Ctx  # noqa: E402
from polyglot import timing  # noqa: E402
from polyglot.asm import load_file  # noqa: E402
from polyglot.bench import pin  # noqa: E402
from prove import Core, bank_word, fields  # noqa: E402

REGS = dict(x=16, y=16, isr=16, osr=16, crc=32, isr_cnt=5, osr_cnt=5, lc_prev=1, lc_half=1, lc_err=1, lc_run=3)


class Run:
    """Symbolic execution of one core from `start` for `ticks` ticks."""

    def __init__(self, chip, prog, start, ticks, pins, words=(), line=None, init=None, core=0):
        self.chip, self.prog, self.c = chip, prog, core
        self.nodes = timing._decode_all(prog)
        self.x = x = Ctx(chip)
        self.words = [x.vars(f"word{i}", 16) for i in range(len(words) or 4)]
        self.pins = [pin(p) for p in pins]
        self.wave = {p: [0] * ticks for p in self.pins}
        self.pushes, self.ends = [], []
        self.line = line                                  # line(x, tick) -> {pin: literal}
        k = Core(chip, core)
        k.x = x
        k.env = {}
        en = chip.bits("u_cluster.en")[core]
        k.env[en >> 1] = 1 ^ (en & 1)
        k.put("exec_pend", 0)
        k.put("hw_en", 0)
        for r, v in fields(prog).items():
            k.put(r, v)
        k.put("divcnt", 0)
        k.put("u_core.dly", 0)
        self.k, self.base = k, dict(k.env)
        st = {r: x.vars(r, n) for r, n in REGS.items()}
        for r, v in (init or {}).items():
            st[r] = [v >> i & 1 for i in range(REGS[r])] if isinstance(v, int) else v
        st["pins"] = [x.var(("pin", p)) for p in self.pins]
        st["n"] = 0                                       # words taken so far
        todo = {(0, prog.labels[start]): (1, st)}
        while todo:
            key = min(todo)
            cond, st = todo.pop(key)
            t, pc = key
            if t >= ticks:
                self.ends.append((t, pc, cond, st))
                continue
            for cnd, npc, nst in self.step(t, pc, cond, st, ticks):
                nk = (t + self.nodes[pc]["ticks"], npc)
                if nk in todo:
                    c0, s0 = todo[nk]
                    assert s0["n"] == nst["n"], "paths that took different numbers of words meet"
                    todo[nk] = (x.OR(c0, cnd), {r: nst[r] if r == "n" else [x.ITE(cnd, a, b) for a, b in zip(nst[r], s0[r])] for r in nst})
                else:
                    todo[nk] = (cnd, nst)

    def step(self, t, pc, cond, st, ticks):
        x, k = self.x, self.k
        k.env = dict(self.base)
        k.put("u_core.pc", pc)
        k.put("u_bank.rdata", bank_word(self.chip, self.c, self.prog.words[pc]))
        for r in REGS:
            if r == "crc":
                k.put("u_core.crc", st[r])
            else:
                k.put("u_core." + r, st[r])
        word = self.words[st["n"]] if st["n"] < len(self.words) else x.vars("more", 16)
        k.put("u_core.tx_data", word)
        k.put("u_core.tx_empty", 0)                       # the next word is there
        k.put("u_core.rx_full", 0)
        level = [x.var(("line", t, i)) for i in range(32)]
        if self.line and t >= 0:
            for p, v in self.line(x, t).items():
                level[p] = v
        k.put("u_core.pins", level)
        stall = k.get("u_core.stall")[0]
        go = x.AND(cond, stall ^ 1)
        if self.nodes[pc]["blocking"] and x.sat([cond, stall]) is not None:
            raise AssertionError(f"tick {t}: instruction 0x{pc:02x} can stall")
        nst = {r: k.nxt("u_core." + r) for r in REGS}
        m, v = k.get("u_core.pv_mask"), k.get("u_core.pv_val")
        nst["pins"] = [x.ITE(m[p], v[p], old) for p, old in zip(self.pins, st["pins"])]
        for i in range(t, min(ticks, t + self.nodes[pc]["ticks"])):
            for p, lv in zip(self.pins, nst["pins"]):
                self.wave[p][i] = x.OR(self.wave[p][i], x.AND(cond, lv))
        pop = k.get("u_core.tx_pop")[0]
        if pop > 1 and x.sat([cond, pop]) is not None and x.sat([cond, pop ^ 1]) is not None:
            raise AssertionError(f"tick {t}: a word is taken on some paths only")
        took = pop == 1 or pop > 1 and x.sat([cond, pop ^ 1]) is None
        nst["n"] = st["n"] + int(took)
        push = k.get("u_core.rx_push")[0]
        if x.sat([cond, push]) is not None:
            self.pushes.append((t, x.AND(cond, push), k.get("u_core.rx_data")))
        npc = k.nxt("u_core.pc")
        for s in sorted(set(self.nodes[pc]["succs"])):
            c = x.AND(go, x.eq(npc, s))
            if x.sat([c]) is not None:
                yield c, s, dict(nst)


def check(r, spec, end, inv):
    """Waveform and pushed words against the specification; the run ends at
    `end` with the invariant true.  Returns a list of differences."""
    x, bad = r.x, []
    for p, want in spec.get("pins", {}).items():
        got = r.wave[pin(p)]
        for t, (g, w) in enumerate(zip(got, want)):
            if w is not None and x.sat([x.XOR(g, w)]) is not None:
                bad.append(f"{p} differs in tick {t}")
                break
        if len(want) != len(got):
            bad.append(f"{p}: {len(got)} ticks, specification {len(want)}")
    if "push" in spec:
        want = spec["push"]
        if len(r.pushes) != len(want):
            bad.append(f"{len(r.pushes)} words pushed, specification {len(want)}")
        for (t, c, d), (w, bits) in zip(r.pushes, want):
            if x.sat([c ^ 1]) is not None:
                bad.append(f"word at tick {t} is not always pushed")
            if x.sat([x.any(x.XOR(a, b) for a, b in zip(d[:bits], w))]) is not None:
                bad.append(f"word at tick {t} differs")
    at = r.prog.labels[end]
    if any(pc != at for _, pc, c, _ in r.ends) or not r.ends:
        bad.append(f"does not end at `{end}`: " + ", ".join(f"0x{pc:02x} at {t}" for t, pc, _, _ in r.ends))
    for t, _, c, st in r.ends:
        for reg, v in inv.items():
            if x.sat([c, x.eq(st[reg], v) ^ 1]) is not None:
                bad.append(f"{reg} is not {v} at the end")
    return bad


# --- the protocols ------------------------------------------------------------
def rep(bits, n):
    return [b for b in bits for _ in range(n)]


def uart_tx(chip, core):
    r = Run(chip, load("uart_tx"), "getb", 80, ["uo0"], core=core)
    w = r.words[0]
    return check(r, dict(pins=dict(uo0=rep([1, 0] + w[:8], 8))), "getb", {}), \
        "stop, start, 8 data bits LSB first, 8 ticks each, for every byte"


def uart_rx(chip, core):
    """The line is unknown except in the middle tick of each bit."""
    x_bits = {}

    def line(x, t):
        if not x_bits:
            x_bits["b"] = x.vars("byte", 8)
        if t == 0:
            return {16: 0}                                # the start edge
        k = t // 8                                        # 0 = start bit, 1..8 data, 9 stop
        if t % 8 == 4 and 1 <= k <= 8:
            return {16: x_bits["b"][k - 1]}
        if t % 8 == 4 and k == 9:
            return {16: 1}
        return {}
    r = Run(chip, load("uart_rx"), "start", 77, [], line=line, init=dict(isr_cnt=0), core=core)
    return check(r, dict(push=[(x_bits["b"] + [0] * 8, 16)]), "start", dict(isr_cnt=0)), \
        "delivers every byte although the line is looked at only in the middle eighth of each bit"


def spi_master(chip, core):
    miso = {}

    def line(x, t):
        k = (t - 5) // 4
        if (t - 5) % 4 == 0 and 0 <= k < 8:               # SCK rises: the target's bit is on the wire
            miso.setdefault(k, x.var(("miso", k)))
            return {3: miso[k]}
        return {}
    prog = load("spi_master")
    prog.labels["idle"] = 1
    r = Run(chip, prog, "idle", 36, ["uio0", "uio1", "uio2"], line=line, core=core)
    w = r.words[0]
    x = r.x
    data = [w[7 - i] for i in range(8)]
    sck = [0] * 3 + [0, 0, 1, 1] * 8 + [0]
    cs = [1] + [0] * 35
    mosi = [None] * 3 + rep(data, 4) + [data[7]]
    # one word per transfer here: after it, CS stays low while the FIFO has another word
    ends = {pc for _, pc, _, _ in r.ends}
    prog.labels["end"] = next(iter(ends)) if len(ends) == 1 else -1
    got = [miso[7 - i] for i in range(8)]
    bad = check(r, dict(pins=dict(uio0=sck, uio1=cs, uio2=mosi), push=[(got, 8)]), "end", {})
    del x
    return bad, "full duplex: MOSI, SCK, CS and the received byte, for every pair of bytes"


def ws2812(chip, core):
    r = Run(chip, load("ws2812"), "bit", 192, ["uo1"], init=dict(osr_cnt=16), core=core)
    w = r.words[0]
    want = []
    for i in range(16):
        want += [0] * 4 + [1] * 4 + [w[15 - i]] * 4
    return check(r, dict(pins=dict(uo1=want)), "bit", dict(osr_cnt=16)), "16 bits, each 4 low, 4 high, 4 = the bit, for every word"


def dshot600(chip, core):
    r = Run(chip, load("dshot600"), "bit", 128, ["uo2"], init=dict(osr_cnt=16), core=core)
    w = r.words[0]
    want = []
    for i in range(16):
        want += [0] * 2 + [1] * 3 + [w[15 - i]] * 3
    return check(r, dict(pins=dict(uo2=want)), "bit", dict(osr_cnt=16)), "a frame of 16 bits, 8 ticks each, for every word"


def manchester_tx(chip, core):
    r = Run(chip, load("manchester_tx"), "top", 96, ["uo2", "uo3"], init=dict(osr_cnt=16), core=core)
    w = r.words[0]
    p = [None] * 2
    for i in range(16):                                   # 1 = low then high; two ticks after `top`
        p += [w[i] ^ 1] * 3 + [w[i]] * 3
    p = p[:96]
    n = [None if b is None else b ^ 1 for b in p]
    return check(r, dict(pins=dict(uo2=p, uo3=n)), "top", dict(osr_cnt=16)), \
        "16 bits, 3 ticks a half, differential, for every word"


def load(name):
    return load_file(os.path.join(ROOT, "programs", name + ".pga"))


PROOFS = [uart_tx, uart_rx, spi_master, ws2812, dshot600, manchester_tx]


def main(argv):
    chip = Chip(argv[0])
    fails = 0
    for fn in PROOFS:
        if argv[1:] and fn.__name__ not in argv[1:]:
            continue
        t = time.time()
        res = []
        for core in range(4):
            bad, what = fn(chip, core)
            res += [f"core {core}: {b}" for b in bad]
        print(f"{'FAIL' if res else 'PROVED'} {fn.__name__:<14} {what} ({time.time() - t:.1f} s)" + ("".join("\n    " + b for b in res[:6])), flush=True)
        fails += bool(res)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
