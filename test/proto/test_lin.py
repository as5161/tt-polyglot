"""LIN 2.x commander (programs/lin_tx.pga) against a LIN responder model.

Runs the cycle-accurate Polyglot model (tools/polyglot/sim.py) at 60 MHz.
The responder model is written from the LIN 2.2A specification, not from the
ISA.  It works like a real responder node with its own clock:

  - BREAK: a dominant (low) period of >= 11 nominal bit times (the responder
    threshold); the commander must send >= 13 bits (checked separately)
  - break delimiter: recessive >= 1 nominal bit
  - SYNC 0x55: the responder measures the bit time from the first to the
    fifth falling edge (8 bit times) and checks 19.2 kbit/s +-0.5 % (the
    commander's clock tolerance), then samples every byte at the bit centres
    of that measured rate; start bit low, 8 data bits LSB first, stop bit high
  - PID: parity P0 = ID0^ID1^ID2^ID4, P1 = ~(ID1^ID3^ID4^ID5)
  - response length from the node's frame table (the "LDF"); checksum: classic
    (data only) for the diagnostic IDs 0x3C/0x3D, enhanced (PID + data)
    otherwise; inverted 8-bit sum with carry wrap-around
  - T_frame <= 1.4 x T_frame_nominal (34 + 10 x (N + 1) bit times)

Checks: five frames (data lengths 1, 2, 4, 8 and a header-only frame) are
received with correct SYNC, PID parity and checksum; BREAK, delimiter, bit
rate and frame time are in spec; program mutants (10-bit break, no break
delimiter, short SYNC, MSB first) are caught.

    python3 test/proto/test_lin.py

SPDX-License-Identifier: Apache-2.0
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))

from polyglot.asm import assemble  # noqa: E402
from polyglot.run import Bus, load  # noqa: E402
from polyglot.sim import Cluster  # noqa: E402

SRC_PATH = os.path.join(HERE, "..", "..", "programs", "lin_tx.pga")
PIN = 8 + 1                 # uo1
BIT = 60_000_000 / 19200    # 3125 cycles nominal

# the responder's frame table: frame ID -> response data length (None = no
# response from the commander; another node answers)
LDF = {0x10: 2, 0x3C: 8, 0x22: 4, 0x31: None, 0x01: 1}


def pid(frame_id):
    b = [(frame_id >> i) & 1 for i in range(6)]
    p0 = b[0] ^ b[1] ^ b[2] ^ b[4]
    p1 = 1 ^ b[1] ^ b[3] ^ b[4] ^ b[5]
    return frame_id | p0 << 6 | p1 << 7


def checksum(byts):
    s = 0
    for b in byts:
        s += b
        if s > 0xFF:
            s -= 0xFF
    return (~s) & 0xFF


def host_words(frame_id, data):
    """What the host pushes: 0x100 | PID, data bytes, checksum."""
    p = pid(frame_id)
    if data is None:
        return [0x100 | p]
    classic = frame_id in (0x3C, 0x3D)
    return [0x100 | p] + list(data) + [checksum(list(data) if classic else [p] + list(data))]


def run(src, words):
    m = Cluster(aw=8, nc=1)
    bus = Bus(m)
    load(bus, assemble(src, "lin_tx"), 0, 0)
    bus.cyc(1, 0, 0xA0, 1 | 1 << 4 | 1 << 8)
    q = list(words)
    trace = []
    while q or not m.cores[0].tx.empty:
        trace.append((m.pout >> PIN) & 1)
        if q and not m.cores[0].tx.full:
            bus.cyc(1, 0, 0x80 + 5, q.pop(0))
        else:
            bus.cyc()
    for _ in range(int(12 * BIT)):
        trace.append((m.pout >> PIN) & 1)
        bus.cyc()
    return trace


def decode(trace):
    """LIN responder.  Returns (frames, errors)."""
    n = len(trace)
    frames, errors = [], []

    def fall_after(t):
        while t < n and not (trace[t] == 0 and trace[t - 1] == 1):
            t += 1
        return t if t < n else None

    def run_len(t):
        v, j = trace[t], t
        while j < n and trace[j] == v:
            j += 1
        return j - t

    def byte_at(t, tb):
        """UART byte from the start-bit falling edge t at bit time tb."""
        s = [trace[int(t + (k + 0.5) * tb)] for k in range(10)]
        ok = s[0] == 0 and s[9] == 1
        return sum(s[k + 1] << k for k in range(8)), ok

    t = 1
    while True:
        t = fall_after(t)
        if t is None:
            break
        low = run_len(t)
        if low < 11 * BIT:
            errors.append(f"dominant {low / BIT:.1f} bits at {t}: expected a BREAK")
            t += low
            continue
        f = {"t0": t, "break": low, "delim": run_len(t + low)}
        frames.append(f)
        s0 = t + low + f["delim"]
        falls, u = [], s0
        for _ in range(5):
            falls.append(u)
            u = fall_after(u + 1)
            if u is None:
                break
        if len(falls) < 5:
            errors.append("truncated SYNC")
            break
        tb = (falls[4] - falls[0]) / 8
        f["bit"] = tb
        sync, ok = byte_at(s0, tb)
        f["sync"] = sync if ok else None
        t = int(s0 + 9.5 * tb)
        u = fall_after(t)
        if u is None:
            errors.append("no PID")
            break
        p, ok = byte_at(u, tb)
        f["pid"] = p if ok else None
        t = int(u + 9.5 * tb)
        nresp = LDF.get(p & 0x3F) if ok else None
        resp = []
        for _ in range((nresp + 1) if nresp is not None else 0):
            u = fall_after(t)
            if u is None:
                errors.append("truncated response")
                break
            b, ok = byte_at(u, tb)
            if not ok:
                errors.append(f"framing error in response byte at {u}")
            resp.append(b)
            t = int(u + 9.5 * tb)
        f["resp"] = resp
        f["n"] = nresp
        f["t_end"] = int(u + 10 * tb) if u is not None else n
    return frames, errors


FRAMES = [(0x10, [0x01, 0x02]),
          (0x3C, [0x7F, 0x06, 0xB2, 0x00, 0xFF, 0x7F, 0xFF, 0xFF]),   # diagnostic: classic
          (0x31, None),                                                # header only
          (0x22, [0xFF, 0x00, 0xAA, 0x55]),
          (0x01, [0x80])]


def evaluate(src, frames=FRAMES):
    res = []
    words = []
    for fid, data in frames:
        words += host_words(fid, data)
    got, errors = decode(run(src, words))
    res.append(("responder sees only BREAK-started frames, no framing errors", not errors,
                "; ".join(errors[:3])))
    res.append(("frame count", len(got) == len(frames), f"{len(got)}"))
    for (fid, data), f in zip(frames, got):
        lab = f"id {fid:#04x}" + (" header only" if data is None else f" {len(data)} bytes")
        res.append((f"{lab}: BREAK >= 13 bits, delimiter >= 1 bit",
                    f["break"] >= 13 * BIT * 0.995 and f["delim"] >= BIT * 0.995,
                    f"break {f['break'] / BIT:.2f} bits, delimiter {f['delim'] / BIT:.2f} bits"))
        res.append((f"{lab}: SYNC 0x55, bit rate 19.2 kbit/s +-0.5 %",
                    f["sync"] == 0x55 and abs(f["bit"] / BIT - 1) <= 0.005,
                    f"sync={f['sync']!r} {60e6 / f['bit']:.1f} bit/s"))
        p = f["pid"]
        par_ok = p is not None and p == pid(p & 0x3F)
        res.append((f"{lab}: PID parity, ID", par_ok and p & 0x3F == fid, f"pid={p!r}"))
        if data is not None and f["n"] is not None:
            r = f["resp"]
            classic = fid in (0x3C, 0x3D)
            ck_ok = len(r) == len(data) + 1 and r[-1] == checksum(r[:-1] if classic else [p] + r[:-1])
            res.append((f"{lab}: data + {'classic' if classic else 'enhanced'} checksum",
                        ck_ok and r[:-1] == list(data), f"resp={[hex(b) for b in r]}"))
            nom = 34 + 10 * (len(data) + 1)
            dur = (f["t_end"] - f["t0"]) / BIT
            res.append((f"{lab}: T_frame <= 1.4 x nominal", dur <= 1.4 * nom, f"{dur:.1f} / {nom} bits"))
    return res


MUTANTS = {
    "BREAK 10 bits": [("    set x, 11       side 0 [4]", "    set x, 8        side 0 [4]")],
    "no break delimiter": [("    set x, 4        side 1 [4]", "    set x, 4        side 0 [4]")],
    "SYNC one bit pair short": [("    set x, 4        side 1 [4]", "    set x, 3        side 1 [4]")],
    "MSB first": [(".shift  out right", ".shift  out left ")],
}


def main():
    fails = 0

    def check(name, ok, detail=""):
        nonlocal fails
        print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))
        fails += 0 if ok else 1

    with open(SRC_PATH) as f:
        src = f.read()
    for name, ok, detail in evaluate(src):
        check(name, ok, detail)

    caught = 0
    for name, edits in MUTANTS.items():
        s = src
        for old, new in edits:
            assert s.count(old) == 1, f"mutant anchor not found: {name}"
            s = s.replace(old, new)
        if all(ok for _, ok, _ in evaluate(s, FRAMES[:2])):
            print(f"  mutant survived: {name}")
        else:
            caught += 1
    check("program mutants caught", caught == len(MUTANTS), f"{caught}/{len(MUTANTS)}")

    print("lin_tx:", "all passed" if not fails else f"{fails} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
