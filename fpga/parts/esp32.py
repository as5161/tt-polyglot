"""The chip and an ESP32: the bridge is a microcontroller with a UART, an I2C
controller, a CAN controller and a JTAG port of its own, so it can be the other end.

    python fpga/parts/esp32.py --port COM5 --list        # the wires, ten at most
    python fpga/parts/esp32.py --port COM5               # all tests, about three minutes
    python fpga/parts/esp32.py --port COM5 jtag can      # some of them
    python3 fpga/parts/esp32.py --sim build/parts        # the same without a board (fpga/parts/sim.sh)

The board has the bitstream of fpga/basys3 and the ESP32 the sketch of
fpga/esp32_bridge from 24 Dec 2026 or later.

    jtag       the ESP32's JTAG port, which works without any software: the chip asks
               the two processors for their identification
    serial     the ESP32's UART: random bytes both ways at three speeds, and with parity
    i2c        the chip is the master of the ESP32, and then the other way round
    can        frames both ways; each has to be acknowledged by the other side
    remotes    the ESP32 plays recordings of 17 real remote controls on a wire.  The chip
               has never heard of them; it learns each one and says it back, and the ESP32
               measures what it says

SPDX-License-Identifier: Apache-2.0
"""
import argparse
import json
import os
import random
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import F_CLK, ROOT, Chip, Failed, finish, host, need, run_tests, source  # noqa: E402
from polyglot import learn  # noqa: E402

WIRES = [("jtag", "D13", "JB1", "TCK"), ("jtag", "D14", "JB2", "TMS"), ("jtag", "D15", "JB4", "TDO"),
         ("serial", "D25", "JA7", "ESP32 to chip"), ("serial", "D26", "JC1", "chip to ESP32"),
         ("i2c", "D22", "JB7", "SCL"), ("i2c", "D21", "JB8", "SDA"), ("can", "D4", "JB10", "the CAN line"),
         ("remotes", "D27", "JA10", "ESP32 to chip"), ("remotes", "D33", "JC3", "chip to ESP32")]


class Esp32:
    """The ESP32 behind a serial port: the bridge to the chip, and its own controllers."""

    def __init__(self, ser):
        self.ser = ser

    def _answer(self, n, patience):
        self.ser.timeout = patience
        got = self.ser.read(n)
        if len(got) != n:
            raise SystemExit("the ESP32 does not answer.  Has it the sketch fpga/esp32_bridge/esp32_bridge.ino as it is now?")
        return got

    def xfer(self, data):
        self.ser.write(len(data).to_bytes(2, "big") + data)
        return self._answer(len(data), 2)

    def part(self, op, data=b"", patience=5):
        """Ask one of its controllers for something: see the letters in the sketch."""
        self.ser.write(b"\xff\xfe" + op.encode() + len(data).to_bytes(2, "big") + bytes(data))
        return self._answer(int.from_bytes(self._answer(2, patience), "big"), patience)

    def record(self, fifo, wait, quiet, play=False):
        """The words that come out of a FIFO until none has come for `quiet` ms; `play` starts the pattern of 'P'."""
        self.ser.write(b"\xff\xff" + b"".join(x.to_bytes(2, "big") for x in (fifo, wait, quiet, 0x8000 * play)))
        n = int.from_bytes(self._answer(2, (wait + quiet) / 1000 + 10), "big")
        w = self._answer(3 * n, 5)
        return [int.from_bytes(w[i:i + 3], "big") & 0xFFFF for i in range(0, len(w), 3)]


def u16(*v):
    return b"".join(x.to_bytes(2, "big") for x in v)


# ---------------------------------------------------------------- JTAG

def jtag(chip, log):
    chip.run(0, source("programs/jtag_master.pga"))
    chip.push(0, 0x0000, 0x8000 | 63, 0, 0, 0, 0)          # reset, then 64 bits through the data registers
    w = chip.fetch(0, 5)
    ids = [w[0] | w[1] << 16, w[2] | w[3] << 16]
    log["ids"] = [f"{x:08X}" for x in ids]
    need(ids == [0x120034E5] * 2, f"the ESP32's two processors should say 120034E5 twice; this came: {' '.join(log['ids'])}")
    return "both processors of the ESP32 give their IDCODE, 120034E5"


# ---------------------------------------------------------------- the UART

def serial(chip, log):
    log["bytes"] = {}
    for baud, parity in ((115_200, "N"), (115_200, "E"), (1_000_000, "N"), (3_000_000, "N")):
        kind = "_parity" if parity == "E" else ""
        div = (r"^\.clkdiv 65", f".clkdiv {F_CLK / 8 / baud:.4f}")
        chip.link.part("U", baud.to_bytes(4, "big") + parity.encode())
        chip.run(2, source(f"programs/uart_tx{kind}.pga", div, (r"^\.shift", ".fifo_join tx\n.shift")))
        chip.run(3, source(f"programs/uart_rx{kind}.pga", div, (r"^\.shift", ".fifo_join rx\n.shift")))
        chip.link.part("u", u16(0))
        chip.write(host.R_FLAGS, 0)
        for _ in range(8):
            a, b = random.randbytes(8), random.randbytes(8)
            chip.link.part("u", u16(0) + a)
            got = bytes(chip.fetch(3, 8))
            need(got == a, f"{baud} baud: the ESP32 sent {a.hex()} and the chip read {got.hex()}")
            chip.push(2, *b)
            got = chip.link.part("u", u16(8))
            need(got == b, f"{baud} baud: the chip sent {b.hex()} and the ESP32 read {got.hex()}")
        need(not chip.read(host.R_FLAGS) & 3, f"{baud} baud: a stop bit or a parity bit was wrong")
        log["bytes"][f"{baud} 8{parity}1"] = 128
    return "64 random bytes each way at 115,200 (8N1 and 8E1), 1,000,000 and 3,000,000 baud"


# ---------------------------------------------------------------- I2C

def i2c(chip, log):
    log["kHz"] = khz = 100 if chip.link.pullups else 50
    word = lambda b, start=0, stop=0, ack=1: start << 15 | stop << 14 | (b << 1 | ack) << 5  # noqa: E731

    # the chip is the master, the ESP32 a device with address 0x55
    chip.run(0, source("programs/i2c_master.pga", (r"^\.clkdiv 43", f".clkdiv {43 * 100 // khz}")))
    for i in range(8):
        a, b = random.randbytes(6), random.randbytes(6)
        need(chip.link.part("I", bytes([0x55]) + b)[0], "the ESP32 cannot start its I2C controller")
        got = chip.talk(0, [word(0xAA, 1), *(word(x) for x in a[:-1]), word(a[-1], 0, 1)], 7)
        need(not any(w & 1 for w in got), f"the ESP32 did not acknowledge: {' '.join(f'{w:03X}' for w in got)}" + chip.link.lines())
        got = chip.talk(0, [word(0xAB, 1), *[word(0xFF, ack=0)] * 5, word(0xFF, 0, 1)], 7)
        need(not got[0] & 1 and bytes(w >> 1 & 0xFF for w in got[1:]) == b, f"the ESP32 had {b.hex()} to say; the chip read {' '.join(f'{w:03X}' for w in got)}")
        need((got := chip.link.part("i")) == a, f"the chip wrote {a.hex()} and the ESP32 heard {got.hex()}")
    need(chip.talk(0, [word(0x2A << 1, 1, 1)], 1)[0] & 1, "somebody answers at an address that nobody has")
    chip.halt(0)

    # the ESP32 is the master, the chip a device with address 0x42
    chip.run(1, source("programs/i2c_target.pga"))
    for i in range(8):
        a, b = random.randbytes(4), random.randbytes(4)
        got = chip.link.part("M", u16(khz) + bytes([0x42, 0]) + a)
        need(got[0] == 0, f"the ESP32 as master: error {got[0]} when it wrote" + chip.link.lines())
        need((got := bytes(chip.fetch(1, 4))) == a, f"the ESP32 wrote {a.hex()} and the chip heard {got.hex()}")
        chip.push(1, *b)
        got = chip.link.part("M", u16(khz) + bytes([0x42, 4]))
        need(got[1:] == b, f"the chip had {b.hex()} to say and the ESP32 read {got[1:].hex()}")
    need(chip.link.part("M", u16(khz) + bytes([0x43, 0]) + b"x")[0] == 2, "the chip answers at an address that is not its own")
    return f"{khz} kHz: 48 random bytes each way as master, 32 each way as target"


# ---------------------------------------------------------------- CAN

def can_words(ident, rtr, dlc, data):
    """A frame for programs/can_tx.pga."""
    bits = f"{ident:011b}{rtr}00{dlc:04b}" + "".join(f"{b:08b}" for b in data)
    return [len(bits) - 1] + [int(bits[i:i + 16].ljust(16, "0"), 2) for i in range(0, len(bits), 16)]


def can(chip, log):
    log["frames"] = {}
    for kbit in (50, 500) if chip.link.pullups else (50,):
        ok = chip.link.part("C", u16(kbit) + b"\0")[0]
        need(ok != 2, "the CAN line is low although nobody talks: is D4 on JB10?")
        need(ok, "the ESP32 cannot start its CAN controller")

        def frame(i):
            rtr, dlc = int(i % 8 == 7), random.randrange(9) if i > 8 else i % 9
            return random.randrange(0x7F0), rtr, dlc, b"" if rtr else random.randbytes(dlc)

        def trouble():
            s = chip.link.part("s")
            v = dict(zip(("state", "tx errors", "rx errors", "failed", "lost", "bus errors", "line"), (int.from_bytes(s[i:i + 2], "big") for i in range(0, len(s), 2))))
            chip.rest()
            chip.link.part("C", u16(kbit) + b"\1")          # does the ESP32 hear itself on that wire?
            alone = chip.link.part("c", bytes([1, 0x55, 2, 1, 0xA5]))[0] == 1 and chip.link.part("r", u16(100)) == bytes([1, 0x55, 0, 1, 0xA5])
            return f"  [{', '.join(f'{k} {x}' for k, x in v.items())}; the ESP32 {'hears' if alone else 'does not hear'} itself on D4]"

        # the chip sends, the ESP32's controller has to acknowledge each frame
        chip.run(2, source("programs/can_tx.pga", (r"^\.clkdiv 5$", f".clkdiv {5 * 500 // kbit}\n.fifo_join tx")))
        for i in range(24):
            f = frame(i)
            chip.write(host.R_FLAGS, 0)
            chip.push_all(2, can_words(*f))
            r = chip.link.part("r", u16(200))
            got = r and (int.from_bytes(r[:2], "big"), r[2], r[3], r[4:])
            flags = chip.read(host.R_FLAGS) & 0xE
            if got != f or flags != 2:
                raise Failed(f"{kbit} kbit/s: the chip sent {f} and the ESP32 got {got}; flags {flags:X}{trouble()}")
        chip.halt(2)

        # the ESP32 sends, the chip has to acknowledge
        chip.run(3, source("programs/can_rx.pga", (r"^\.define TXD uio6", ".define TXD uio7"), (r"^\.define RXD uio6", ".define RXD uio7"),
                           (r"^\.clkdiv 10\.07", f".clkdiv {10.07 * 500 / kbit:.2f}")))
        chip.link.sleep(0.01)
        for i in range(24):
            ident, rtr, dlc, data = f = frame(i)
            chip.write(host.R_FLAGS, 0)
            ack = chip.link.part("c", u16(ident) + bytes([rtr, dlc]) + data.ljust(8, b"\0"))[0]
            left = 19 + 8 * len(data)
            w = chip.fetch(3, 1 + (left + 13) // 14) if ack else []
            bits = "".join(f"{x:0{min(14, left - 14 * k)}b}" for k, x in enumerate(w[1:]))
            got = w and (w[0] >> 3, w[0] >> 2 & 1, int(bits[:4], 2), bytes(int(bits[4 + 8 * k:12 + 8 * k], 2) for k in range(len(data))))
            flags = chip.read(host.R_FLAGS) & 0x70
            if not ack or got != f or flags != 0x10:
                raise Failed(f"{kbit} kbit/s: the ESP32 sent {f}, {'acknowledged' if ack else 'not acknowledged'}, and the chip got {got}; flags {flags:X}{trouble()}")
        chip.halt(3)
        s = chip.link.part("s")
        need(not any(s[2:12]), f"{kbit} kbit/s: the ESP32 counted errors: {s.hex(' ', 2)}")
        log["frames"][f"{kbit} kbit/s"] = 48
    return f"24 random frames each way at {' and '.join(log['frames'])}, all acknowledged, no error counted by the ESP32"


# ---------------------------------------------------------------- remote controls, on a wire

def remotes(chip, log):
    with open(os.path.join(ROOT, "playground", "remotes.json")) as f:
        examples = json.load(f)
    chip.run(1, source("tools/polyglot/run_capture.pga", (r"^\.clkdiv  15", ".clkdiv  60")))      # 1 us: runs up to 65 ms
    log["remotes"], farthest, times = [], 0, 0
    for x in examples[:chip.link.few]:
        name = x["name"]
        runs = [min(d, 65_000) for d in x["raw"]]
        chip.link.part("P", u16(*(runs if len(runs) & 1 else runs[:-1])))
        while chip.pop(1) is not None:
            pass
        words = chip.link.record(host.creg(1, host.R_FIFO), 1000, 100, play=True)
        need(len(words) > 2, f"{name}: the chip heard nothing")
        try:
            p, said = learn.hear([(1, None)] + learn.capture_runs([0, *words], 60))
            src = learn.write_program(p)
        except ValueError as e:
            raise Failed(f"{name}: {e}") from None
        chip.run(3, src)
        chip.link.sleep(0.002)
        say = [(f, h, b) for f, _, h, b in said if b is not None]
        words = [w for _, h, b in say for w in learn.host_words(p, b, h)]
        got = chip.link.part("A", u16(host.creg(3, host.R_FIFO), round(p.gap / 60_000) + 40) + u16(*words), 30)
        need(len(got) > 1, f"{name}: the ESP32 heard nothing from the chip")
        level, back = got[0], []
        for i in range(1, len(got), 4):
            level = 1 - level
            back.append((level, int.from_bytes(got[i:i + 4], "big") / 10))
        k = 0
        for frame, _, _ in say:                             # every pulse and every space of every frame
            mine = back[k:k + len(frame)]
            need([lv for lv, _ in mine] == [lv for lv, _ in frame], f"{name}: the chip said something else, {len(back)} runs for {sum(len(f) + 1 for f, *_ in say) - 1}")
            for (_, a), (_, b) in zip(mine, frame):
                off = abs(a - b / 60)
                farthest, times = max(farthest, off), times + 1
                need(off <= max(100, b / 240), f"{name}: {a} us for {b / 60:.0f}")
            k += len(frame) + 1
        need(k == len(back) + 1, f"{name}: the chip said more than that")
        again = p.read([(1, None)] + [(lv, d * 60) for lv, d in back])
        need(again and [b for *_, b in again if b is not None] == [b for *_, b in say], f"{name}: the message has changed")
        chip.halt(3)
        log["remotes"].append(dict(name=name, protocol=repr(p), frames=len(say)))
        chip.link.say(f"{name}: {len(say)} frame{'s' * (len(say) != 1)}, {p.kind}")
    return f"{len(log['remotes'])} remote controls heard, learned and said back; the ESP32 measured {times:,} times, the farthest {farthest:.0f} us from the recording"


TESTS = dict(jtag=jtag, serial=serial, i2c=i2c, can=can, remotes=remotes)


# ---------------------------------------------------------------- the two benches

class Board(Esp32):
    sleep = staticmethod(time.sleep)
    few = None

    def __init__(self, port, pullups):
        import serial
        try:
            super().__init__(serial.Serial(port, 115200, timeout=2))
        except serial.SerialException as e:
            raise SystemExit(f"{e}.  Is it open in another program?") from None
        self.pullups = pullups
        time.sleep(2.0)                                   # opening the port resets the ESP32
        self.ser.reset_input_buffer()

    def say(self, s):
        print(f"      {s}", flush=True)

    def lines(self):
        """What the chip sees on the I2C lines while nobody talks."""
        v = host.parse_read(self.xfer(host.read_frame(host.R_PINS, 1)), 1)[0]
        return f"  [the chip sees SCL {v >> 4 & 1}, SDA {v >> 5 & 1}; both should be 1]"


class Sim(Board):
    """The sketch itself on a simulated ESP32, wired to the simulated Basys 3 (sim_esp32.cpp)."""

    def __init__(self, lib, pullups, few, cut):
        import ctypes as C
        self.C, self.lib = C, C.CDLL(os.path.join(os.path.abspath(lib), "libesp32.so"))
        self.lib.esp_new.argtypes = [C.c_int, C.c_int]
        self.lib.esp_write.argtypes = [C.c_char_p, C.c_int]
        self.lib.esp_read.argtypes = [C.c_char_p, C.c_int, C.c_uint64]
        self.lib.esp_run.argtypes, self.lib.esp_run.restype = [C.c_uint64], None
        self.lib.esp_time.restype = C.c_uint64
        self.lib.esp_stats.argtypes = [C.POINTER(C.c_uint32)]
        self.lib.esp_cut.argtypes = [C.c_uint64]
        self.lib.esp_cut(sum(1 << int(w[1:]) for w in cut))
        self.lib.esp_new(20 if pullups else 180, 5)       # the lines rise in 3 us with the ESP32's own pull-ups, in 0.3 with real ones
        self.pullups, self.few, self.timeout = pullups, few, 2
        Esp32.__init__(self, self)

    def write(self, b):
        self.lib.esp_write(bytes(b), len(b))

    def read(self, n):
        r = self.C.create_string_buffer(n + 1)
        k = self.lib.esp_read(r, n, round(self.timeout * F_CLK))
        return r.raw[:k]

    def sleep(self, s):
        self.lib.esp_run(round(s * F_CLK))

    def say(self, s):
        pass


def main():
    ap = argparse.ArgumentParser(description="The chip and an ESP32")
    ap.add_argument("tests", nargs="*", help=f"{', '.join(TESTS)}; none: all")
    ap.add_argument("--port", default=os.environ.get("POLYGLOT_PORT", "COM5"), help="the ESP32's serial port")
    ap.add_argument("--pullups", action="store_true", help="there are 2.2k to 4.7k from JB7, JB8 and JB10 to 3.3 V: I2C at 100 kHz, CAN at 500 kbit/s too")
    ap.add_argument("--list", action="store_true", help="print the wires")
    ap.add_argument("--log", default="esp32.json", help="where the results go")
    ap.add_argument("--sim", metavar="DIR", help="the simulated bench of fpga/parts/sim.sh")
    ap.add_argument("--few", type=int, help="with --sim: only so many remote controls")
    ap.add_argument("--cut", nargs="*", default=[], metavar="D13", help="with --sim: without these wires")
    ap.add_argument("--seed", type=int)
    a = ap.parse_args()
    if unknown := set(a.tests) - set(TESTS):
        ap.error(f"no test {', '.join(unknown)}")
    names = a.tests or list(TESTS)
    if a.list:
        print("test      ESP32   Basys 3   what")
        for test, esp, pmod, what in WIRES:
            if test in names:
                print(f"{test:9} {esp:7} {pmod:9} {what}")
        print("and the bridge as always: D5 JA1, D23 JA2, D19 JA3, D18 JA4, GND JA5")
        return 0
    if a.seed is not None:
        random.seed(a.seed)
    link = Sim(a.sim, a.pullups, a.few, a.cut) if a.sim else Board(a.port, a.pullups)
    try:
        chip = Chip(link)
    except Failed as e:
        raise SystemExit(str(e)) from None
    results = run_tests(chip, TESTS, names, lambda: link.part("X"))
    if bad := [r["test"] for r in results if r["result"] == "FAIL"]:
        print("to check:", ", ".join(f"{esp}-{pmod} ({what})" for test, esp, pmod, what in WIRES if test in bad))
    if a.sim and not a.cut:
        s = (link.C.c_uint32 * 3)()
        link.lib.esp_stats(s)
        assert not any(s[:2]), f"{s[0]} clocks with two drivers on one line, {s[1]} bad bytes on the UART"
    return finish(results, None if a.sim else a.log)


if __name__ == "__main__":
    sys.exit(main())
