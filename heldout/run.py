#!/usr/bin/env python3
"""Held-out protocols (see POOL.md): run each drawn program on the
cycle-accurate model with the same bench as programs/ and judge it.

Each judge has a negative control that must fail.  Exit code 1 on any
failure.  python3 heldout/run.py [names...]

SPDX-License-Identifier: Apache-2.0
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "test", "sigrok"))

from polyglot.bench import Bench  # noqa: E402

CASES = []


def case(fn):
    CASES.append(fn)
    return fn


def H(name):
    return os.path.relpath(os.path.join(HERE, name), ROOT)


# ------------------------------------------------------------------ SENT (#12) --
# Independent decoder written from SAE J2716: falling edge to falling edge,
# in clock ticks; sync 56, nibbles 12..27; CRC-4 x^4+x^3+x^2+1, seed 0101,
# over the 6 data nibbles followed by one zero nibble (the 2010 recommended
# method).  The CRC is computed bit by bit here, and the lookup table of the
# standard is derived from the polynomial and checked against the published one.

def crc4_bits(nibbles, seed=5, poly=0x1D):
    r = seed
    for n in list(nibbles) + [0]:
        for i in (3, 2, 1, 0):
            r = (r << 1) | ((n >> i) & 1)
            if r & 0x10:
                r ^= poly
    return r & 0xF


def crc4_table(nibbles):
    t = [0, 13, 7, 10, 14, 3, 9, 4, 1, 12, 6, 11, 15, 2, 8, 5]    # J2716 APR2010, appendix
    c = 5
    for n in nibbles:
        c = n ^ t[c]
    return t[c]


def sent_decode(trace, cyc_per_sample, tick_cyc):
    """Returns (frames, errors); a frame is (status, [6 nibbles], crc, crc_ok)."""
    falls = [i for i in range(1, len(trace)) if (trace[i - 1] & 1) and not (trace[i] & 1)]
    rises = [i for i in range(1, len(trace)) if not (trace[i - 1] & 1) and (trace[i] & 1)]
    errs, ticks = [], []
    for a, b in zip(falls, falls[1:]):
        d = (b - a) * cyc_per_sample / tick_cyc
        n = round(d)
        if abs(d - n) > 0.02:
            errs.append(f"pulse of {d:.3f} ticks is not a whole number")
        low = next((r for r in rises if r > a), b) - a
        if low * cyc_per_sample / tick_cyc < 4 - 0.02:
            errs.append("low time under 4 ticks")
        ticks.append(n)
    frames = []
    i = 0
    while i + 9 <= len(ticks):
        if ticks[i] != 56:
            i += 1
            continue
        vals = [t - 12 for t in ticks[i + 1:i + 9]]
        if any(not 0 <= v <= 15 for v in vals):
            errs.append(f"nibble out of range {vals}")
            i += 1
            continue
        st, data, crc = vals[0], vals[1:7], vals[7]
        frames.append((st, data, crc, crc == crc4_bits(data)))
        i += 9
    return frames, errs


def sent_run(frames, pause=None, corrupt=False):
    b = Bench()
    b.load(0, H("sent_tx.pga"))
    words = []
    for st, data in frames:
        crc = crc4_bits(data) ^ (1 if corrupt else 0)
        for n in [56, 12 + st] + [12 + d for d in data] + [12 + crc]:
            words.append(n - 9)
        if pause:
            words.append(pause - 9)
    words.append(100 - 9)                      # a final pause pulse ends the last CRC nibble
    b.push(0, *words)
    total = sum(w + 9 for w in words) * 180
    b.run(total + 3000, record=["uo0"], every=30)
    return sent_decode(b.trace, 30, 180)


@case
def sent():
    t = [crc4_table(d) == crc4_bits(d) for d in ([0] * 6, [15] * 6, [1, 2, 3, 4, 5, 6], [7, 0, 9, 14, 3, 12])]
    frames = [(0, [1, 2, 3, 4, 5, 6]), (3, [15, 15, 15, 0, 0, 0]), (8, [7, 0, 9, 14, 3, 12])]
    got, errs = sent_run(frames)
    ok = all(t) and not errs and [(s, d) for s, d, _, _ in got] == frames and all(c for *_, c in got)
    got2, errs2 = sent_run(frames[:1], pause=240)
    ok2 = not errs2 and len(got2) == 1 and got2[0][3]
    bad, _ = sent_run(frames[:1], corrupt=True)              # negative control: a wrong CRC nibble
    neg = len(bad) == 1 and not bad[0][3]
    return ok and ok2 and neg, (f"{len(got)} frames decoded {[(s, d) for s, d, _, _ in got]}, CRC-4 ok "
                                f"{[c for *_, c in got]}; with 240-tick pause ok {ok2}; table==bitwise {all(t)}; "
                                f"corrupted CRC rejected {neg}; errors {errs[:3]}")


# ------------------------------------------------------------------ PDI (#1) --
from cases_b import Edges, pin_n  # noqa: E402

PDI_KEY = [0xFF, 0x88, 0xD8, 0xCD, 0x45, 0xAB, 0x89, 0x12]     # NVM key 0x1289AB45CDD888FF, LSB first


class PdiDev:
    """XMEGA PDI device side, written from the XMEGA AU manual (PDI chapter):
    samples DATA on rising PDI_CLK, UART frames 8E2, BREAK resets the parser;
    STCS/LDCS on the control/status registers, KEY (8 bytes); answers LDCS
    after a 2-bit guard time, driving DATA after falling edges."""

    def __init__(s, b):
        s.b = b
        s.e = Edges(b, ["uio0"])
        s.bits = None
        s.zeros = 0
        s.expect = None            # ('stcs', reg) / ('key', n)
        s.regs = {0: 0x00, 1: 0x00, 2: 0x00}
        s.key = []
        s.log = []
        s.reply = []               # bits still to drive, one per falling edge
        s.wait_release = False
        s.drv = 1
        s.frame_err = []

    def master_byte(s, v, par, stop):
        if v == 0 and par == 0 and stop == 0:
            return                                 # the start of a BREAK, not a frame
        if (bin(v).count("1") + par) % 2 or stop != 1:
            s.frame_err.append(v)
            return
        if s.expect and s.expect[0] == "stcs":
            s.regs[s.expect[1]] = v
            s.log.append(("STCS", s.expect[1], v))
            s.expect = None
        elif s.expect and s.expect[0] == "key":
            s.key.append(v)
            if len(s.key) == 8:
                s.expect = None
                s.log.append(("KEY", s.key == PDI_KEY))
                if s.key == PDI_KEY:
                    s.regs[0] |= 0x02          # STATUS.NVMEN
        elif v & 0xF0 == 0xC0:
            s.expect = ("stcs", v & 0x0F)
        elif v & 0xF0 == 0x80:
            val = s.regs.get(v & 0x0F, 0)
            s.log.append(("LDCS", v & 0x0F, val))
            par = bin(val).count("1") & 1
            s.reply = [1, 1, 0] + [(val >> i) & 1 for i in range(8)] + [par, 1, 1]
            s.wait_release = True
        elif v == 0xE0:
            s.expect, s.key = ("key", 0), []
        else:
            s.log.append(("?", v))

    def __call__(s, t):
        m = s.b.m

        def edge(p, lvl, t0, cur):
            master_drives = (m.poe >> 1) & 1
            if lvl == 1:                                   # rising PDI_CLK: sample
                if not master_drives:
                    return
                d = (m.pout >> 1) & 1
                s.zeros = 0 if d else s.zeros + 1
                if s.zeros >= 12:
                    s.bits, s.expect = None, None          # BREAK
                    if s.zeros == 12:
                        s.log.append(("BREAK",))
                    return
                if s.bits is None:
                    if d == 0:
                        s.bits = []
                    return
                s.bits.append(d)
                if len(s.bits) == 10:
                    v = sum(b << i for i, b in enumerate(s.bits[:8]))
                    s.master_byte(v, s.bits[8], s.bits[9])
                    s.bits = None
            else:                                          # falling PDI_CLK: drive the next reply bit
                if s.reply and not master_drives:
                    s.wait_release = False
                    s.drv = s.reply.pop(0)
                elif not s.reply:
                    s.drv = 1
        s.e.poll(t, edge)
        return {pin_n("uio1"): s.drv}


def fixed_avr_pdi():
    """sigrok's avr_pdi decoder has two bugs on BREAK: it compares the bit with
    the string '0', so a BREAK longer than one frame (PDI's is 12 bits or more)
    crashes it, and a BREAK outside an instruction annotates a command with no
    start sample, which crashes it too.  Judge with a temporary copy with those
    two lines fixed, registered as 'avr_pdi_fix'.  Reported as a finding."""
    import shutil
    import tempfile
    src = None
    for d in os.environ.get("SIGROKDECODE_DIR", "").split(":") + ["/usr/share/libsigrokdecode/decoders",
                                                                    "/usr/local/share/libsigrokdecode/decoders"]:
        if d and os.path.isdir(os.path.join(d, "avr_pdi")):
            src = os.path.join(d, "avr_pdi")
            break
    if src is None:
        raise RuntimeError("sigrok avr_pdi decoder not found")
    top = tempfile.mkdtemp()
    dst = os.path.join(top, "avr_pdi_fix")
    shutil.copytree(src, dst)
    p = os.path.join(dst, "pd.py")
    code = open(p).read()
    assert code.count("if bitval == '0':") == 1
    code = code.replace("if bitval == '0':", "if bitval == 0:").replace("id = 'avr_pdi'", "id = 'avr_pdi_fix'")
    # a BREAK outside an instruction then reaches the command annotation with no start sample
    old = "        if is_break:\n            self.cmd_insn_parts_nice.append('BREAK')"
    assert code.count(old) == 1
    code = code.replace(old, "        if is_break:\n            if self.cmd_ss is None:\n                self.cmd_ss = ss\n"
                              "            self.cmd_insn_parts_nice.append('BREAK')")
    open(p, "w").write(code)
    os.environ["SIGROKDECODE_DIR"] = top
    return "avr_pdi_fix"


PDI_DEC = None


def pdi_run(words, patch=None):
    global PDI_DEC
    PDI_DEC = PDI_DEC or fixed_avr_pdi()
    b = Bench(nets=[("uio1",)])
    dev = PdiDev(b)
    b.stim = dev
    b.load(0, H("pdi_master.pga"), patch=patch)
    b.push(0, *words)
    b.run(60 * 60 * len(words) + 6000, record=["uio0", "uio1"], every=5)
    ann = b.decode([("reset", "uio0"), ("data", "uio1")], f"{PDI_DEC}:reset=reset:data=data", PDI_DEC)
    return b, dev, ann


@case
def pdi():
    words = [0x100, 0x100, 0xC2, 0x07, 0xC1, 0x59, 0xE0] + PDI_KEY + [0x200 | 0x80]
    b, dev, ann = pdi_run(words)
    cmds = [a for a in ann if a.startswith(("BREAK", "STCS", "LDCS", "KEY"))]
    rx = [w & 0x1FF for w in b.rx[0]]
    want_log = [("BREAK",), ("BREAK",), ("STCS", 2, 0x07), ("STCS", 1, 0x59), ("KEY", True), ("LDCS", 0, 0x02)]
    par_ok = rx and (bin(rx[0] & 0xFF).count("1") + (rx[0] >> 8)) % 2 == 0
    ok = dev.log == want_log and not dev.frame_err and rx[:1] and (rx[0] & 0xFF) == 0x02 and par_ok and \
        not any("error" in a.lower() for a in ann)
    # negative control: odd instead of even parity; the device and sigrok must both object
    nb, ndev, nann = pdi_run([0xC2, 0x07], patch=lambda src: src.replace("mov pins, crc ", "mov pins, !crc"))
    neg = ndev.frame_err and any("par" in a.lower() and "err" in a.lower() for a in nann)
    return bool(ok and neg), (f"device saw {dev.log}; LDCS STATUS read back {hex(rx[0]) if rx else None}; "
                              f"sigrok: {cmds[:8]}; odd-parity mutant rejected {bool(neg)}")


# ------------------------------------------------------------------ Maple Bus (#2) --
def maple_frame(size, src, dst, cmd, data=(), bad_ck=False):
    bs = [size, src, dst, cmd] + list(data)
    ck = 0
    for x in bs:
        ck ^= x
    return bs + [ck ^ (0x5A if bad_ck else 0)]


def maple_run(frames):
    b = Bench()
    b.load(0, H("maple_tx.pga"))
    n = 0
    for fr in frames:
        b.push(0, len(fr) - 1, *fr)
        n += len(fr)
    b.run(15 * (40 + 12 * n * 8) * 2, record=["uo0", "uo1"], every=5)
    return b.decode([("sdcka", "uo0"), ("sdckb", "uo1")], "maple_bus:sdcka=sdcka:sdckb=sdckb", "maple_bus")


@case
def maple():
    f1 = maple_frame(0, 0x00, 0x20, 0x01)                                   # device info request
    f2 = maple_frame(1, 0x00, 0x01, 0x0E, [0x00, 0x00, 0x00, 0x01])        # one data word
    ann = maple_run([f1, f2])
    fields = [a for a in ann if a.split(":")[0] in ("Size", "SrcAP", "DstAP", "Cmd", "Data", "Cksum")]
    vals = [int(a.split(": ")[1], 16) for a in fields]
    starts = sum(a == "Start pattern" for a in ann)
    ends = sum(a == "End pattern" for a in ann)
    errs = [a for a in ann if "error" in a.lower()]
    ok = vals == f1 + f2 and starts == 2 and ends == 2 and not errs
    bad = maple_run([maple_frame(0, 0x00, 0x20, 0x01, bad_ck=True)])      # negative control
    neg = any("Cksum error" in a for a in bad)
    return ok and neg, (f"decoded {len(vals)} bytes {[hex(v) for v in vals]}, start/end patterns {starts}/{ends}, "
                        f"errors {errs[:3]}; wrong checksum flagged {neg}")


# ------------------------------------------------------------------ Commodore IEC (#7) --
US = 60                                                     # cycles per microsecond


class IecListener:
    """A 1541-style listener written from the Commodore serial bus timing
    (VIC-1541 manual, C64 PRG): holds DATA low when ATN falls (present) and
    while busy; when the talker releases CLK it waits 40 us and releases DATA
    (ready for data); if CLK stays released for 200 us it acknowledges EOI by
    pulling DATA low for 60 us; it latches DATA on rising CLK (LSB first) and
    pulls DATA low 40 us after the 8th bit (frame handshake)."""

    def __init__(s, b):
        s.b = b
        s.e = Edges(b, ["uio0", "uio1"])
        s.drv = 1
        s.ev = []                 # (time, action)
        s.state = "idle"
        s.bits = []
        s.eoi = False
        s.got = []                # (byte, under_atn, eoi)
        s.ready_at = None

    def at(s, t, fn):
        s.ev.append((t, fn))

    def __call__(s, t):
        def edge(p, lvl, t0, cur):
            atn, clk = cur
            if p == pin_n("uio0") and lvl == 0:                 # ATN asserted: be present, hold DATA
                s.state, s.bits = "busy", []
                s.at(t0 + 20 * US, lambda: setattr(s, "drv", 0))
            elif p == pin_n("uio1"):
                if lvl == 1 and s.state == "busy":                  # talker ready to send
                    s.state = "rfd_wait"
                    s.at(t0 + 40 * US, s.ready)
                elif lvl == 0 and s.state in ("ready", "eoi"):      # first bit starts
                    s.state, s.bits = "bits", []
                elif lvl == 1 and s.state == "bits":                # bit valid: latch DATA
                    s.bits.append(s.b.pins >> pin_n("uio2") & 1)
                elif lvl == 0 and s.state == "bits" and len(s.bits) == 8:
                    v = sum(bt << i for i, bt in enumerate(s.bits))
                    s.got.append((v, atn == 0, s.eoi))
                    s.state = "busy"
                    s.at(t0 + 40 * US, lambda: setattr(s, "drv", 0))
        s.e.poll(t, edge)
        for ev in sorted(e for e in s.ev if e[0] <= t):
            s.ev.remove(ev)
            ev[1]()
        return {pin_n("uio2"): s.drv}

    def ready(s):
        s.drv, s.state, s.eoi = 1, "ready", False
        t = s.b.t
        s.at(t + 200 * US, s.eoi_check)

    def eoi_check(s):
        if s.state == "ready":                                  # CLK still released: EOI
            s.state, s.eoi, s.drv = "eoi", True, 0
            s.at(s.b.t + 60 * US, lambda: setattr(s, "drv", 1))


def iec_run(items, patch=None):
    """items: (byte, under_atn, eoi, release_after)"""
    b = Bench(nets=[("uio0",), ("uio1",), ("uio2",)])
    lis = IecListener(b)
    b.stim = lis
    b.load(0, H("iec_ctrl.pga"), patch=patch)
    for v, atn, eoi, rel in items:
        b.push(0, (1 if atn else 0) | (2 if eoi else 0), v | (0x100 if rel else 0))
    b.run(len(items) * 2000 * US + 2000 * US, record=["uio2", "uio1", "uio0"], every=60)
    ann = b.decode([("data", "uio2"), ("clk", "uio1"), ("atn", "uio0")], "iec:data=data:clk=clk:atn=atn", "iec")
    return lis, ann


@case
def iec():
    msg = b"HELLO"
    items = [(0x28, True, False, False), (0xF0, True, False, False)]          # LISTEN 8, OPEN channel 0
    items += [(c, False, i == len(msg) - 1, i == len(msg) - 1) for i, c in enumerate(msg)]
    items += [(0x3F, True, False, True)]                                       # UNLISTEN
    lis, ann = iec_run(items)
    want = [(v, a, e) for v, a, e, _ in items]
    sig = [a for a in ann if a.strip() and a.strip() not in ("EOI",)]
    ok = lis.got == want and "L8" in ann and "O0" in ann and "UNL" in ann and "EOI" in ann and \
        "".join(a for a in ann if len(a) == 1 and a.isalpha()) == "HELLO"
    # negative control: data bits sent inverted; the listener and sigrok must disagree with the host bytes
    lis2, ann2 = iec_run(items[:3], patch=lambda src: src.replace("out pins, 1     [2]", "mov pins, !osr  [2]\n    out null, 1"))
    neg = [g[0] for g in lis2.got] != [v for v, *_ in items[:3]]
    return bool(ok and neg), (f"listener got {[(hex(v), 'ATN' if a else '', 'EOI' if e else '') for v, a, e in lis.got]}; "
                              f"sigrok {sig[:20]}; inverted-bit mutant caught {neg}")


# ==================================================================== round 2 ==
# Drawn by drand round 6735409 from POOL2.md: #0 SWIM, #3 DSI, #12 GPIB, #9 SDI-12.

# ------------------------------------------------------------------ STM8 SWIM (#0) --
SWCLK = 7.5                                                 # cycles per SWIM clock (8 MHz)


class SwimTarget:
    """STM8 SWIM target side, written from ST UM0470 (low speed): after the
    entry sequence (>= 8 host pulses longer than 100 us, then the line idle
    for 300 us) it sends a 128-clock synchronisation low; it decodes host
    bits by the low time (< 11 clocks = 1), frames of start + 3 command bits
    or 8 data bits + parity, and answers each with ACK (2 low, 20 high) or,
    on a parity error, NACK (20 low, 2 high) 22 clocks after the parity bit
    starts.  SRST / ROTF / WOTF on a 24-bit address space; ROTF data frames
    start with a 1 and wait for the host's ACK."""

    def __init__(s, b, mem):
        s.b, s.mem = b, dict(mem)
        s.e = Edges(b, ["uio0"])
        s.lows = []               # (start, end) cycles the target pulls the line low
        s.state = "off"
        s.long = 0
        s.last_rise = None
        s.fall = None
        s.bits, s.bit_t = [], []
        s.proto = "CMD"
        s.acks = []               # what the target answered: (frame bits, ack)
        s.writes = {}
        s.host_acks = []
        s.tx = []                 # bytes still to send (ROTF)
        s.wait_host_ack = False

    def drv(s, t):
        return 0 if any(a <= t < b for a, b in s.lows) else 1

    def next_change(s, t):
        c = [x for a, b in s.lows for x in (a, b) if x > t]
        if s.state == "entry" and s.last_rise is not None:
            c.append(s.last_rise + 300 * US)
        return min(c) if c else t + 10 ** 9

    def send_bit(s, t0, bit):
        n = 2 if bit else 20
        s.lows.append((int(round(t0)), int(round(t0 + n * SWCLK))))

    def send_frame(s, t0, v):
        bits = [1] + [(v >> (7 - i)) & 1 for i in range(8)]
        bits.append(sum(bits[1:]) & 1)
        for i, bt in enumerate(bits):
            s.send_bit(t0 + i * 22 * SWCLK, bt)
        s.wait_host_ack = True

    def __call__(s, t):
        s.e.poll(t, lambda p, lvl, t0, cur: s.edge(lvl, t0))
        if s.state == "entry" and s.last_rise is not None and t >= s.last_rise + 300 * US and s.e.last == [1]:
            s.lows.append((t, int(t + 128 * SWCLK)))           # synchronisation frame
            s.state, s.bits = "active", []
        return {pin_n("uio0"): s.drv(t)}

    def edge(s, lvl, t):
        if lvl == 0:
            s.fall = t
            if s.state == "entry":
                s.last_rise = None                             # still in the entry sequence
            return
        if s.fall is None:
            return
        dur = t - s.fall
        if s.state in ("off", "entry"):
            if dur > 100 * US:
                s.long += 1
                if s.long >= 8:
                    s.state, s.last_rise = "entry", t
            return
        bit = 1 if dur < 11 * SWCLK else 0
        if s.wait_host_ack:                                    # host ACK of our data frame
            s.host_acks.append(bit)
            s.wait_host_ack = False
            if s.tx:
                s.send_frame(s.fall + 30 * SWCLK, s.tx.pop(0))
            else:
                s.proto = "CMD"
            return
        s.bits.append(bit)
        s.bit_t.append(s.fall)
        n = 5 if s.proto == "CMD" else 10
        if len(s.bits) < n:
            return
        bits, s.bits = s.bits, []
        data = bits[1:-1]
        ok = bits[0] == 0 and (sum(data) & 1) == bits[-1]
        s.acks.append((bits, ok))
        s.send_bit(s.bit_t[-1] + 22 * SWCLK, 1 if ok else 0)
        s.bit_t = []
        if not ok:
            return
        v = 0
        for bt in data:
            v = v << 1 | bt
        if s.proto == "CMD":
            s.cmd = v
            s.proto = "N" if v in (1, 2) else "CMD"
        elif s.proto == "N":
            s.n, s.addr, s.proto = v, 0, "A1"
        elif s.proto in ("A1", "A2", "A3"):
            s.addr = s.addr << 8 | v
            s.proto = {"A1": "A2", "A2": "A3", "A3": "D"}[s.proto]
            if s.proto == "D" and s.cmd == 1:                  # ROTF: the target sends N bytes
                s.tx = [s.mem.get(s.addr + i, 0) for i in range(s.n)]
                s.proto = "R"
                s.send_frame(t + 30 * SWCLK, s.tx.pop(0))
        elif s.proto == "D":                                   # WOTF data
            s.writes[s.addr] = v
            s.mem[s.addr] = v
            s.addr += 1
            s.n -= 1
            if s.n == 0:
                s.proto = "CMD"


def swim_word(entry=0, recv=0, nbits=8, v=0):
    return entry << 12 | recv << 11 | (nbits - 1) << 8 | v


def swim_run(patch=None):
    b = Bench(nets=[("uio0",)])
    tg = SwimTarget(b, {0x7F80: 0x00, 0x4800: 0x00, 0x4801: 0xFF})
    b.stim = tg
    b.load(0, H("swim_host.pga"), patch=patch)
    words = [swim_word(entry=1)]
    # WOTF 2 bytes to 0x000100: 0x5A 0xC3
    words += [swim_word(nbits=3, v=2 << 5), swim_word(v=2), swim_word(v=0x00), swim_word(v=0x01), swim_word(v=0x00),
              swim_word(v=0x5A), swim_word(v=0xC3)]
    # ROTF 2 bytes from 0x000100, then ROTF 2 bytes from 0x004800 (option bytes)
    for a in (0x000100, 0x004800):
        words += [swim_word(nbits=3, v=1 << 5), swim_word(v=2), swim_word(v=a >> 16), swim_word(v=a >> 8 & 0xFF),
                  swim_word(v=a & 0xFF), swim_word(recv=1), swim_word(recv=1)]
    b.push(0, *words)
    b.run(8 * 1000 * US, record=["uio0"], every=4)
    ann = b.decode([("swim", "uio0")], "swim:swim=swim", "swim", srzip=True)
    return tg, b.rx[0], ann


@case
def swim():
    tg, rx, ann = swim_run()
    rx = [r & 0xFFFF for r in rx]
    sent = [r for r in rx if r < 2]                         # ACK bits of the host's frames
    got = [(r >> 1) & 0xFF for r in rx if r >= 2]           # start | data | parity of the target's frames
    ok = (tg.writes == {0x100: 0x5A, 0x101: 0xC3} and got == [0x5A, 0xC3, 0x00, 0xFF]
          and all(a for _, a in tg.acks) and len(tg.acks) == 17 and tg.host_acks == [1] * 4
          and all(v == 1 for v in sent) and len(sent) == 17
          and "enter sequence" in ann and "synchronization frame" in ann
          and ann.count("write on-the-fly") == 1 and ann.count("read on-the-fly") == 2
          and "address 0x000100" in ann and "address 0x004800" in ann
          and all(f"0x{v:02x}" in ann for v in (0x5A, 0xC3, 0xFF))
          and "nack" not in ann)
    # negative control: odd parity; the target must NACK and sigrok must show it
    tg2, rx2, ann2 = swim_run(patch=lambda src: src.replace("mov pins, crc   [17]", "mov pins, !crc  [17]"))
    neg = any(not a for _, a in tg2.acks) and "nack" in ann2 and 0 in [r & 0xFFFF for r in rx2]
    return bool(ok and neg), (f"target wrote {{{', '.join(f'{k:#x}: {v:#04x}' for k, v in tg.writes.items())}}}, "
                              f"host read {[hex(v) for v in got]}, {len(tg.acks)} host frames all ACKed {all(a for _, a in tg.acks)}, "
                              f"sigrok: enter/sync {'enter sequence' in ann}/{'synchronization frame' in ann}, "
                              f"WOTF {ann.count('write on-the-fly')} ROTF {ann.count('read on-the-fly')}, nack {'nack' in ann}; "
                              f"odd-parity mutant NACKed {neg}")


# ------------------------------------------------------------------ DSI (#3) --
# Judged by sigrok `dsi` and by a check written from the Tridonic DSI v2.0
# specification: idle low, one start transmission bit high (833.3 us +-10 %),
# 8 Manchester information bits (two transmission bits, the second the inverse
# of the first, MSB first), >= 4 stop transmission bits low, > 5 ms between frames.
DSI_TE = 833.3e-6


def dsi_spec(trace, sample_s):
    """Returns (levels, errors) from the line, by the spec alone."""
    te = DSI_TE / sample_s
    edges = [i for i in range(1, len(trace)) if (trace[i] ^ trace[i - 1]) & 1]
    runs = []
    for a, b in zip([0] + edges, edges + [len(trace)]):
        runs.append((trace[a] & 1, (b - a) / te))
    out, errs = [], []
    halves = []
    for r, (lvl, n) in enumerate(runs):
        k = round(n)
        if lvl == 0 and (n > 4 + 6 or r == 0):                 # stop bits + pause (the trace starts idle)
            if len(halves) == 16:                               # the last half was low: it is in this run
                halves.append(0)
                n -= 1
            if halves:
                if len(halves) != 17 or halves[0] != 1:
                    errs.append(f"frame of {len(halves)} transmission bits")
                else:
                    info = halves[1:]
                    if any(info[2 * i] == info[2 * i + 1] for i in range(8)):
                        errs.append("Manchester violation")
                    out.append(sum(info[2 * i] << (7 - i) for i in range(8)))
                if (n - 4) * DSI_TE < 5e-3:
                    errs.append("pause < 5 ms")
            halves = []
            continue
        if abs(n - k) > 0.1 * k or k == 0:
            errs.append(f"run of {n:.2f} TE")
        halves += [lvl] * k
    return out, errs


def dsi_run(levels, patch=None):
    b = Bench()
    b.load(0, H("dsi_tx.pga"), patch=patch)
    b.push(0, *levels)
    b.run((len(levels) + 2) * 25 * 60 * 1000, record=["uo0"], every=600)
    ann = b.decode([("dsi", "uo0")], "dsi:dsi=dsi", "dsi")
    return dsi_spec(b.trace, 600 / 60e6), [int(a.split(": ")[1], 16) for a in ann if a.startswith("Data: ")]


@case
def dsi():
    levels = [0x00, 0xA5, 0xFF, 0x3C, 0x80]
    (spec, errs), sig = dsi_run(levels)
    ok = spec == levels and not errs and sig == levels
    # negative control: the other Manchester convention (first transmission bit = inverse)
    (spec2, _), sig2 = dsi_run(levels, patch=lambda src: src.replace("manchester thomas", "manchester ieee"))
    neg = spec2 != levels and sig2 != levels
    return bool(ok and neg), (f"spec check {[hex(v) for v in spec]} errors {errs[:3]}; sigrok dsi {[hex(v) for v in sig]}; "
                              f"inverted-Manchester mutant caught {neg}")


# ------------------------------------------------------------------ IEEE-488 (#12) --
class GpibListener:
    """IEEE 488.1 acceptor handshake (AH) of one listener: NRFD on ui0, NDAC on
    ui1 (active low).  It holds NDAC low, releases NRFD when ready; on DAV
    asserted it pulls NRFD low, latches DIO (inverted), EOI and ATN, and
    releases NDAC 2 us later; on DAV released it pulls NDAC low and is ready
    again 3 us later.  It logs every handshake violation by the source:
    DAV asserted while NRFD is low, or released while NDAC is still low."""

    def __init__(s, b):
        s.b = b
        s.e = Edges(b, ["uo2"])
        s.nrfd, s.ndac = 0, 0
        s.ev = [(5 * US, "rfd")]
        s.got, s.bad = [], []

    def next_change(s, t):
        c = [a for a, _ in s.ev if a > t]
        return min(c) if c else t + 10 ** 9

    def __call__(s, t):
        s.e.poll(t, lambda p, lvl, t0, cur: s.dav(lvl, t0))
        for ev in sorted(e for e in s.ev if e[0] <= t):
            s.ev.remove(ev)
            if ev[1] == "rfd":
                s.nrfd = 1
            elif ev[1] == "dac":
                s.ndac = 1
        return {pin_n("ui0"): s.nrfd, pin_n("ui1"): s.ndac}

    def dav(s, lvl, t):
        if lvl == 0:                                    # DAV asserted
            if not s.nrfd:
                s.bad.append(("DAV while NRFD", t))
            p = s.b.pins
            s.got.append((~p & 0xFF, not (p >> pin_n("uo0")) & 1, not (p >> pin_n("uo1")) & 1))
            s.nrfd = 0
            s.ev.append((t + 2 * US, "dac"))
        else:                                           # DAV released
            if not s.ndac and s.got:
                s.bad.append(("DAV released before NDAC", t))
            s.ndac = 0
            s.ev = [e for e in s.ev if e[1] != "dac"]
            s.ev.append((t + 3 * US, "rfd"))


GPIB_CH = [("dio%d" % (i + 1), "uio%d" % i) for i in range(8)] + \
    [("eoi", "uo0"), ("atn", "uo1"), ("dav", "uo2"), ("nrfd", "ui0"), ("ndac", "ui1")]


def gpib_run(items, patch=None):
    """items: (byte, eoi, atn)"""
    b = Bench()
    lis = GpibListener(b)
    b.stim = lis
    b.load(0, H("gpib_talker.pga"), patch=patch)
    b.push(0, *[v | e << 8 | a << 9 for v, e, a in items])
    b.run(4 * US)                                       # the program releases every line (out of reset all are 0)
    b.run(len(items) * 40 * US + 50 * US, record=[p for _, p in GPIB_CH], every=6)
    dec = "ieee488:" + ":".join(f"{n}={n}" for n, _ in GPIB_CH)
    ann = b.decode(GPIB_CH, dec, "ieee488")
    return lis, ann


@case
def gpib():
    items = [(0x3F, 0, 1), (0x25, 0, 1), (0x40, 0, 1)]          # UNL, LAD 5, TAD 0
    items += [(c, int(i == 2), 0) for i, c in enumerate(b"HI\n")]
    items += [(0x5F, 0, 1)]                                       # UNT
    lis, ann = gpib_run(items)
    want = [(v, bool(e), bool(a)) for v, e, a in items]
    sig = [a for a in ann if a.strip()]
    ok = lis.got == want and not lis.bad and all(w in sig for w in ("Unlisten", "Listen 5", "Talk 0", "H", "I", "[LF]", "EOI")) \
        and not any("nknown" in a for a in sig)
    # negative control: DAV released without waiting for NDAC (handshake violated)
    lis2, _ = gpib_run(items, patch=lambda src: src.replace("wait 1 pin 1     side 0", "nop              side 0 [1]"))
    neg = bool(lis2.bad)
    return bool(ok and neg), (f"listener got {[(hex(v), 'EOI' if e else '', 'ATN' if a else '') for v, e, a in lis.got]}, "
                              f"violations {lis.bad[:2]}; sigrok {sig[:20]}; "
                              f"no-NDAC-wait mutant flagged {neg}")


# ------------------------------------------------------------------ SDI-12 (#9) --
# Independent decoder written from SDI-12 v1.4 (sections 4.2, 7.0, 7.1):
# negative logic, 1200 baud 7E1, break = spacing (high) >= 12 ms, then
# marking (low) >= 8.33 ms before the first character.
def sdi12_decode(trace, sample_s):
    bit = (1 / 1200) / sample_s
    v = [x & 1 for x in trace]
    out, errs = [], []
    i, n = 0, len(v)
    while i < n:
        if not v[i]:
            i += 1
            continue
        j = i
        while j < n and v[j]:
            j += 1
        if (j - i) * sample_s >= 12e-3:                           # break
            k = j
            while k < n and not v[k]:
                k += 1
            if (k - j) * sample_s < 8.33e-3:
                errs.append("marking after break < 8.33 ms")
            out.append("<break>")
            i = k
            continue
        # a character: i = start bit edge (spacing = high = logic 0)
        bits = [1 - v[min(n - 1, int(i + (m + 0.5) * bit))] for m in range(10)]
        if bits[0] != 0:
            errs.append("bad start")
        data = bits[1:8]
        c = sum(b << m for m, b in enumerate(data))
        if (sum(data) + bits[8]) & 1:
            errs.append(f"parity error on {chr(c)!r}")
        if bits[9] != 1:
            errs.append("bad stop")
        out.append(chr(c))
        i = int(i + 9.5 * bit)
        while i < n and v[i]:
            i += 1
    return out, errs


def sdi12_run(cmds, patch=None):
    b = Bench()
    b.load(0, H("sdi12_tx.pga"), patch=patch)
    words = []
    for cmd in cmds:
        words += [(ord(c) << 1) | (k == 0) for k, c in enumerate(cmd)]
    b.push(0, *words)
    b.run(len(cmds) * 70 * 1000 * US, record=["uo0"], every=60)
    return sdi12_decode(b.trace, 1e-6)


@case
def sdi12():
    cmds = ["?!", "0I!", "0M!"]
    out, errs = sdi12_run(cmds)
    want = [x for c in cmds for x in ["<break>"] + list(c)]
    ok = out == want and not errs
    out2, errs2 = sdi12_run(cmds[:1], patch=lambda src: src.replace("mov pins, !crc", "mov pins, crc "))
    neg = any("parity" in e for e in errs2)                          # negative control: odd parity
    return bool(ok and neg), f"decoded {''.join(out)!r}, errors {errs[:3]}; odd-parity mutant flagged {neg}"


def main(argv):
    sel = [c for c in CASES if not argv or c.__name__ in argv]
    fails = 0
    for c in sel:
        try:
            ok, msg = c()
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            ok, msg = False, repr(e)
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'} {c.__name__:12s} {msg}")
    print(f"{len(sel) - fails}/{len(sel)} held-out protocols pass")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
