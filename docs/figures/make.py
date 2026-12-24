"""The figures of the documentation, drawn from runs of the chip's RTL.

    ./pg test uart_tx              # builds build/rtl
    python3 docs/figures/make.py

SPDX-License-Identifier: Apache-2.0
"""
import os
import random
import sys
from xml.sax.saxutils import escape

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path[:0] = [os.path.join(ROOT, *p.split("/")) for p in ("tools", "test/rtl", "test/learn", "test/sigrok")]
INK, SOFT, RULE = "#0f262d", "#4a626a", "#8fa7a0"
LEADS = ["#20282b", "#7a4a21", "#c32b1f", "#d06a00", "#a58200", "#1e8040", "#1c5fb8", "#7a3db8"]
FONT = "ui-sans-serif, system-ui, -apple-system, 'Segoe UI', Helvetica, Arial, sans-serif"
MONO = "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"


class Svg:
    def __init__(self, w, h):
        self.w, self.h, self.out = w, h, []

    def text(self, x, y, s, size=13, fill=INK, anchor="start", weight=400, mono=False):
        self.out.append(f'<text x="{x:.4g}" y="{y:.4g}" font-size="{size}" fill="{fill}" text-anchor="{anchor}"'
                        + (f' font-weight="{weight}"' if weight != 400 else "") + (' class="m"' if mono else "") + f'>{escape(s)}</text>')

    def path(self, d, stroke, width=1.4, dash=None):
        self.out.append(f'<path d="{d}" fill="none" stroke="{stroke}" stroke-width="{width}"' + (f' stroke-dasharray="{dash}"' if dash else "") + "/>")

    def rect(self, x, y, w, h, fill="none", stroke=None, r=0, width=1.4):
        self.out.append(f'<rect x="{x:.4g}" y="{y:.4g}" width="{w:.4g}" height="{h:.4g}" fill="{fill}"'
                        + (f' stroke="{stroke}" stroke-width="{width}"' if stroke else "") + (f' rx="{r}"' if r else "") + "/>")

    def save(self, name, title):
        with open(os.path.join(HERE, name), "w") as f:
            f.write(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {self.w} {self.h}" font-family="{FONT}">\n<title>{escape(title)}</title>\n'
                    f'<style>.m{{font-family:{MONO}}}</style>\n<rect width="{self.w}" height="{self.h}" fill="#fff"/>\n' + "\n".join(self.out) + "\n</svg>\n")
        print(name, os.path.getsize(os.path.join(HERE, name)) // 1024, "KB")


def line(svg, trace, bit, y, x0, scale, end, colour, hi=0, lo=20):
    """One pin of a recording as a path."""
    v = trace[0] >> bit & 1
    d = [f"M{x0:.5g} {y + (hi if v else lo)}"]
    last = v
    for i in range(1, end):
        v = trace[i] >> bit & 1
        if v != last:
            x = f"{x0 + i * scale:.5g}"
            d.append(f"H{x}V{y + (hi if v else lo)}")
            last = v
    d.append(f"H{x0 + end * scale:.5g}")
    svg.path("".join(d), colour, 1.3)


def gloss(svg, anns, y, x0, scale, end, size=11.5, colour=INK):
    """What a decoder read, bracketed under the wave."""
    d = []
    for a, b, text in anns:
        if a >= end:
            continue
        p, q = x0 + a * scale + 0.6, x0 + min(b, end) * scale - 0.6
        d.append(f"M{p:.5g} {y + 4}v-3H{q:.5g}v3")
        if q - p > len(text) * size * 0.5:
            svg.text((p + q) / 2, y + 14, text, size, colour, "middle")
    if d:
        svg.path("".join(d), RULE, 0.8)


def learned(seed):
    """An invented protocol: four frames in, three new ones out, three cores undisturbed."""
    import invent
    import rtl_bench as rb
    from polyglot import srd
    if rb.LIB is None:
        rb.open_lib(os.path.join(ROOT, "build", "rtl"))
    r = invent.round_trip(seed)
    assert r["ok"], r["why"]
    b = r["bench"]
    end = min(len(b.trace), int(r["spoke"][-1][1] + 60 * 60))
    names = ["SCL", "SDA", "TX", "line", "out"]

    def anns(stack, title):
        _, s = srd.decode(b.trace, 1, 60_000_000, names, stack, stack.split(":")[0])
        cls = type(s.decs[0])
        want = next(c for _, t, c in cls.annotation_rows if t == title)
        return [(a[2], a[3], min(a[4], key=len)) for a in s.anns if a[1] in want]
    w, x0 = 1180, 150
    svg = Svg(w, 330)
    scale = (w - x0 - 14) / end
    lanes = [("SCL", "cores 0 and 1, I²C", 0, None), ("SDA", "uio4, uio5", 1, [(p, q, t) for p, q, t in anns("i2c:scl=SCL:sda=SDA", "Address/Data")]),
             ("TX", "core 2, UART", 2, anns("uart:rx=TX:baudrate=115200:format=ascii", "RX")),
             ("Unknown", "from outside, on ui3", 3, [(p, q, f"frame {i + 1}") for i, (p, q) in enumerate(r["said"])]),
             ("Core 3", "on uo2", 4, [(p, q, f"new data {i + 1}") for i, (p, q) in enumerate(r["spoke"])])]
    us = end / 60
    step = next(s for s in (100, 200, 250, 500, 1000) if us / s < 14)
    for k in range(0, int(us // step) + 1):
        x = x0 + k * step * 60 * scale
        svg.path(f"M{x:.5g} 26V304", "#e3ebe8", 0.8)
        if k:
            svg.text(x, 320, f"{k * step} µs" if step < 1000 else f"{k * step // 1000} ms", 10.5, SOFT, "middle")
    y = 32
    for i, (n, who, bit, a) in enumerate(lanes):
        svg.rect(10, y + 1, 7, 15, LEADS[i], r=2)
        svg.text(23, y + 9, n, 12.5, INK, weight=650)
        svg.text(23, y + 22, who, 10.5, SOFT)
        line(svg, b.trace, bit, y, x0, scale, end, LEADS[i])
        y += 30
        if a:
            gloss(svg, a, y - 4, x0, scale, end)
            y += 24
    t0, t1 = r["events"][0][1], r["events"][1][1]
    for t in (t0, t1):
        svg.path(f"M{x0 + t * scale:.5g} 4V304", INK, 1, "4 3")
    svg.text(x0 + t0 * scale - 6, 16, "four frames heard", 11.5, INK, "end", 650)
    svg.text(x0 + t1 * scale + 6, 16, "the program it wrote is loaded into core 3", 11.5, INK, weight=650)
    svg.save("learned.svg", f"An invented protocol ({r['protocol']}) learned by core 3 while the other cores work")
    return r


def chain():
    """From a line in a program to the layout: what each step claims and what shows it."""
    svg = Svg(1180, 250)
    boxes = [("the contract", ".timing exact hi one 4", "a line in the program"), ("the program", "every path, in ticks", "4 to 122 instructions"),
             ("the chip's logic", "2,410 registers", "src/, in Verilog"), ("the tapeout netlist", "34,417 cells", "after place and route"), ("the layout", "76.6 MHz", "slow corner, 60 MHz needed")]
    links = [("path check", "as you type"), ("SAT proof", "4 cores, 60 s for all"), ("equivalence proof", "7,627 of 7,627 points"), ("timing sign-off", "DRC, LVS clean")]
    bw, gap = 176, 74
    x = 0.5 * (1180 - 5 * bw - 4 * gap)
    for i, (a, b, c) in enumerate(boxes):
        svg.rect(x, 70, bw, 92, "#f7c81e" if i == 0 else "#eef3f1", INK, 3)
        svg.text(x + bw / 2, 98, a, 15, INK, "middle", 700)
        svg.text(x + bw / 2, 121, b, 11.5 if i == 0 else 12.5, INK, "middle", mono=i == 0)
        svg.text(x + bw / 2, 143, c, 11.5, SOFT, "middle")
        if i < 4:
            p, q = x + bw + 5, x + bw + gap - 5
            svg.path(f"M{p} 116H{q}", INK, 1.6)
            svg.path(f"M{q - 7} 111L{q} 116L{q - 7} 121", INK, 1.6)
            m, up = (p + q) / 2, i % 2 == 0
            svg.path(f"M{m} {110 if up else 122}V{52 if up else 182}", RULE, 1)
            svg.text(m, 28 if up else 200, links[i][0], 13.5, INK, "middle", 650)
            svg.text(m, 45 if up else 217, links[i][1], 11.5, SOFT, "middle")
        x += bw + gap
    svg.save("chain.svg", "From a timing contract to the layout, and what proves each step")


def blocks():
    """The chip."""
    svg = Svg(1180, 430)
    svg.rect(20, 20, 1140, 390, "#eef3f1", INK, 4, 2)
    svg.rect(40, 40, 1100, 46, "#fff", INK, 3)
    svg.text(590, 60, "Host port: SPI on ui[7:5] and uo[7]", 14.5, INK, "middle", 700)
    svg.text(590, 77, "load, start and swap one core while the others run; FIFOs; stop, step, inject an instruction, read registers", 12, SOFT, "middle")
    for i in range(4):
        x = 40 + i * 278
        svg.path(f"M{x + 133} 86V104", INK, 1.6)
        svg.rect(x, 104, 266, 210, "#fff", INK, 3)
        svg.text(x + 14, 127, f"Core {i}", 15.5, LEADS[[0, 2, 5, 6][i]], weight=750)
        svg.text(x + 252, 127, "256-word SRAM", 12, SOFT, "end")
        for k, (a, b) in enumerate([("X, Y, ISR, OSR", "16 bits each, 1 + delay ticks a step"), ("Line coding", "NRZI, Manchester, BMC, bit stuffing"),
                                    ("CRC", "16 or 32 bits, any polynomial"), ("Divider", "16.8 bits, locks to edges"), ("FIFOs", "4 + 4 words, or 8 one way")]):
            svg.text(x + 14, 154 + 31 * k, a, 12.5, INK, weight=620)
            svg.text(x + 14, 168 + 31 * k, b, 11.5, SOFT)
        svg.path(f"M{x + 133} 314V336", INK, 1.6)
    svg.rect(40, 336, 1100, 54, "#fff", INK, 3)
    svg.text(590, 358, "Pins: 8 two-way (uio), 7 out (uo), 5 in (ui)", 14.5, INK, "middle", 700)
    svg.text(590, 376, "any core can use any pin; open drain; wait for a pattern on 16 pins; 8 flags and a clock counter shared by the cores", 12, SOFT, "middle")
    svg.save("chip.svg", "The four cores of Polyglot between the host port and the pins")


REMOTES = ["LG television", "Xbox 360", "Xfinity cable box", "Philips CD player", "Bose sound bar", "Daikin air conditioner", "Dyson fan", "Roomba",
           "LEGO Mindstorms RCX", "PixMob concert wristband", "Furby", "Maerklin model train"]


def remotes():
    """Real remote controls: what the receiver showed, and what the chip says after hearing it once."""
    import json
    import remotes as rm
    import rtl_bench as rb
    if rb.LIB is None:
        rb.open_lib(os.path.join(ROOT, "build", "rtl"))
    with open(os.path.join(ROOT, "playground", "remotes.json")) as f:
        examples = {x["name"]: x for x in json.load(f)}
    w, x0, x1, step = 1180, 205, 905, 43
    svg = Svg(w, 30 + step * len(REMOTES))
    svg.text(x0, 15, "above: what an infrared receiver showed", 11.5, INK, weight=650)
    svg.text(x0 + 262, 15, "below: what core 3 says after hearing it once", 11.5, LEADS[4], weight=650)
    svg.text(x1 + 20, 15, "the message", 11.5, INK, weight=650)
    y = 27
    for name in REMOTES:
        x = examples[name]
        r, p, said = rm.learn_one(x["raw"], None)
        assert not r["why"], (name, r["why"])
        frames = [(f, h, b) for f, _, h, b in said if b is not None]
        big = max(range(len(frames)), key=lambda i: len(frames[i][0]))     # the longest frame
        heard = [(1 - lv, d / 60) for lv, d in frames[big][0]]
        k = sum(len(f) + 1 for f, _, _ in frames[:big])
        sent = r["out"][k:k + len(heard)]
        end = max(sum(d for _, d in heard), sum(d for _, d in sent))
        for runs, dy, colour in ((heard, 0, INK), (sent, 17, LEADS[4])):
            t, d = 0.0, f"M{x0} {y + dy + 1}"
            for lv, us in runs:                                             # a mark is low, as at the receiver
                d += f"V{y + dy + (13 if lv else 1)}"
                t += us
                d += f"H{x0 + (x1 - x0) * t / end:.5g}"
            svg.path(d + f"V{y + dy + 1}", colour, 1.1)
        b = "".join(map(str, frames[big][2]))
        svg.text(10, y + 13, name, 12.5, INK, weight=650)
        svg.text(10, y + 26, f"{x['button'].replace('_', ' ')}, {end / 1000:.0f} ms", 10.5, SOFT)
        text = f"{int(b, 2):0{(len(b) + 3) // 4}X}"
        svg.text(x1 + 20, y + 13, text if len(text) <= 24 else text[:23] + "…", 11.5, INK, mono=True)
        svg.text(x1 + 20, y + 26, f"{len(b)} bits, {p.kind if p.kind != 'biphase' else 'biphase'}", 10.5, SOFT)
        y += step
    svg.save("remotes.svg", "Twelve remote controls: what an infrared receiver showed, and what the chip says after hearing it once")


def main(argv):
    chain()
    blocks()
    learned(int(argv[0]) if argv else 127)
    remotes()


if __name__ == "__main__":
    main(sys.argv[1:])
