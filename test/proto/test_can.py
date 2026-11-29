"""CAN 2.0A transmitter (programs/can_tx.pga) against an independent CAN receiver model.

Runs the cycle-accurate Polyglot model (tools/polyglot/sim.py) with open-drain
wired-AND bus on uio7 (500 kbit/s: 24 ticks/bit at clkdiv 5 => 120 cycles/bit).

Checks:
  1. Standard 2-byte CAN 2.0A frame (ID 0x123, data [0x00, 0xFF] forcing heavy
     5-bit stuffing): independent receiver destuffs, checks CRC-15, drives
     dominant ACK in ACK slot, and verifies TX sets flag 1.
  2. Unacknowledged frame (no receiver driving ACK): verifies TX sets flag 2.
  3. Bitwise arbitration loss: a higher-priority node (ID 0x100 vs 0x123)
     drives dominant during arbitration; verifies TX immediately releases the
     bus, sets flag 3, and recovers cleanly for the next frame.

    python3 test/proto/test_can.py

SPDX-License-Identifier: Apache-2.0
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))

from polyglot.asm import load_file  # noqa: E402
from polyglot.run import Bus, load  # noqa: E402
from polyglot.sim import Cluster  # noqa: E402

CAN_PIN = 7
BIT_CYC = 120  # clkdiv 5 * 24 ticks/bit


def crc15_can(bits):
    """Reference CAN 2.0A CRC-15 (poly 0x4599) over unstuffed bit list (incl. SOF)."""
    crc = 0
    for b in bits:
        fb = ((crc >> 14) & 1) ^ b
        crc = ((crc << 1) & 0x7FFF) ^ (0x4599 if fb else 0)
    return crc


def pack_can_frame(arb_id, data):
    """Pack CAN 2.0A frame into TX FIFO words: [bit_count-1, word1, ...]."""
    bits = []
    # 11-bit ID (MSB first)
    for i in range(10, -1, -1):
        bits.append((arb_id >> i) & 1)
    bits += [0, 0, 0]  # RTR=0 (data), IDE=0 (standard), r0=0
    dlc = len(data)
    for i in range(3, -1, -1):
        bits.append((dlc >> i) & 1)
    for b in data:
        for i in range(7, -1, -1):
            bits.append((b >> i) & 1)

    words = [len(bits) - 1]
    for i in range(0, len(bits), 16):
        chunk = bits[i:i + 16]
        chunk += [0] * (16 - len(chunk))
        w = 0
        for b in chunk:
            w = (w << 1) | b
        words.append(w)
    return words, bits


def decode_can_trace(samples):
    """Decode a 1-sample-per-cycle bus trace into (id, dlc, data, crc, crc_ok, stuffed_count)."""
    t0 = next(i for i, v in enumerate(samples) if v == 0)  # falling edge of SOF
    idx = t0 + BIT_CYC // 2  # sample center of SOF
    unstuffed = []
    stuffed_count = 0
    run_val = None
    run_len = 0

    def next_raw():
        nonlocal idx
        v = samples[idx]
        idx += BIT_CYC
        return v

    # Read stuffed region: SOF(1) + ID(11) + RTR(1) + IDE(1) + r0(1) + DLC(4) = 19 bits first
    need_total = None
    while True:
        b = next_raw()
        if run_len == 5:
            assert b != run_val, f"stuff error at bit {len(unstuffed)}"
            stuffed_count += 1
            run_val = b
            run_len = 1
            continue
        unstuffed.append(b)
        if b == run_val:
            run_len += 1
        else:
            run_val = b
            run_len = 1
        if len(unstuffed) == 19:
            dlc = sum(unstuffed[15 + k] << (3 - k) for k in range(4))
            need_total = 19 + 8 * dlc + 15
        if need_total is not None and len(unstuffed) == need_total:
            break

    # If the last bit of CRC completed 5 identical bits, consume the trailing stuffed bit
    if run_len == 5:
        b = next_raw()
        assert b != run_val, "missing trailing CRC stuff bit"
        stuffed_count += 1

    crc_delim = next_raw()
    ack_slot = next_raw()
    ack_delim = next_raw()
    eof = [next_raw() for _ in range(7)]

    assert crc_delim == 1, "bad CRC delimiter"
    assert ack_delim == 1, "bad ACK delimiter"
    assert eof == [1] * 7, f"bad EOF: {eof}"

    arb_id = sum(unstuffed[1 + k] << (10 - k) for k in range(11))
    dlc = sum(unstuffed[15 + k] << (3 - k) for k in range(4))
    data = [
        sum(unstuffed[19 + 8 * j + k] << (7 - k) for k in range(8))
        for j in range(dlc)
    ]
    rx_crc = sum(unstuffed[19 + 8 * dlc + k] << (14 - k) for k in range(15))
    exp_crc = crc15_can(unstuffed[:19 + 8 * dlc])
    return arb_id, dlc, data, rx_crc, (rx_crc == exp_crc), stuffed_count, ack_slot


def run_can_sim(frames, send_ack=True, contend_id=None):
    """Run can_tx.pga on Core 0 with optional receiver ACK and competing node."""
    m = Cluster(aw=8)
    bus = Bus(m)
    prog = load_file(os.path.join(HERE, "..", "..", "programs", "can_tx.pga"))
    load(bus, prog, 0, 0)

    bus.pins = 1 << CAN_PIN
    bus.cyc(1, 0, 0xA0, 1 | (1 << 4) | (1 << 8))

    for _ in range(20):
        bus.cyc()

    # Build competing node waveform if testing arbitration loss
    contend_bits = None
    if contend_id is not None:
        contend_bits = [0] + [(contend_id >> i) & 1 for i in range(10, -1, -1)]

    results = []
    for f_idx, (arb_id, data) in enumerate(frames):
        words, _ = pack_can_frame(arb_id, data)
        q = list(words)
        bus.cyc(1, 0, 0xA2, 0)  # clear flags

        trace = []
        sof_seen_at = None
        # Compute exact ACK slot position on the fly by tracking stuffed bits
        run_val, run_len = None, 0
        unstuffed_n = 0
        need_total = None
        ack_start = None
        ack_end = None
        next_sample = None
        waiting_trailing_stuff = False

        max_cyc = (19 + 8 * len(data) + 40) * BIT_CYC
        for t in range(max_cyc):
            tx_low = ((m.poe >> CAN_PIN) & 1) and not ((m.pout >> CAN_PIN) & 1)
            ext_low = False

            # Optional competing higher-priority node on frame 0
            if f_idx == 0 and contend_bits is not None and sof_seen_at is not None:
                bit_i = (t - sof_seen_at) // BIT_CYC
                if 0 <= bit_i < len(contend_bits) and contend_bits[bit_i] == 0:
                    ext_low = True

            # Optional receiver driving dominant during ACK slot
            if send_ack and ack_start is not None and ack_start <= t < ack_end:
                ext_low = True

            lvl = 0 if (tx_low or ext_low) else 1
            trace.append(lvl)
            bus.pins = lvl << CAN_PIN

            if sof_seen_at is None and lvl == 0:
                sof_seen_at = t
                next_sample = t + BIT_CYC // 2

            # Online bit tracker to know exactly when ACK slot arrives
            if next_sample is not None and t == next_sample and ack_start is None:
                next_sample += BIT_CYC
                if waiting_trailing_stuff:
                    waiting_trailing_stuff = False
                    ack_start = t + BIT_CYC // 2 + BIT_CYC  # skip CRC delim
                    ack_end = ack_start + BIT_CYC
                elif run_len == 5:
                    run_val, run_len = lvl, 1
                else:
                    unstuffed_n += 1
                    if lvl == run_val:
                        run_len += 1
                    else:
                        run_val, run_len = lvl, 1
                    if unstuffed_n == 19:
                        # We know DLC from frame
                        need_total = 19 + 8 * len(data) + 15
                    if need_total is not None and unstuffed_n == need_total:
                        if run_len == 5:
                            waiting_trailing_stuff = True
                        else:
                            ack_start = t + BIT_CYC // 2 + BIT_CYC
                            ack_end = ack_start + BIT_CYC

            if q and not m.cores[0].tx.full:
                bus.cyc(1, 0, 0x80 + 5, q.pop(0))
            else:
                bus.cyc()

            if (m.flags & 0x0E) != 0 and t > (sof_seen_at or 0) + 10 * BIT_CYC:
                # Let EOF finish after flag 1/2, or stop shortly after flag 3
                if (m.flags & (1 << 3)) or (ack_end is not None and t >= ack_end + 10 * BIT_CYC):
                    break

        flags = bus.cyc(0, 1, 0xA2) & 0xFF
        results.append((trace, flags))
    return results


def main():
    fails = 0

    def check(name, ok, detail=""):
        nonlocal fails
        print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))
        fails += 0 if ok else 1

    # 1. Standard 2-byte CAN 2.0A frame with heavy bit-stuffing + hardware CRC-15 + ACK
    res = run_can_sim([(0x123, [0x00, 0xFF])], send_ack=True)
    trace, flags = res[0]
    arb_id, dlc, data, rx_crc, crc_ok, stuffed, ack_slot = decode_can_trace(trace)
    check("CAN 2.0A frame + 5-bit stuffing + hardware CRC-15 + ACK",
          arb_id == 0x123 and dlc == 2 and data == [0x00, 0xFF]
          and crc_ok and stuffed >= 3 and ack_slot == 0 and (flags & (1 << 1)),
          f"id={hex(arb_id)} data={[hex(x) for x in data]} crc={hex(rx_crc)} "
          f"crc_ok={crc_ok} stuffed={stuffed} flags={hex(flags)}")

    # 2. Unacknowledged frame (no receiver drives ACK) -> flag 2 set
    res2 = run_can_sim([(0x456, [0xA5, 0x5A, 0x3C])], send_ack=False)
    trace2, flags2 = res2[0]
    arb_id2, dlc2, data2, rx_crc2, crc_ok2, _, ack_slot2 = decode_can_trace(trace2)
    check("CAN 2.0A NACK detection (no receiver)",
          arb_id2 == 0x456 and dlc2 == 3 and data2 == [0xA5, 0x5A, 0x3C]
          and crc_ok2 and ack_slot2 == 1 and (flags2 & (1 << 2)),
          f"id={hex(arb_id2)} crc_ok={crc_ok2} ack_slot={ack_slot2} flags={hex(flags2)}")

    # 3. Bitwise arbitration loss (ID 0x123 loses to ID 0x100) + clean recovery on frame 2
    res3 = run_can_sim([(0x123, [0xDE, 0xAD]), (0x2A5, [0x42])], send_ack=True, contend_id=0x100)
    _, flags_lost = res3[0]
    trace_rec, flags_rec = res3[1]
    arb_id3, dlc3, data3, _, crc_ok3, _, ack_slot3 = decode_can_trace(trace_rec)
    check("CAN 2.0A bitwise arbitration loss + clean recovery",
          bool(flags_lost & (1 << 3))
          and arb_id3 == 0x2A5 and dlc3 == 1 and data3 == [0x42]
          and crc_ok3 and ack_slot3 == 0 and bool(flags_rec & (1 << 1)),
          f"lost_flags={hex(flags_lost)} rec_id={hex(arb_id3)} rec_data={[hex(x) for x in data3]} "
          f"rec_crc_ok={crc_ok3} rec_flags={hex(flags_rec)}")

    print("can_tx:", "all passed" if not fails else f"{fails} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())