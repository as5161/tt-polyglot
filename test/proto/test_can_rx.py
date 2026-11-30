"""CAN 2.0A receiver (programs/can_rx.pga) against the CAN transmitter on a shared bus.

Two cores of the cycle-accurate Polyglot model (tools/polyglot/sim.py) act as
two CAN nodes. Default wiring: one open-drain wired-AND bus; core 0 runs
can_tx.pga on uio7, core 1 runs can_rx.pga on uio6, and both pins see the bus
level (a logic-level bus with one pull-up). Transceiver wiring (check
8): each node has a separate TXD output and RXD input, the bus is the AND of
the TXD pins, and RXD is the bus level delayed by the transceiver loop delay.
Nothing else drives the bus, so the ACK the transmitter sees can only come from
the receiver.

Checks:
  0. static: every path from a header-kernel entry through the header exits
     and the header->data handoff to the next kernel entry is 12 ticks.
  1. five data frames (DLC 0..8, all-0 / all-1 payloads that force heavy
     stuffing): the RX FIFO holds the exact ID, RTR, DLC, data and CRC; the
     receiver flags "frame OK" (4); the transmitter flags "ACKed" (1); an
     independent RTR-aware bus decoder (decode_bus) agrees and sees a dominant
     ACK slot.
  2. remote frames (RTR = 1, DLC 0, 4, 8, 15: no data field) and data frames
     with DLC 9 and 15 (8 data bytes): same checks.
  3. clock recovery: the frames with the sender 0.55 % fast and 0.47 % slow
     all decode (the DPLL re-syncs on falling edges).
  4. the DPLL matters: with it disabled the same frames fail at nominal clock.
  5. CRC error: one data bit corrupted on the receiver's input -> flag 5, no
     ACK (the transmitter flags NACK); the next frame is received normally.
  6. stuff error: a third node holds the bus dominant for 8 bits mid-frame ->
     flag 6; the receiver recovers for the next frame.
  7. program mutants are caught: no DPLL, no de-stuffing, no ACK, CRC check
     skipped, header bit timing wrong, header read in one run (RTR ignored and
     DLC not clamped), remote-frame and DLC>8 lengths off.
  8. transceiver wiring (separate TXD/RXD pins, loop delay 0 and 250 ns):
     frames decode and are ACKed; a third node wins arbitration, the
     transmitter flags arbitration lost and the receiver receives the winner;
     a receiver left on single-pin wiring puts no ACK on the bus.

    python3 test/proto/test_can_rx.py

SPDX-License-Identifier: Apache-2.0
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))
sys.path.insert(0, HERE)

import test_can as can  # noqa: E402  (reference CRC-15)
from polyglot.asm import assemble  # noqa: E402
from polyglot.run import Bus, load  # noqa: E402
from polyglot.sim import Cluster  # noqa: E402

BIT = 120                      # cycles per bit at 500 kbit/s and 60 MHz
PROG = os.path.join(HERE, "..", "..", "programs")
RX_SRC = open(os.path.join(PROG, "can_rx.pga")).read()
TX_SRC = open(os.path.join(PROG, "can_tx.pga")).read()

# wired-AND (default) pin wiring: (TXD, RXD) per node
WIRED = dict(tx=(7, 7), rx=(6, 6))
# transceiver wiring used in check 8
XCVR = dict(tx=(7, 5), rx=(4, 6))

# frames: (id, data) for data frames with DLC = len(data), or
# (id, data, rtr, dlc) in general (remote frames have data == [])
FRAMES = [(0x123, [0x00, 0xFF]), (0x7FF, [0xFF] * 8), (0x000, [0x00] * 8),
          (0x456, [0xA5, 0x5A, 0x3C]), (0x2A5, [])]
NEW_FRAMES = [(0x321, [], 1, 0), (0x7FF, [], 1, 4), (0x000, [], 1, 8), (0x555, [], 1, 15),
              (0x0F0, [1, 2, 3, 4, 5, 6, 7, 8], 0, 9), (0x7F0, [0xFF] * 8, 0, 15)]


def norm(f):
    """(id, data[, rtr, dlc]) -> (id, data, rtr, dlc)."""
    return f if len(f) == 4 else (f[0], f[1], 0, len(f[1]))


def frame_bits(f):
    """Unstuffed bits after SOF up to the end of the data field."""
    arb_id, data, rtr, dlc = norm(f)
    bits = [(arb_id >> i) & 1 for i in range(10, -1, -1)] + [rtr, 0, 0]
    bits += [(dlc >> i) & 1 for i in range(3, -1, -1)]
    for b in data:
        bits += [(b >> i) & 1 for i in range(7, -1, -1)]
    return bits


def tx_words(f):
    """can_tx.pga FIFO words: (bit count - 1), then the bits MSB-first, 16 per word."""
    bits = frame_bits(f)
    words = [len(bits) - 1]
    for i in range(0, len(bits), 16):
        chunk = bits[i:i + 16] + [0] * (16 - len(bits[i:i + 16]))
        words.append(sum(b << (15 - k) for k, b in enumerate(chunk)))
    return words


def frame_crc(f):
    return can.crc15_can([0] + frame_bits(f))


def wire(src, txd, rxd):
    """Re-point a program's TXD/RXD .defines (one-line edits each)."""
    out = []
    for line in src.splitlines():
        if line.startswith(".define TXD "):
            line = f".define TXD uio{txd}"
        elif line.startswith(".define RXD "):
            line = f".define RXD uio{rxd}"
        out.append(line)
    return "\n".join(out) + "\n"


def stuffed_waveform(f):
    """Reference transmitter: the bus bits of a frame from SOF to the end of
    EOF with the ACK slot left recessive (1 bit per entry)."""
    bits = [0] + frame_bits(f)
    crc = can.crc15_can(bits)
    bits += [(crc >> (14 - k)) & 1 for k in range(15)]
    out, run_v, run_n = [], None, 0
    for b in bits:
        out.append(b)
        run_n = run_n + 1 if b == run_v else 1
        run_v = b
        if run_n == 5:
            out.append(1 - b)
            run_v, run_n = 1 - b, 1
    return out + [1] * 10


def run(frames, rx_src=RX_SRC, tx_div=(5, 0), corrupt=None, jam=None, wiring=WIRED,
        loop_delay=0, inject=None, rx_prog_pins=None):
    """Send `frames` from core 0 (can_tx) and receive them on core 1 (can_rx).

    corrupt = (frame index, cycle offset after SOF): invert the receiver's
              input for one bit time starting there.
    jam     = (frame index, cycle offset after SOF): a third node drives the
              bus dominant for 8 bit times starting there.
    wiring  = dict(tx=(TXD, RXD), rx=(TXD, RXD)): the board wiring per node
              (the bus is the AND of the TXD pins; RXD pins read the bus).
              Programs get the same pins unless rx_prog_pins overrides the
              receiver's (TXD, RXD) .defines (to model a misconfigured node).
    loop_delay: cycles from the bus to every node's RXD input (transceiver).
    inject  = (frame index, frame): a third node starts this frame in the same
              cycle as the transmitter's SOF (bitwise arbitration).
    Returns [(rx_words, flags, bus_trace)] per frame.
    """
    m = Cluster(aw=8)
    bus = Bus(m)
    (ttx, trx), (rtx, rrx) = wiring["tx"], wiring["rx"]
    tx = assemble(wire(TX_SRC, ttx, trx), "can_tx")
    tx.cfg["clkdiv"], tx.cfg["clkfrac"] = tx_div
    rx = assemble(wire(rx_src, *(rx_prog_pins or (rtx, rrx))), "can_rx")
    load(bus, tx, 0, 0)
    load(bus, rx, 1, 0)
    rxd_mask = (1 << trx) | (1 << rrx)
    bus.pins = rxd_mask
    bus.cyc(1, 0, 0xA0, 3 | (3 << 4) | (3 << 8))
    hist = [1] * (loop_delay + 1)      # bus level history for the RXD delay
    for _ in range(15 * BIT):          # bus idle before the first frame
        bus.cyc()
    out = []
    for i, f in enumerate(frames):
        _, data, rtr, dlc = norm(f)
        q = tx_words(f)
        wave = stuffed_waveform(inject[1]) if inject and inject[0] == i else None
        words, trace = [], []
        bus.cyc(1, 0, 0xA2, 0)         # clear flags
        sof = None
        for t in range((19 + 8 * len(data) + 45) * BIT):
            low = any(((m.poe >> p) & 1) and not ((m.pout >> p) & 1) for p in (ttx, rtx))
            if jam and jam[0] == i and sof is not None and 0 <= t - sof - jam[1] < 8 * BIT:
                low = True
            if wave is not None and sof is not None and (t - sof) // BIT < len(wave):
                low = low or wave[(t - sof) // BIT] == 0
            lvl = 0 if low else 1
            if sof is None and lvl == 0:
                sof = t                 # an injector starts driving from the next cycle
            hist = hist[1:] + [lvl]
            seen = hist[0]              # level at the RXD pins (after loop_delay)
            rx_lvl = seen
            if corrupt and corrupt[0] == i and sof is not None and 0 <= t - sof - corrupt[1] < BIT:
                rx_lvl ^= 1
            trace.append(lvl)
            bus.pins = (seen << trx) | (rx_lvl << rrx)
            if q and not m.cores[0].tx.full:
                bus.cyc(1, 0, 0x80 + 5, q.pop(0))
            elif not m.cores[1].rx.empty:
                words.append(bus.cyc(0, 1, 0x80 + 8 + 5) & 0xFFFF)
            else:
                bus.cyc()
        out.append((words, bus.cyc(0, 1, 0xA2) & 0xFF, trace))
    return out


def parse(words):
    """RX FIFO words -> (id, rtr, dlc, data, crc) or None (see can_rx.pga header)."""
    if len(words) < 3:
        return None
    arb_id, rtr = words[0] >> 3, (words[0] >> 2) & 1
    dlc = words[1] >> 10
    n = 0 if rtr else min(dlc, 8)
    nbits = 19 + 8 * n
    full, tail = nbits // 14, nbits % 14
    if words[0] >> 14 or len(words) != 1 + full + 1:
        return None
    bits = []
    for w in words[1:1 + full]:
        bits += [(w >> (13 - k)) & 1 for k in range(14)]
    bits += [(words[-1] >> (tail - 1 - k)) & 1 for k in range(tail)]
    data = [sum(bits[4 + 8 * j + k] << (7 - k) for k in range(8)) for j in range(n)]
    crc = sum(bits[4 + 8 * n + k] << (14 - k) for k in range(15))
    return arb_id, rtr, dlc, data, crc


def decode_bus(samples):
    """Independent RTR-aware CAN 2.0A bus decoder (exactly BIT cycles per bit).
    Returns dict(id, rtr, dlc, data, crc, crc_ok, ack_slot) or raises."""
    t0 = next(i for i, v in enumerate(samples) if v == 0)
    idx = t0 + BIT // 2
    unstuffed, run_v, run_n, need = [], None, 0, None
    while need is None or len(unstuffed) < need:
        b = samples[idx]
        idx += BIT
        if run_n == 5:
            assert b != run_v, f"stuff error at bit {len(unstuffed)}"
            run_v, run_n = b, 1
            continue
        unstuffed.append(b)
        run_n = run_n + 1 if b == run_v else 1
        run_v = b
        if len(unstuffed) == 19:
            rtr = unstuffed[12]
            dlc = sum(unstuffed[15 + k] << (3 - k) for k in range(4))
            n = 0 if rtr else min(dlc, 8)
            need = 19 + 8 * n + 15
    if run_n == 5:
        assert samples[idx] != run_v, "missing trailing CRC stuff bit"
        idx += BIT
    tail = [samples[idx + k * BIT] for k in range(10)]   # CRC delim, ACK, ACK delim, EOF
    assert tail[0] == 1 and tail[2] == 1 and tail[3:] == [1] * 7, f"bad trailer {tail}"
    data = [sum(unstuffed[19 + 8 * j + k] << (7 - k) for k in range(8)) for j in range(n)]
    crc = sum(unstuffed[19 + 8 * n + k] << (14 - k) for k in range(15))
    return dict(id=sum(unstuffed[1 + k] << (10 - k) for k in range(11)), rtr=rtr, dlc=dlc,
                data=data, crc=crc, crc_ok=crc == can.crc15_can(unstuffed[:19 + 8 * n]),
                ack_slot=tail[1])


def kernel_paths(src):
    """Static tick count of every control path from a header-kernel entry
    (hl0/hl1) to the next kernel entry (hl0, hl1, dl0, dl1) through the header
    exits; `--check-timing` only sees loops, not these handoff paths."""
    p = assemble(src, "can_rx")
    ends = {p.labels[k] for k in ("hl0", "hl1", "dl0", "dl1")}
    found = set()

    def walk(pc, acc, depth):
        w = p.words[pc]
        a, ticks = w & 0x7FF, 1 + ((w >> 11) & 31)
        succ = [pc + 1]
        if (w >> 20) & 15 == 0:
            succ = [a & 127] if (a >> 7) & 15 == 0 else [a & 127, pc + 1]
        for nxt in succ:
            if nxt == p.labels["serr"]:
                continue
            if nxt in ends:
                found.add(acc + ticks)
            elif depth < 24:
                walk(nxt, acc + ticks, depth + 1)

    for k in ("hl0", "hl1"):
        walk(p.labels[k], 0, 0)
    return found


def frame_ok(res, frame, bus_check=True, tx_flag=1):
    words, flags, trace = res
    arb_id, data, rtr, dlc = norm(frame)
    want = (arb_id, rtr, dlc, data, frame_crc(frame))
    got = parse(words)
    if got != want:
        return False, f"rx={got} want={want}"
    if bus_check:   # the reference bus decoder assumes exactly BIT cycles per bit
        try:
            d = decode_bus(trace)
        except AssertionError as e:
            return False, f"bus decode: {e}"
        if (d["id"], d["rtr"], d["dlc"], d["data"], d["crc"], d["crc_ok"], d["ack_slot"]) != want + (True, 0):
            return False, f"bus decode {d}"
    if not (flags & (1 << 4)) or not (flags & (1 << tx_flag)) or flags & ((1 << 5) | (1 << 6)):
        return False, f"flags={flags:#04x}"
    return True, ""


def score(res, frames, bus_check=True):
    return sum(frame_ok(r, f, bus_check)[0] for r, f in zip(res, frames))


MUT_FRAMES = FRAMES[:3] + [NEW_FRAMES[1], NEW_FRAMES[5]]


def behaves(src):
    """Short behavioural check used for the mutants: three nominal data frames
    (stuffing in the header and the data), a remote frame with DLC 4 and a data
    frame with DLC 15 decode, and a corrupted frame is rejected with the
    CRC-error flag and no ACK."""
    if score(run(MUT_FRAMES, rx_src=src), MUT_FRAMES) != len(MUT_FRAMES):
        return False
    _, flags, trace = run([(0x456, [0xA5, 0x5A, 0x3C])], rx_src=src, corrupt=(0, 25 * BIT + BIT // 4))[0]
    return bool(flags & (1 << 5)) and not flags & (1 << 4) and decode_bus(trace)["ack_slot"] == 1


def main():
    fails = 0

    def check(name, ok, detail=""):
        nonlocal fails
        print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))
        fails += 0 if ok else 1

    def label(f):
        arb_id, data, rtr, dlc = norm(f)
        return f"{'remote' if rtr else 'data'} id={arb_id:#05x} dlc={dlc}" + ("" if rtr else f" ({len(data)} bytes)")

    # 0. static: every header bit, including the exits and the handoff, is 12 ticks
    ticks = kernel_paths(RX_SRC)
    check("header kernel + handoff paths are exactly 12 ticks", ticks == {12}, f"ticks={sorted(ticks)}")

    # 1. nominal clock: 5 data frames, DLC 0..8, heavy stuffing
    res = run(FRAMES)
    for r, f in zip(res, FRAMES):
        ok, why = frame_ok(r, f)
        check(f"receive {label(f)} + CRC + ACK", ok, why)

    # 2. remote frames and DLC 9..15 data frames
    res = run(NEW_FRAMES)
    for r, f in zip(res, NEW_FRAMES):
        ok, why = frame_ok(r, f)
        check(f"receive {label(f)} + CRC + ACK", ok, why)

    # 3. clock recovery: sender 0.55 % fast, then 0.47 % slow
    allf = FRAMES + NEW_FRAMES
    for div, lab in (((4, 249), "-0.55 %"), ((5, 6), "+0.47 %")):
        n = score(run(allf, tx_div=div), allf, bus_check=False)   # RX FIFO + both nodes' flags
        check(f"DPLL lock with the sender {lab} off nominal", n == len(allf), f"{n}/{len(allf)} frames")

    # 4. the DPLL is doing the work
    no_dpll = RX_SRC.replace("\n.dpll falling\n", "\n.dpll off\n")
    n = score(run(FRAMES, rx_src=no_dpll), FRAMES)
    check("without the DPLL the same frames fail", n <= 2, f"{n}/5 frames decoded")

    # 5. CRC error on the receiver's input, then recovery
    two = [(0x456, [0xA5, 0x5A, 0x3C]), (0x123, [0x00, 0xFF])]
    res = run(two, corrupt=(0, 25 * BIT + BIT // 4))
    _, flags0, trace0 = res[0]
    ack0 = decode_bus(trace0)["ack_slot"]
    check("corrupted bit -> CRC error flag, no ACK",
          bool(flags0 & (1 << 5)) and not flags0 & (1 << 4) and ack0 == 1 and bool(flags0 & (1 << 2)),
          f"flags={flags0:#04x} ack_slot={ack0}")
    ok, why = frame_ok(res[1], two[1])
    check("receiver recovers after a CRC error", ok, why)

    # 6. stuff error (a node holds the bus dominant), then recovery
    res = run(two, jam=(0, 22 * BIT))
    check("6+ dominant bits -> stuff error flag", bool(res[0][1] & (1 << 6)), f"flags={res[0][1]:#04x}")
    ok, why = frame_ok(res[1], two[1])
    check("receiver recovers after a stuff error", ok, why)

    # 7. mutants of the program must fail the behavioural test
    mutants = {
        "DPLL off": [("\n.dpll falling\n", "\n.dpll off\n")],
        "no de-stuffing (stuff bit kept as data)": [("    jmp !y hl0_st                ; t1  1 after five 0s: stuff bit\n",
                                                    "    nop                          ; t1  (mutant)\n")],
        "no ACK": [("    set pins, 0     [11]         ; d6..17", "    set pins, 1     [11]         ; d6..17")],
        "CRC check skipped": [("    jmp !x ack                   ; d1", "    jmp ack                      ; d1")],
        "header bit timing 6 ticks long": [("hl0_d:\n    in pins, 1                   ; t2  data 0 (feeds CRC)\n    jmp x-- hl0_pad              ; t3\n",
                                       "hl0_d:\n    nop             [6]          ; mutant: shift the sample late\n    in pins, 1\n    jmp x-- hl0_pad\n")],
        # the naive receiver: all 18 header bits in one run, X = 8 * DLC + 14
        "header in one run (RTR ignored, DLC 9..15 not clamped)": [
            ("    mov osr, x                   ; E+5", "    out null, 16                 ; E+5 (mutant: OSR empty)"),
            ("    set x, 11                    ; E+7", "    set x, 17                    ; E+7 (mutant)")],
        "remote frame read one bit too long": [("    set x, 20                    ; E+3", "    set x, 21                    ; E+3")],
        "DLC 9..15 read as 9 bytes": [("    set xh, 81                   ; E+4", "    set xh, 89                   ; E+4")],
        "DLC3 exit enters the wrong kernel state": [("    out x, 8                     ; t6  X = 20 (after RTR) or 81 (after DLC3)\n    jmp dl1 ",
                                                     "    out x, 8                     ; t6  (mutant)\n    jmp dl0 ")],
    }
    caught = 0
    for name, edits in mutants.items():
        src = RX_SRC
        for old, new in edits:
            assert src.count(old) == 1, f"mutant anchor not found: {name}"
            src = src.replace(old, new)
        if not behaves(src):
            caught += 1
        else:
            print(f"  mutant survived: {name}")
    check("program mutants caught", caught == len(mutants), f"{caught}/{len(mutants)}")

    # 8. transceiver wiring: separate TXD / RXD pins, bus = AND(TXD), RXD = bus delayed
    xf = [FRAMES[0], FRAMES[1], NEW_FRAMES[1], NEW_FRAMES[5]]
    for delay in (0, 15):
        res = run(xf, wiring=XCVR, loop_delay=delay)
        n = sum(frame_ok(r, f)[0] for r, f in zip(res, xf))
        why = "; ".join(frame_ok(r, f)[1] for r, f in zip(res, xf) if not frame_ok(r, f)[0])
        check(f"transceiver wiring (TX TXD=uio7 RXD=uio5, RX TXD=uio4 RXD=uio6), "
              f"loop delay {delay} cycles: frames decoded + ACKed", n == len(xf), f"{n}/{len(xf)} {why}")
    winner = (0x100, [0x42], 0, 1)
    res = run([(0x123, [0xDE, 0xAD]), (0x2A5, [0x42])], wiring=XCVR, loop_delay=15, inject=(0, winner))
    words0, flags0, trace0 = res[0]
    ok_win = parse(words0) == (0x100, 0, 1, [0x42], frame_crc(winner)) and bool(flags0 & (1 << 4))
    ok_lost = bool(flags0 & (1 << 3)) and not flags0 & (1 << 1)
    check("transceiver wiring: TX loses arbitration to ID 0x100 (flag 3), RX receives + ACKs the winner",
          ok_win and ok_lost and decode_bus(trace0)["ack_slot"] == 0,
          f"flags={flags0:#04x} rx={parse(words0)}")
    ok, why = frame_ok(res[1], (0x2A5, [0x42]))
    check("transceiver wiring: TX recovers after losing arbitration", ok, why)
    # negative control: the receiver left on single-pin wiring drives its ACK
    # into its own RXD pin, so no ACK reaches the bus and the sender sees NACK
    _, flags, trace = run([FRAMES[0]], wiring=XCVR, rx_prog_pins=(6, 6))[0]
    check("transceiver board with RX still on single-pin wiring: no ACK on the bus (TX NACK)",
          bool(flags & (1 << 2)) and bool(flags & (1 << 4)) and decode_bus(trace)["ack_slot"] == 1,
          f"flags={flags:#04x}")

    print("can_rx:", "all passed" if not fails else f"{fails} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
