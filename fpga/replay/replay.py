"""Every test of the repository on a Basys 3, at 60 MHz, with nothing but its USB cable.

    python fpga/replay/replay.py replay.bin --port COM5
    python fpga/replay/replay.py replay.bin --sim build/board [names]     # the same on a simulated board

The board (build.tcl) holds the whole chip and a player.  For each recording in
replay.bin (make.py) this script sends what went into the chip in simulation, the board plays it
at 60 MHz and digests all 24 outputs on every clock, and the digest has to be the simulation's.

Needs pyserial.  SPDX-License-Identifier: Apache-2.0
"""
import argparse
import json
import struct
import sys
import time
import zlib

BLOCK = 256                                       # words in one command


class Port:
    """The Basys 3's USB serial port."""

    def __init__(self, name, baud):
        import serial
        self.s = serial.Serial(name, baud, timeout=0.05)
        self.s.reset_input_buffer()
        self.depth, self.patience = 8192, 5.0

    def write(self, data):
        self.s.write(data)

    def read(self, n):
        out, t = b"", time.time()
        while len(out) < n and time.time() - t < self.patience:
            out += self.s.read(n - len(out))
        return out


class Simulated:
    """The board in Verilator (sim.sh)."""

    def __init__(self, path):
        import ctypes as C
        import os
        self.C, self.L = C, C.CDLL(os.path.join(os.path.abspath(path), "libboard.so"))
        self.L.board_new.restype = C.c_void_p
        self.L.board_write.argtypes = [C.c_void_p, C.c_char_p, C.c_int]
        self.L.board_read.argtypes = [C.c_void_p, C.c_char_p, C.c_int, C.c_uint64]
        self.b = self.L.board_new(4)
        self.depth = 2048

    def write(self, data):
        self.L.board_write(self.b, bytes(data), len(data))

    def read(self, n):
        buf = self.C.create_string_buffer(n)
        k = self.L.board_read(self.b, buf, n, 200_000_000)
        return buf.raw[:k]


def play(port, a, b):
    """Send one recording; (digest, clocks) as the board saw them."""
    data, sent, used = (a, b), [0, 0], [0, 0]
    port.write(b"S")
    finished = False
    while True:
        for k in (0, 1):
            n = len(data[k]) // 4
            while sent[k] < n:
                m = min(BLOCK, n - sent[k])
                if sent[k] + m - used[k] > port.depth:
                    break
                port.write(b"AB"[k:k + 1] + struct.pack("<H", m) + data[k][4 * sent[k]:4 * (sent[k] + m)])
                sent[k] += m
        if not finished and all(sent[k] == len(data[k]) // 4 for k in (0, 1)):
            port.write(b"G")
            finished = True
        c = port.read(1)
        if c == b"a":
            used[0] += 1024
        elif c == b"b":
            used[1] += 1024
        elif c == b"D":
            r = port.read(9)
            if len(r) == 9:
                return struct.unpack("<I", r[:4])[0], int.from_bytes(r[4:], "little")
            raise TimeoutError("the board stopped in the middle of an answer")
        else:
            raise TimeoutError("the board does not answer" if not c else f"the board sent {c!r}")


def load(path):
    with open(path, "rb") as f:
        raw = f.read()
    if raw[:4] != b"PGR1":
        raise SystemExit(f"{path} is not a recording")
    h, b = struct.unpack("<II", raw[4:12])
    index, blob, at, out = json.loads(raw[12:12 + h]), zlib.decompress(raw[12 + h:12 + h + b]), 0, []
    for x in index:
        n = 4 * x["a"]
        m = 4 * x["b"]
        out.append((x, blob[at:at + n], blob[at + n:at + n + m]))
        at += n + m
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="Play recorded tests into the chip on a Basys 3")
    ap.add_argument("file")
    ap.add_argument("names", nargs="*", help="only recordings whose name contains one of these")
    ap.add_argument("--port", default="COM5")
    ap.add_argument("--baud", type=int, default=2_000_000)
    ap.add_argument("--sim", help="directory with libboard.so instead of a port")
    ap.add_argument("--log", help="write the results here as well")
    ns = ap.parse_args(argv)
    port = Simulated(ns.sim) if ns.sim else Port(ns.port, ns.baud)
    port.write(b"?")
    hi = port.read(4)
    if hi != b"PGR1":
        print(f"no player on {ns.sim or ns.port} (it said {hi!r}): is the board programmed with replay.bit?")
        return 2
    log = open(ns.log, "w") if ns.log else None

    def say(s):
        print(s, flush=True)
        if log:
            log.write(s + "\n")
            log.flush()
    say(f"Polyglot on {'a simulated board' if ns.sim else 'a Basys 3'}, {time.strftime('%Y-%m-%d %H:%M')}")
    good = clocks = 0
    todo = [r for r in load(ns.file) if not ns.names or any(n in r[0]["name"] for n in ns.names)]
    t0 = time.time()
    for x, a, b in todo:
        try:
            digest, n = play(port, a, b)
            ok = digest == x["digest"] and n == x["clocks"]
            why = "" if ok else f"  digest {digest:08x}, simulation {x['digest']:08x}, after {n} clocks"
        except TimeoutError as e:
            ok, why = False, f"  {e}"
        good += ok
        clocks += x["clocks"]
        say(f"{'PASS' if ok else 'FAIL'} {x['name']:<34} {x['clocks']:>12,} clocks{why}")
    say(f"\n{good} of {len(todo)} recordings: every output pin equal to the simulation on every clock, {clocks:,} clocks at 60 MHz "
        f"({time.time() - t0:.0f} s)")
    return 0 if good == len(todo) else 1


if __name__ == "__main__":
    sys.exit(main())
