"""Protocol cases, part 4: extra scenarios added to existing cases.

Each function here wraps a case already registered by cases*.py: the case
passes only if its original check *and* the extra scenarios pass.  The
scenarios exercise paths a clean transfer never reaches (a line that starts
in the wrong state, framing errors, BREAKs, recovery afterwards); they were
written after reading which program mutants survived the plain checks.

SPDX-License-Identifier: Apache-2.0
"""
from cases import *  # noqa: F401,F403
from cases_b import *  # noqa: F401,F403
from cases_c import *  # noqa: F401,F403

import runner


def extend(name, extra):
    """Make case `name` also require extra(patch) -> (ok, detail)."""
    c = next(x for x in runner.CASES if x["name"] == name)
    base = c["fn"]

    def fn(patch):
        ok, msg = base(patch)
        if not ok:
            return ok, msg
        ok2, msg2 = extra(patch)
        return ok2, msg + "; " + msg2
    fn.wrapped = getattr(base, "wrapped", False)
    c["fn"] = fn


# ------------------------------------------------------------------ UART receivers --
def uart_rx_errors(prog, pin, div, ferr_flag, parity=None):
    """The line starts low (not a start bit), then: three good bytes, a BREAK
    (low for 20 bits: one all-zero character with a low stop bit), idle, two
    more bytes.  The receiver must ignore the initial low, push the BREAK as
    one 0x00 with the framing-error flag, wait for idle, and receive the rest."""
    bit = 8 * div
    a, b2 = [0x55, 0x00, 0xFF], [0xA5, 0x3C]
    ev = [(0, 0), (3 * bit, 1)]                       # starts low, idle at 3 bits
    e1, t = uart_wave(a, bit, 6 * bit, parity=parity)
    ev += e1
    t += 2 * bit
    ev += [(t, 0), (t + 20 * bit, 1)]                 # BREAK
    e2, t = uart_wave(b2, bit, t + 24 * bit, parity=parity)
    ev += e2

    def fn(patch):
        b = Bench(stim=Steps([(t0, {pin_n(pin): lv}) for t0, lv in ev], {pin_n(pin): 0}))
        b.load(0, prog, patch=patch)
        b.run(t + 4 * bit)
        got = [w & 0xFF for w in b.rx[0]]
        want = a + [0x00] + b2
        fl = (b.flags >> ferr_flag) & 1
        return got == want and fl == 1, f"start-low + BREAK + recovery: {hexs(got)} ferr flag {fl}"
    return fn


extend("uart_rx", uart_rx_errors(P + "uart_rx.pga", "ui0", 65, 0))
extend("modbus_rx", uart_rx_errors(P + "modbus_rx.pga", "ui0", 65, 0))
extend("midi_rx", uart_rx_errors(P + "midi_rx.pga", "ui1", 240, 1))
extend("uart_rx_parity", uart_rx_errors(P + "uart_rx_parity.pga", "ui0", 65, 0, parity="even"))


# ------------------------------------------------------------------ a line that starts active --
class _Held(Bench):
    """A bench whose input pin `pin` is forced to `level` for the first
    `until` cycles (a line that is busy when the program starts)."""
    hold = None

    def _pins(self, ext=None):
        v = Bench._pins(self, ext)
        if self.hold and self.t < self.hold[2]:
            p, lv, _ = self.hold
            v = (v & ~(1 << p)) | (lv << p)
        return v

    def _idle(self, ext, end):
        if self.hold and self.t < self.hold[2]:
            end = min(end, self.hold[2])
        return Bench._idle(self, ext, end)


def held_start(name, pin, level, cycles):
    """Rerun case `name` with its input held at `level` (the line's active
    state) for the first `cycles`, before any real traffic: the program
    must wait for the idle level first and then decode exactly as before."""
    import cases as m1
    import cases_b as m2
    import cases_c as m3
    base = next(x for x in runner.CASES if x["name"] == name)["fn"]

    class H(_Held):
        hold = (pin_n(pin), level, cycles)

    def fn(patch):
        saved = [(m, m.Bench) for m in (m1, m2, m3)]
        try:
            for m, _ in saved:
                m.Bench = H
            ok, msg = base(patch)
        finally:
            for m, b in saved:
                m.Bench = b
        return ok, f"line held {'high' if level else 'low'} for {cycles} cycles first: {'ok' if ok else msg}"
    return fn


for _n, _pin, _lv, _cyc in [("ir_nec_rx", "ui0", 0, 60000),      # NEC traffic starts at 2 ms
                            ("ir_sirc_rx", "ui0", 0, 90000),     # SIRC at 3 ms
                            ("irda_sir_rx", "ui0", 0, 600),      # first pulse at ~1200 cycles
                            ("lin_rx", "ui0", 0, 1000)]:         # BREAK starts after ~2500 cycles
    extend(_n, held_start(_n, _pin, _lv, _cyc))


# ------------------------------------------------------------------ UART TX with CTS: strict framing --
def _cts_strict(patch):
    data = list(b"\x00\xffCTS")
    b = Bench(stim=Steps([], {pin_n("ui0"): 0}))
    b.load(0, P + "uart_tx_cts.pga", patch=patch)
    b.push(0, *data)
    b.run(520 * 10 * len(data) + 3000, record=["uo0"])
    got, err = uart_strict(b.trace, 520)
    return got == data and not err, f"strict 8N1 framing {hexs(got)} errors {err[:2]}"


extend("uart_tx_cts", _cts_strict)


# ------------------------------------------------------------------ NES pad: two polls in one run --
def _nes_twice(patch):
    pads = [[1, 0, 0, 1, 0, 0, 0, 1], [0, 1, 1, 0, 1, 0, 1, 0]]
    dev = CD4021(pads[0])
    holder = {}

    def stim(t):
        b = holder.get("b")
        return {} if b is None else {2: dev.step((b.m.pout >> 0) & 1, (b.m.pout >> 1) & 1)}
    b = Bench(nets=[("uio2",)], stim=stim)
    holder["b"] = b
    b.load(0, P + "nes_gamepad.pga", patch=patch)
    b.push(0, 1)
    b.run(180 * 30)
    dev.p = pads[1]
    b.push(0, 1)
    b.run(180 * 30)
    got = [w & 0xFF for w in b.rx[0]]
    want = [sum((0 if x else 1) << (7 - i) for i, x in enumerate(p)) for p in pads]
    return got == want, f"two polls in one run {hexs(got)} (want {hexs(want)})"


extend("nes_gamepad", _nes_twice)


# ------------------------------------------------------------------ 1553 BC: no response, exact parity --
def _bc_errors(patch):
    """The controller against a terminal that answers late, with bad parity, or 18 us after the command."""
    from test_mil1553 import encode, steps
    res = []
    end_cmd = 20 * 60                             # the command takes 20 us, its parity bit ends with it
    for at, words, bad, want, err in [(9.0, [(1, 0x0800), (0, 0x1357), (0, 0x8001)], None, [0x0800, 0x1357, 0x8001, 3], 0),
                                      (3.0, [(1, 0x0800)], None, [0x0800, 1], 0),
                                      (3.0, [(1, 0x0800), (0, 0x1357)], 1, [0x0800, 1], 8),
                                      (3.0, [(1, 0x0800)], 0, [0], 8),
                                      (18.0, [(1, 0x0800)], None, [0], 0)]:
        b = Bench()
        t0 = {}

        def stim(t, b=b, t0=t0, words=words, bad=bad, at=at):
            if "s" not in t0:
                if (b.m.pout >> 10) & 1:          # the command begins
                    ev, _ = steps(encode(words, bad), t + end_cmd + int(at * 60), 17)
                    t0["s"] = Steps(ev, {17: 0})
                return {17: 0}
            return t0["s"](t)
        b.stim = stim
        b.load(0, P + "mil1553_bc.pga", patch=patch)
        b.push(0, 0, 0x0C22)
        b.run(60 * 115)
        res.append([w & 0xFFFF for w in b.rx[0]] == want and b.flags & 8 == err)
    return all(res), f"answers after 9 us, 3 us, with bad data parity, with bad status parity, too late: {res}"


extend("mil1553_bc", _bc_errors)


def _rc5_held(patch):
    """RC-5: the line is low (a burst) when the receiver starts.  Checked on
    the FIFO only: sigrok would decode the initial low as part of a frame."""
    frames = [(0, 5, 53), (1, 0x1F, 0x0C), (0, 0, 0x45)]
    ev = [(0, 0)] + rc5_envelope(frames)[1:]                  # low from t = 0 to 2 ms
    stim = Steps([(int(t0 * 60), {pin_n("ui0"): lv}) for t0, lv in ev])
    b = Bench(stim=stim)
    b.load(0, P + "ir_rc5_rx.pga", patch=patch)
    b.run(int(ev[-1][0] * 60) + 60000)
    got = [w & 0x1FFF for w in b.rx[0]]
    want = [(0 if c & 0x40 else 1) << 12 | tg << 11 | ad << 6 | (c & 0x3F) for tg, ad, c in frames]
    return got == want, f"line low for 2 ms first: {hexs(got)}"


extend("ir_rc5_rx", _rc5_held)


# ------------------------------------------------------------------ PWM: exact timing, idle low --
def _pwm_exact(patch):
    """Low before any value is pushed; then period 3 * (P + 2) and high time
    3 * D + 2 ticks exactly (clkdiv 1), through a duty change."""
    b = Bench()
    b.load(0, P + "pwm_out.pga", patch=patch)
    b.run(300, record=["uo3"])
    pre = set(x & 1 for x in b.trace)
    b.push(0, 99, 24)
    b.run(3000, record=["uo3"])
    b.push(0, 74)
    b.run(3000, record=["uo3"])
    v = [x & 1 for x in b.trace]
    r = [i for i in range(1, len(v)) if v[i] and not v[i - 1]]
    f = [i for i in range(1, len(v)) if not v[i] and v[i - 1]]
    hi = [y - x for x, y in zip(r, [z for z in f if z > r[0]])]
    per = [y - x for x, y in zip(r, r[1:])]
    want_hi = {3 * 24 + 2, 3 * 74 + 2}
    ok = pre == {0} and set(hi) == want_hi and hi[:3] == [74] * 3 and hi[-3:] == [224] * 3 and \
        per.count(303) >= len(per) - 1
    return ok, f"idle low {pre == {0}}, high {sorted(set(hi))} ticks, period {max(set(per), key=per.count)} ticks"


extend("pwm_out", _pwm_exact)


# ------------------------------------------------------------------ no device answers --
def _i2c_no_target(patch):
    b = Bench(nets=[("uio4",), ("uio5",)])     # pull-ups only: nobody ACKs
    b.load(0, P + "i2c_master.pga", patch=patch)
    b.push(0, 0xA120, 0x7FE0)                  # START, 0x84 (addr 0x42 write); read 0xFF + NACK, STOP
    b.run(60000)
    got = [w & 0x1FF for w in b.rx[0]]
    return got == [0x109, 0x1FF], f"no target: RX {hexs(got)} (NACK = bit 0 set)"


extend("i2c_master", _i2c_no_target)


def _ow_no_device(name, push, cycles):
    def fn(patch):
        b = Bench(nets=[("uio6",)])            # pull-up only: no presence pulse
        b.load(0, P + name + ".pga", patch=patch)
        b.push(0, *push)
        b.run(cycles)
        got = [w & 0xFF for w in b.rx[0]]
        want = [1] + [w >> 1 for w in push[1:]]   # no presence; written bits read back
        return got == want, f"no device: RX {hexs(got)}"
    return fn


extend("onewire", _ow_no_device("onewire", [1, 0xCC << 1, 0x44 << 1, 0xFF << 1], 60 * 3000))
extend("onewire_od", _ow_no_device("onewire_od", [1, 0xCC << 1, 0xFF << 1], int(300e-6 * 60e6)))


def _tm_no_chip(patch):
    b = Bench(nets=[("uio0",), ("uio1",)])     # module unplugged: pull-ups only
    b.load(0, P + "tm1637.pga", patch=patch)
    w = [0x40 << 2 | 3, 0xC0 << 2 | 1, 0x06 << 2 | 2]
    b.push(0, *w)
    b.run(int(0.0008 * 60e6))
    acks = [x & 1 for x in b.rx[0]]
    return acks == [1, 1, 1], f"no chip: ACK bits {acks} (1 = not acknowledged)"


extend("tm1637", _tm_no_chip)


# ------------------------------------------------------------------ CAN TX: no form error anywhere --
def _can_strict(patch):
    """Two frames (the second forces stuffing): sigrok must report no form
    error and no NACK anywhere, exactly one ACK and one end of frame per frame."""
    b = Bench(nets=[("uio7", "uio6")])
    b.load(0, P + "can_tx.pga", patch=patch)
    b.load(1, P + "can_rx.pga")
    b.run(15 * 120, record=["uio7"])
    b.push(0, *can_frame_words(0x123, [0x11, 0x22, 0xA5]))
    b.run(16000, record=["uio7"])
    b.push(0, *can_frame_words(0x000, [0x00, 0xFF, 0x00, 0x00]))
    b.run(20000, record=["uio7"])
    d = ann(b, [("CAN", "uio7")], "can:can_rx=CAN:nominal_bitrate=500000", "can")
    bad = [x for x in d if any(k in x.lower() for k in ("invalid", "must be", "error", "nack"))]
    ok = not bad and d.count("ACK slot: ACK") == 2 and d.count("End of frame") == 2
    return ok, f"no form errors {not bad}, ACKs {d.count('ACK slot: ACK')}" + (f" {bad[:2]}" if bad else "")


extend("can_tx", _can_strict)


def _can_fd_strict(patch):
    """CAN FD alone on the bus: no form error, exactly one (NACKed) ACK slot,
    and the program's own no-ACK flag (flag 2) set, never the ACK flag."""
    from test_can_ext_fd import build_canfd_frame, pack_msb16
    arb, fast, _ = build_canfd_frame(0x2A5, list(range(0x10, 0x1C)))
    b = Bench(nets=[("uio7",)])
    b.load(0, P + "can_fd_tx.pga", patch=patch)
    b.run(15 * 120, record=["uio7"])
    b.push(0, len(arb) - 1, len(fast) - 1, *pack_msb16(arb + fast))
    b.run(len(arb) * 120 + len(fast) * 30 + 3000, record=["uio7"])
    d = ann(b, [("CAN", "uio7")], "can:can_rx=CAN:nominal_bitrate=500000:fast_bitrate=2000000", "can")
    bad = [x for x in d if "invalid" in x.lower() or "must be" in x.lower()
           or ("error" in x.lower() and "indicator" not in x)]
    nack = (b.flags >> 2) & 1 and not (b.flags >> 1) & 1
    ok = not bad and d.count("ACK slot: NACK") == 1 and nack
    return ok, f"lone node: NACK slot {d.count('ACK slot: NACK')}, flag 2 {bool(nack)}, form errors {bad[:2]}"


extend("can_fd_tx", _can_fd_strict)


# ------------------------------------------------------------------ S.BUS receiver --
def _sbus_framing(patch):
    """A byte whose stop bits are missing (the inverted line stays high for 6
    more bits), then idle and two good bytes: the receiver must flag it, wait
    for the idle line and receive the rest."""
    bit = 600
    ev, t = uart_wave([0x0F, 0x3C], bit, 1200, parity="even", stop=2, invert=True)
    ev = [e for e in ev if e[0] < t - 2 * bit] + [(t - 2 * bit, 1), (t + 4 * bit, 0)]
    e2, t = uart_wave([0xA5, 0x18], bit, t + 8 * bit, parity="even", stop=2, invert=True)
    b = Bench(stim=Steps([(t0, {pin_n("ui0"): lv}) for t0, lv in ev + e2], {pin_n("ui0"): 0}))
    b.load(0, P + "sbus_rx.pga", patch=patch)
    b.run(t + 4 * bit)
    got = [w & 0xFF for w in b.rx[0]]
    fl = b.flags & 1
    return got == [0x0F, 0x3C, 0xA5, 0x18] and fl == 1, f"missing stop bits, then two good bytes: {hexs(got)}, framing flag {fl}"


extend("sbus_rx", _sbus_framing)
