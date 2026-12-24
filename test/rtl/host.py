"""The host port through the pins, against the register map of docs/registers.md.

    test/rtl/build.sh build/rtl
    python3 test/rtl/host.py build/rtl [--gate] [--n 1500]

Random frames at clk/8: bursts of writes and reads that start anywhere in the map, on running and
stopped cores, addresses that do not exist, frames cut short after any byte, FIFO bursts
through a core that echoes, and resets at any clock of a frame.  What must come back is kept here
in a dictionary, written from the documentation; the golden model takes no part.  At the end every
index of the pin space (docs/isa.md) is read by a program while the pins change.

SPDX-License-Identifier: Apache-2.0
"""
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "..", "tools")]
import rtl_bench as rb  # noqa: E402
from polyglot.host import imem, read_frame, write_frame  # noqa: E402

CFG = [0xFFFFFF, 0x7FFFFF, 0xFFFFFF, 0x07FFFF, 0x007FFF]             # CLKDIV EXECCTRL SHIFTCTRL PINCTRL PINCTRL2
ECHO = """
.program echo
    pull
    mov x, osr
    in x, 16
    push
"""


class Map:
    """What the documentation says a read returns.  None: it changes by itself."""

    def __init__(self):
        self.r = {a: 0 for a in range(0x80)}
        self.r |= {a: 0 for a in range(0xC0, 0x100)}
        self.r |= {0xA0: 0, 0xA2: 0, 0xA5: 0x504702, 0xA7: 0}
        self.w = {0xA2: 0xFF, 0xA7: 0xFF}
        for c in range(4):
            for n, m in enumerate(CFG):
                self.w[0x80 + 8 * c + n] = m
            self.w[0x86 + 8 * c] = 0xFF
            self.w[0xA8 + c] = self.w[0xB8 + c] = 0xFFFF
        self.mem = [[None] * 256 for _ in range(4)]
        self.on = 0

    def after_reset(self):
        """The SRAMs keep their words; every register is 0, but for the end of the program's loop."""
        self.on = 0
        for a in self.r:
            if a != 0xA5:
                self.r[a] = 0x7F << 7 if 0x80 <= a < 0xA0 and a & 7 == 1 else 0

    def bank(self, a):
        return (a >> 8 & 3, a & 0xFF) if a >> 10 == 1 else None

    def write(self, a, v):
        b = self.bank(a)
        if b:
            if not self.on >> b[0] & 1:
                self.mem[b[0]][b[1]] = v
        elif a == 0xA0:
            self.on = self.r[a] = v & 0xF
        elif a in self.w:
            self.r[a] = v & self.w[a]

    def read(self, a):
        b = self.bank(a)
        if b:
            return 0 if self.on >> b[0] & 1 else self.mem[b[0]][b[1]]
        return 0 if a >> 8 else self.r.get(a)


def pin_space(check, r):
    """Every index of the pin space, read by a program: which pin it is, and nothing behind the last one."""
    for base in range(0, 32, 5):
        level = {}
        b = rb.ChipBench(stim=lambda t: level)
        b.load(0, f".program look\n.in {base}\n.out uo0 7\n pull\n out pins, 16 [4]\n mov x, pins\n in x, 16\n push\n")
        b.run(100)
        for _ in range(12):
            level = {p: r.randrange(2) for p in (*range(8), *range(16, 21))}
            b.run(50)
            uo = r.getrandbits(7)
            b.push(0, uo)
            b.run(400)
            pins = {**level, **{8 + i: uo >> i & 1 for i in range(7)}, 15: 0, 23: 1}
            got = b.rx[0][-1]
            for i in range(16):
                p = (base + i) & 31
                if p not in (21, 22):                            # SCK and MOSI stay as the last frame left them
                    check(f"pin {p}", got >> i & 1, pins.get(p, 0))
        b.close()


def main(argv):
    n = int(argv[argv.index("--n") + 1]) if "--n" in argv else 1500
    rb.open_lib(argv[0], "--gate" in argv)
    b, m, r = rb.ChipBench(), Map(), random.Random(1)
    wrong, compared, frames = [], 0, 0

    def send(a, words, cut=None):
        nonlocal frames
        f = write_frame(a, words)
        f = f if cut is None else f[:cut]
        b._frame(f)
        frames += 1
        for i in range((len(f) - 2) // 3):                       # a word counts when its last bit is in
            m.write(a if a & 0x7FE7 == 0x85 else (a + i) & 0x7FFF, words[i])

    def ask(a, k):
        nonlocal frames
        x = b._frame(read_frame(a, k))
        frames += 1
        return [x[i] << 16 | x[i + 1] << 8 | x[i + 2] for i in range(2, 2 + 3 * k, 3)]

    def check(what, got, want):
        nonlocal compared
        compared += 1
        if got != want:
            wrong.append(f"{what}: {got:06x}, not {want:06x}")

    b.load(3, ECHO)
    m.mem[3] = [None] * 256
    for i, v in enumerate(b.prog.regs(0)[k] for k in range(5)):
        m.r[0x98 + i] = v
    m.r[0x9E], m.r[0xAB], m.r[0xBB] = 0, b.prog.cfg["poly"], b.prog.cfg.get("poly_hi", 0)
    for c in range(3):
        send(imem(c), [r.getrandbits(24) for _ in range(256)])
        send(0x80 + 8 * c, [r.getrandbits(24) for _ in range(5)])
        send(0x86 + 8 * c, [r.getrandbits(8)])
    send(0xA8, [r.getrandbits(16) for _ in range(3)])
    send(0xB8, [r.getrandbits(16) for _ in range(3)])
    send(0xA2, [0])
    send(0xA0, [0xF008])                                         # core 3 runs, the others stay stopped
    m.r[0x9E] = None
    held = []                                                    # words waiting in core 3's RX FIFO
    for _ in range(n):
        k = r.random()
        if k < 0.30:                                             # write something, sometimes cut short
            c = r.randrange(3)
            a, room = r.choice([(imem(c, r.randrange(256)), 24), (0x80 + 8 * c + r.randrange(5), 1), (0xA8 + c, 1), (0xB8 + c, 1), (0xA2, 1), (0xA7, 1), (0x86 + 8 * c, 1),
                                (imem(3, r.randrange(256)), 6), (r.choice([0x100, 0x3F0, 0x800, 0x7F00]) + r.randrange(256), 3), (r.randrange(0x60), 4)])
            words = [r.getrandbits(24) for _ in range(r.randrange(1, room + 1))]
            if 0x80 <= a < 0xA0 and a & 7 < 5:                   # several registers of a core in one frame
                words = [r.getrandbits(24) for _ in range(r.randrange(1, 6 - (a & 7)))]
            send(a, words, r.randrange(2, 3 + 3 * len(words)) if r.random() < 0.3 else None)
        elif k < 0.75:                                           # read from anywhere, across borders
            c = r.randrange(4)
            a = r.choice([imem(c, r.randrange(256)), 0x80 + 8 * c + r.randrange(5), 0xA8 + r.randrange(4), 0xB8 + r.randrange(4), 0xA5, 0xA2, 0xA7, 0xA0,
                          r.choice([0x100, 0x3F0, 0x800, 0x7F00]) + r.randrange(256), r.randrange(0x78), 0xC0 + r.randrange(0x30)])
            got, x = ask(a, r.randrange(1, 12)), a
            for i, g in enumerate(got):
                if x & 0x7FE7 == 0x85:                           # a FIFO keeps the address, and gives its words away
                    want = 0x800000 | held.pop(0) if x == 0x9D and held else 0
                else:
                    want = m.read(x)
                    x = (x + 1) & 0x7FFF
                if want is not None:
                    check(f"word {i} of a read from {a:04x}", g, want)
        else:                                                    # through the echo and back
            words = [r.getrandbits(16) for _ in range(r.randrange(0, 5 - len(held)))]
            if words:
                send(0x9D, words)
                held += words
                b._adv(100)
            if r.random() < 0.3:                                 # a read that stops inside a word takes the whole ones only
                whole = r.randrange(0, len(held) + 1)
                x = b._frame(read_frame(0x9D, whole + 1)[:2 + 3 * whole + r.randrange(0, 3)])
                got = [x[i] << 16 | x[i + 1] << 8 | x[i + 2] for i in range(2, 2 + 3 * whole, 3)]
            else:
                whole = r.randrange(1, 6)
                got = ask(0x9D, whole)
            frames += 1
            for i, g in enumerate(got):
                check(f"FIFO word {i} of {whole}", g, 0x800000 | held.pop(0) if held else 0)
        if r.random() < 0.02:                                    # a reset in the middle of a read
            f = read_frame(r.choice([0xA5, 0x9D, 0x80 + 8 * r.randrange(4), imem(r.randrange(3)), 0xA3]), 3)
            rb.LIB.chip_frame(b.c, f, len(f))
            b.clocks += rb.LIB.chip_run(b.c, r.randrange(1, 700), 0, 0, 0, 0)
            check("outputs in the reset", rb.LIB.chip_reset(b.c, r.randrange(1, 5)), 0)
            m.after_reset()
            held = []
            send(0x80 + 8 * 3, [b.prog.regs(0)[k] for k in range(5)])
            send(0xA0, [0xF008])
            m.r[0x9E] = None
        if len(wrong) > 10:
            break
    b.close()
    pin_space(check, r)
    s = rb.STATS
    if s["miso_bad"]:
        wrong.append(f"MISO not low between reads on {s['miso_bad']} clocks")
    if s["gate_bad"]:
        wrong.append(f"the netlist differs on {s['gate_bad']} clocks")
    for w in wrong[:10]:
        print("WRONG", w)
    print(f"host port: {frames} frames, {compared} words compared, {s['cycles']} clocks, {len(wrong)} wrong")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
