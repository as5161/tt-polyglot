"""The unknown transmitters for test/learn/run.py.  The learner sees only edges.

`source` is either a library program (name, pin, value -> host words) or a function
value -> [(level, microseconds)] written independently of the chip.  `judge` is a sigrok
decoder: (definition, annotations).  `values(rng)` draws the data of one frame.

SPDX-License-Identifier: Apache-2.0
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "..", "sigrok"), os.path.join(HERE, "..", "proto")]


class Unknown:
    def __init__(self, name, source, values, judge, ms, idle=0):
        self.name, self.source, self.values, self.judge, self.ms, self.idle = name, source, values, judge, ms, idle


def nec(v):
    """A NEC remote as an IR receiver module shows it (active low)."""
    a, c = v
    d = a | (a ^ 255) << 8 | c << 16 | (c ^ 255) << 24
    seq = [(0, 9000), (1, 4500)]
    for i in range(32):
        seq += [(0, 562.5), (1, 1687.5 if d >> i & 1 else 562.5)]
    return seq + [(0, 562.5)]


def sirc(v):
    """A Sony remote, 12 bits, as an IR receiver module shows it."""
    seq = [(0, 2400)]
    for i in range(12):
        seq += [(1, 600), (0, 1200 if v >> i & 1 else 600)]
    return seq


def rc5(rng):
    return 3 << 12 | rng.randrange(4096)


def pt2262(v):
    from cases_b import pt2262_words
    return pt2262_words("".join(v))


def cec(v):
    """HDMI-CEC: start bit 3.7 / 0.8 ms, bits of 2.4 ms, every byte with EOM and ACK bits."""
    seq = [(0, 3700), (1, 800)]
    for i, x in enumerate(v):
        for b in [x >> k & 1 for k in range(7, -1, -1)] + [int(i == len(v) - 1), 0]:
            seq += [(0, 600), (1, 1800)] if b else [(0, 1500), (1, 900)]
    return seq[:-1]


def vpw_words(v):
    return [(len(v) - 1) << 8] + [x << 8 for x in v]


def lin(v):
    from test_lin import host_words
    return host_words(v[0], v[1:])


def qi(v):
    p = [0x03, v]
    p.append(p[0] ^ p[1])
    return [len(p) - 1] + [x << 1 for x in p]


UNKNOWN = [
    Unknown("NEC remote", nec, lambda r: (r.randrange(256), r.randrange(256)), ("ir_nec:ir=D", "ir_nec"), 110, 1),
    Unknown("Sony remote", sirc, lambda r: r.randrange(4096), None, 45, 1),
    Unknown("RC5 remote", ("ir_rc5_tx", "uo2", lambda v: [v << 2]), rc5, ("ir_rc5:ir=D:polarity=active-high", "ir_rc5"), 110),
    Unknown("PT2262 433 MHz", ("pt2262_tx", "uo0", pt2262), lambda r: [r.choice("01F") for _ in range(12)], ("rc_encode:data=D", "rc_encode"), 70),
    Unknown("DALI", ("dali_tx", "uo0", lambda v: [v]), lambda r: r.randrange(65536), ("dali:dali=D:polarity=active-low", "dali"), 40, 1),
    Unknown("DSI", ("../heldout/dsi_tx", "uo0", None), lambda r: r.randrange(256), ("dsi:dsi=D:polarity=active-high", "dsi"), 40),
    Unknown("HDMI-CEC", cec, lambda r: [0x40, r.choice([0x04, 0x0D, 0x36, 0x44, 0x82])], ("cec:cec=D", "cec"), 120, 1),
    Unknown("J1850 VPW", ("j1850_vpw_tx", "uo0", vpw_words), lambda r: [r.randrange(256) for _ in range(r.randrange(3, 7))], "vpw", 12),
    Unknown("Qi charger", ("qi_tx", "uo0", qi), lambda r: r.randrange(256), ("qi:qi=D", "qi"), 60),
    Unknown("UART 115200", ("uart_tx", "uo0", lambda v: v), lambda r: [r.randrange(256) for _ in range(4)], ("uart:rx=D:baudrate=115200", "uart=rx-data"), 3, 1),
    Unknown("LIN", ("lin_tx", "uo1", lin), lambda r: [r.randrange(48)] + [r.randrange(256) for _ in range(4)], ("uart:rx=D:baudrate=19200,lin", "lin"), 20, 1),
]
