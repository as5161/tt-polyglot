"""CAN 2.0A receiver (programs/can_rx.pga) against the CAN transmitter on a shared bus.

Two cores of the cycle-accurate Polyglot model (tools/polyglot/sim.py) act as
two CAN nodes on one open-drain wired-AND bus: core 0 runs can_tx.pga on uio7,
core 1 runs can_rx.pga on uio6, and both pins see the bus level (as two chips
behind CAN transceivers would). Nothing else drives the bus, so the ACK the
transmitter sees can only come from the receiver.

Checks:
  1. five frames (DLC 0..8, all-0 / all-1 payloads that force heavy stuffing):
     the RX FIFO holds the exact ID, DLC, data and CRC; the receiver flags
     "frame OK" (4); the transmitter flags "ACKed" (1); an independent bus
     decoder (test_can.decode_can_trace) agrees and sees a dominant ACK slot.
  2. clock recovery: the same frames with the sender 0.55 % fast and 0.47 %
     slow all decode (the DPLL re-syncs on falling edges).
  3. the DPLL matters: with it disabled the same frames fail at nominal clock.
  4. CRC error: one data bit corrupted on the receiver's input -> flag 5, no
     ACK (the transmitter flags NACK); the next frame is received normally.
  5. stuff error: a third node holds the bus dominant for 8 bits mid-frame ->
     flag 6; the receiver recovers for the next frame.
  6. program mutants are caught: no DPLL, no de-stuffing, no ACK, CRC check
     skipped, header bit timing wrong.

    python3 test/proto/test_can_rx.py

SPDX-License-Identifier: Apache-2.0
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))
sys.path.insert(0, HERE)

import test_can as can  # noqa: E402  (reference CRC-15, frame packing, bus decoder)
from polyglot.asm import assemble, load_file  # noqa: E402
from polyglot.run import Bus, load  # noqa: E402
from polyglot.sim import Cluster  # noqa: E402

TX_PIN, RX_PIN = 7, 6
BIT = 120                      # cycles per bit at 500 kbit/s and 60 MHz
PROG = os.path.join(HERE, "..", "..", "programs")
RX_SRC = open(os.path.join(PROG, "can_rx.pga")).read()

FRAMES = [(0x123, [0x00, 0xFF]), (0x7FF, [0xFF] * 8), (0x000, [0x00] * 8),
          (0x456, [0xA5, 0x5A, 0x3C]), (0x2A5, [])]


def run(frames, rx_src=RX_SRC, tx_div=(5, 0), corrupt=None, jam=None):
    """Send `frames` from core 0 (can_tx) and receive them on core 1 (can_rx).

    corrupt = (frame index, cycle offset after SOF): invert the receiver's
              input for one bit time starting there.
    jam     = (frame index, cycle offset after SOF): a third node drives the
              bus dominant for 8 bit times starting there.
    Returns [(rx_words, flags, bus_trace)] per frame.
    """
    m = Cluster(aw=8)
    bus = Bus(m)
    tx = load_file(os.path.join(PROG, "can_tx.pga"))
    tx.cfg["clkdiv"], tx.cfg["clkfrac"] = tx_div
    rx = assemble(rx_src, "can_rx")
    load(bus, tx, 0, 0)
    load(bus, rx, 1, 0)
    bus.pins = (1 << TX_PIN) | (1 << RX_PIN)
    bus.cyc(1, 0, 0xA0, 3 | (3 << 4) | (3 << 8))
    for _ in range(15 * BIT):          # bus idle before the first frame
        bus.cyc()
    out = []
    for i, (arb_id, data) in enumerate(frames):
        q = list(can.pack_can_frame(arb_id, data)[0])
        words, trace = [], []
        bus.cyc(1, 0, 0xA2, 0)         # clear flags
        sof = None
        for t in range((19 + 8 * len(data) + 45) * BIT):
            low = any(((m.poe >> p) & 1) and not ((m.pout >> p) & 1) for p in (TX_PIN, RX_PIN))
            if jam and jam[0] == i and sof is not None and 0 <= t - sof - jam[1] < 8 * BIT:
                low = True
            lvl = 0 if low else 1
            if sof is None and lvl == 0:
                sof = t
            rx_lvl = lvl
            if corrupt and corrupt[0] == i and sof is not None and 0 <= t - sof - corrupt[1] < BIT:
                rx_lvl ^= 1
            trace.append(lvl)
            bus.pins = (lvl << TX_PIN) | (rx_lvl << RX_PIN)
            if q and not m.cores[0].tx.full:
                bus.cyc(1, 0, 0x80 + 5, q.pop(0))
            elif not m.cores[1].rx.empty:
                words.append(bus.cyc(0, 1, 0x80 + 8 + 5) & 0xFFFF)
            else:
                bus.cyc()
        out.append((words, bus.cyc(0, 1, 0xA2) & 0xFF, trace))
    return out


def parse(words):
    """RX FIFO words -> (id, dlc, data, crc) or None."""
    if len(words) < 3:
        return None
    arb_id, dlc = words[0] >> 3, words[1] >> 3
    n = 8 * dlc + 15
    full, tail = n // 14, n % 14
    if dlc > 8 or len(words) != 2 + full + 1:
        return None
    bits = []
    for w in words[2:2 + full]:
        bits += [(w >> (13 - k)) & 1 for k in range(14)]
    bits += [(words[-1] >> (tail - 1 - k)) & 1 for k in range(tail)]
    data = [sum(bits[8 * j + k] << (7 - k) for k in range(8)) for j in range(dlc)]
    crc = sum(bits[8 * dlc + k] << (14 - k) for k in range(15))
    return arb_id, dlc, data, crc


def frame_ok(res, frame, bus_check=True):
    words, flags, trace = res
    arb_id, data = frame
    exp_crc = can.crc15_can([0] + can.pack_can_frame(arb_id, data)[1])
    got = parse(words)
    if got != (arb_id, len(data), data, exp_crc):
        return False, f"rx={got} want={(arb_id, len(data), data, exp_crc)}"
    if bus_check:   # the reference bus decoder assumes exactly BIT cycles per bit
        bid, bdlc, bdata, bcrc, bcrc_ok, _, ack_slot = can.decode_can_trace(trace)
        if (bid, bdata, bcrc, bcrc_ok, ack_slot) != (arb_id, data, exp_crc, True, 0):
            return False, f"bus decode {bid:#x} {bdata} crc_ok={bcrc_ok} ack_slot={ack_slot}"
    if not (flags & (1 << 4)) or not (flags & (1 << 1)) or flags & ((1 << 5) | (1 << 6)):
        return False, f"flags={flags:#04x}"
    return True, ""


def score(res, frames, bus_check=True):
    return sum(frame_ok(r, f, bus_check)[0] for r, f in zip(res, frames))


def behaves(src):
    """Short behavioural check used for the mutants: three nominal frames
    (stuffing in the header and the data) decode, and a corrupted frame is
    rejected with the CRC-error flag and no ACK."""
    if score(run(FRAMES[:3], rx_src=src), FRAMES[:3]) != 3:
        return False
    _, flags, trace = run([(0x456, [0xA5, 0x5A, 0x3C])], rx_src=src, corrupt=(0, 25 * BIT + BIT // 4))[0]
    return bool(flags & (1 << 5)) and not flags & (1 << 4) and can.decode_can_trace(trace)[6] == 1


def main():
    fails = 0

    def check(name, ok, detail=""):
        nonlocal fails
        print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))
        fails += 0 if ok else 1

    # 1. nominal clock: 5 frames, DLC 0..8, heavy stuffing
    res = run(FRAMES)
    for r, f in zip(res, FRAMES):
        ok, why = frame_ok(r, f)
        check(f"receive id={f[0]:#05x} dlc={len(f[1])} + CRC + ACK", ok, why)

    # 2. clock recovery: sender 0.55 % fast, then 0.47 % slow
    for div, label in (((4, 249), "-0.55 %"), ((5, 6), "+0.47 %")):
        n = score(run(FRAMES, tx_div=div), FRAMES, bus_check=False)   # RX FIFO + both nodes' flags
        check(f"DPLL lock with the sender {label} off nominal", n == len(FRAMES), f"{n}/5 frames")

    # 3. the DPLL is doing the work
    no_dpll = RX_SRC.replace("\n.dpll falling\n", "\n.dpll off\n")
    n = score(run(FRAMES, rx_src=no_dpll), FRAMES)
    check("without the DPLL the same frames fail", n <= 2, f"{n}/5 frames decoded")

    # 4. CRC error on the receiver's input, then recovery
    two = [(0x456, [0xA5, 0x5A, 0x3C]), (0x123, [0x00, 0xFF])]
    res = run(two, corrupt=(0, 25 * BIT + BIT // 4))
    _, flags0, trace0 = res[0]
    ack0 = can.decode_can_trace(trace0)[6]
    check("corrupted bit -> CRC error flag, no ACK",
          bool(flags0 & (1 << 5)) and not flags0 & (1 << 4) and ack0 == 1 and bool(flags0 & (1 << 2)),
          f"flags={flags0:#04x} ack_slot={ack0}")
    ok, why = frame_ok(res[1], two[1])
    check("receiver recovers after a CRC error", ok, why)

    # 5. stuff error (a node holds the bus dominant), then recovery
    res = run(two, jam=(0, 22 * BIT))
    check("6+ dominant bits -> stuff error flag", bool(res[0][1] & (1 << 6)), f"flags={res[0][1]:#04x}")
    ok, why = frame_ok(res[1], two[1])
    check("receiver recovers after a stuff error", ok, why)

    # 6. mutants of the program must fail the nominal test
    mutants = {
        "DPLL off": ("\n.dpll falling\n", "\n.dpll off\n"),
        "no de-stuffing (stuff bit kept as data)": ("    jmp !y hl0_st                ; t1  1 after five 0s: stuff bit\n",
                                                   "    nop                          ; t1  (mutant)\n"),
        "no ACK": ("    set pins, 0     [11]         ; d6..17", "    set pins, 1     [11]         ; d6..17"),
        "CRC check skipped": ("    jmp !x ack                   ; d1", "    jmp ack                      ; d1"),
        "header bit timing 6 ticks long": ("hl0_d:\n    in pins, 1                   ; t2  data 0 (feeds CRC)\n    jmp x-- hl0_pad              ; t3\n",
                                      "hl0_d:\n    nop             [6]          ; mutant: shift the sample late\n    in pins, 1\n    jmp x-- hl0_pad\n"),
    }
    caught = 0
    for name, (old, new) in mutants.items():
        assert RX_SRC.count(old) == 1, f"mutant anchor not found: {name}"
        if not behaves(RX_SRC.replace(old, new)):
            caught += 1
        else:
            print(f"  mutant survived: {name}")
    check("program mutants caught", caught == len(mutants), f"{caught}/{len(mutants)}")

    print("can_rx:", "all passed" if not fails else f"{fails} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
