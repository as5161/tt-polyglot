"""The chip and the parts that sit on a Basys 3: nothing to wire.

    python fpga/parts/onboard.py --port COM5                 # all tests, about three minutes
    python fpga/parts/onboard.py --port COM5 flash serial    # some of them
    python fpga/parts/onboard.py --port COM5 demo            # type on the keyboard and look
    python3 fpga/parts/onboard.py --sim build/parts          # the same without a board (fpga/parts/sim.sh)

The board needs the bitstream of fpga/parts/build.tcl; --port is the ESP32
bridge on JA, the host of the chip as on the other benches.

    flash      the SPI flash: its name; a page written, read back over one wire and
               over four, and erased again.  The last 64 KB are used, only if they
               are empty, and they are left empty.
    serial     the USB serial port: random bytes both ways at three speeds
    keyboard   a USB keyboard in the board's USB socket: a word that you type
    digits     the four digits: a number that you read
    monitor    a VGA monitor: a word that you read

SPDX-License-Identifier: Apache-2.0
"""
import argparse
import os
import random
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import F_CLK, Chip, Failed, Skipped, finish, host, need, run_tests, source  # noqa: E402
from screen import screen  # noqa: E402

SEGMENTS = dict(zip("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ-_ ", bytes.fromhex(       # bit 0 = segment A
    "3f065b4f666d7d077f6f" "777c395e79713d76301e753837545c7367506d783e1c2a766e5b" "400800")))
LETTERS = dict(zip([0x1C, 0x32, 0x21, 0x23, 0x24, 0x2B, 0x34, 0x33, 0x43, 0x3B, 0x42, 0x4B, 0x3A, 0x31, 0x44, 0x4D, 0x15, 0x2D, 0x1B, 0x2C,
                    0x3C, 0x2A, 0x1D, 0x22, 0x35, 0x1A, 0x45, 0x16, 0x1E, 0x26, 0x25, 0x2E, 0x36, 0x3D, 0x3E, 0x46, 0x29, 0x4E],
                   "abcdefghijklmnopqrstuvwxyz0123456789 -"))
KEYS = {0x05: "F1", 0x06: "F2", 0x5A: "Enter", 0x66: "Backspace", 0x76: "Esc"}
FLASHES = {0x010215: "Spansion S25FL032P", 0xC22016: "Macronix MX25L3233F", 0x20BA16: "Micron N25Q032A", 0xEF4016: "Winbond W25Q32"}
SPARE = 0x3F0000                                          # the last 64 KB of 4 MB


def uart(core_tx, baud):
    div = f"{F_CLK / 8 / baud:.4f}"
    if core_tx:                                           # on uio6 here
        return source("programs/uart_tx.pga", (r"^\.clkdiv 65", f".clkdiv {div}"), (r"uo0 1", "uio6 1"), (r"^\.out    uo0 1", ".out    uio6 1\n.set    uio6 1\n.fifo_join tx"),
                      (r"^\.wrap_target", "    set pins, 1\n    set pindirs, 1\n.wrap_target"))
    return source("programs/uart_rx.pga", (r"^\.clkdiv 65", f".clkdiv {div}"), (r"^\.in      ui0", ".in      ui0\n.fifo_join rx"))


# ---------------------------------------------------------------- the flash

def as_words(b):
    b = bytes(b) + bytes(len(b) & 1)
    return [b[i] << 8 | b[i + 1] for i in range(0, len(b), 2)]


def as_bytes(w):
    return b"".join(x.to_bytes(2, "big") for x in w)


class Flash:
    def __init__(self, chip):
        self.chip, self.quad = chip, False
        chip.run(0, source("fpga/parts/flash.pga"))
        self.command([0xFF, 0xFF])                        # the first three clocks after configuration do not come out (UG470)

    def command(self, out, n=0):
        self.chip.push(0, 8 * len(out) - 1, (n + 1) // 2, *as_words(out))
        return as_bytes(self.chip.fetch(0, (n + 1) // 2))[:n]

    def ready(self, patience=5.0):
        end = self.chip.link.now() + patience
        while self.command([0x05], 1)[0] & 1:
            need(self.chip.link.now() < end, "the flash stays busy")

    def write(self, *out):
        self.command([0x06])
        self.command(out)
        self.ready()

    def read(self, addr, n):
        return self.command([0x03, *addr.to_bytes(3, "big")], n)

    def read4(self, addr, n, div=2):
        """The same over four wires, with programs/qspi_flash_read.pga."""
        self.chip.run(0, source("programs/qspi_flash_read.pga", (r"^\.clkdiv 2", f".clkdiv {div}"), (r"^\.side    uio0", ".side    uio2"),
                                (r"^\.set     uio0", ".set     uio2"), (r"^\.out     uio2", ".out     uio4"), (r"^\.in      uio2", ".in      uio4")))
        self.chip.push(0, 0x6B00 | addr >> 16, addr & 0xFFFF, n // 2 - 1)
        out = as_bytes(self.chip.fetch(0, n // 2))
        self.chip.run(0, source("fpga/parts/flash.pga"))
        return out


def flash(chip, log):
    f = Flash(chip)
    ident = int.from_bytes(f.command([0x9F], 3), "big")
    name = FLASHES.get(ident)
    need(name, f"the flash says it is {ident:06X}, which is none of {', '.join(FLASHES.values())}")
    log["flash"] = f"{ident:06X} {name}"
    status = f.command([0x05], 1)[0]
    make = ident >> 16
    was = (status, f.command([0x35], 1)[0]) if make in (0x01, 0xEF) else (status,)
    on = (was[0], was[1] | 2) if len(was) == 2 else (status | 0x40,) if make == 0xC2 else was      # the bit that frees the four wires
    if on != was:
        f.write(0x01, *on)
    try:
        chip.link.say("reading 64 KB")
        if chip.link.erase:
            f.write(0xD8, *SPARE.to_bytes(3, "big"))
        need(not f.read4(SPARE, 65536).strip(b"\xff"), "the last 64 KB of the flash are not empty, so nothing is written there; --erase empties them")
        data = random.randbytes(256)
        t = chip.link.now()
        f.write(0x02, *SPARE.to_bytes(3, "big"), *data)
        try:
            log["one wire"] = f.read(SPARE, 256) == data
            for div in (2, 4, 8):
                if f.read4(SPARE, 256, div) == data:
                    log["four wires"] = f"{30 / div:g} MHz"
                    break
            log["elsewhere"] = f.read(SPARE + 256, 256) == b"\xff" * 256
        finally:
            f.write(0xD8, *SPARE.to_bytes(3, "big"))
        log["erased"] = f.read(SPARE, 256) == b"\xff" * 256
        log["seconds"] = round(chip.link.now() - t, 2)
    finally:
        if on != was:
            f.write(0x01, *was)
    need(log["one wire"], "a page read back over one wire is not what was written")
    need("four wires" in log, "a page read back over four wires is not what was written")
    need(log["elsewhere"], "the next page has changed too")
    need(log["erased"], "the sector is not empty after the erase")
    return f"{name}: 256 random bytes written, read back over one wire at 3.75 MHz and over four at {log['four wires']}, erased"


# ---------------------------------------------------------------- the serial port

def serial(chip, log):
    log["bytes"] = {}
    for baud in (115_200, 921_600, 3_000_000):
        pc = chip.link.serial(baud)
        chip.run(2, uart(True, baud))
        chip.run(3, uart(False, baud))
        chip.link.sleep(0.05)
        pc.read(1000, 0.05)
        chip.write(host.R_FLAGS, 0)
        for _ in range(16):
            a, b = random.randbytes(8), random.randbytes(8)
            pc.write(a)
            chip.push(2, *b)
            got = bytes(chip.fetch(3, 8))
            need(got == a, f"{baud} baud: the PC sent {a.hex()} and the chip read {got.hex()}")
            got = pc.read(8, 1.0)
            need(got == b, f"{baud} baud: the chip sent {b.hex()} and the PC read {got.hex()}")
        need(not chip.read(host.R_FLAGS) & 1, f"{baud} baud: a stop bit was missing")
        pc.close()
        log["bytes"][baud] = 256
    return "128 random bytes each way at 115,200, 921,600 and 3,000,000 baud"


# ---------------------------------------------------------------- the keyboard

class Keyboard:
    def __init__(self, chip, listen=False):
        self.chip, self.up, self.codes = chip, False, []
        chip.run(0, source("programs/ps2_host.pga") + ".fifo_join rx\n" * listen)      # only listen: room for eight codes

    def pressed(self):
        """The key that went down since the last call, if one did."""
        while (w := self.chip.pop(0)) is not None:
            self.codes.append(w)
            if w == 0xF0:
                self.up = True
            elif self.up:
                self.up = False
            elif w in LETTERS or w in KEYS:
                return LETTERS.get(w) or KEYS[w]
        return None


def keyboard(chip, log):
    k = Keyboard(chip)
    word = random.choice("signal clock proof basys layout parity".split())
    chip.link.person(f"Type the word {word} on the keyboard at the board.", keys=word)
    typed, end = "", chip.link.now() + 60
    while typed != word:
        if key := k.pressed():
            typed = typed + key if len(key) == 1 else typed[:-1] if key == "Backspace" else typed
        if chip.link.now() > end:
            if not k.codes:
                raise Skipped("no key came: no keyboard there?")
            raise Failed(f"{typed!r} was typed: {' '.join(f'{c:02X}' for c in k.codes)}")
    chip.link.sleep(0.3)
    while k.pressed():
        pass
    log["codes"] = " ".join(f"{c:02X}" for c in k.codes)
    need(not chip.read(host.R_FLAGS) & 2, "a parity bit was wrong")
    chip.push(0, 0xEE)                                    # and the other way: a keyboard answers this with the same byte
    chip.link.sleep(0.1)
    back = []
    while (w := chip.pop(0)) is not None:
        back.append(w)
    log["asked for an echo"] = " ".join(f"{w:03X}" for w in back)
    echo = "; asked for an echo, it answered" if back == [0x100, 0xEE] else "; it does not answer when asked for an echo"
    return f"{word!r} typed on it, {len(k.codes)} codes with their parity{echo}"


# ---------------------------------------------------------------- digits and monitor

def show(chip, text):
    d = [SEGMENTS.get(c, 0) ^ 0x7F for c in f"{text.upper():>4}"[-4:]]
    chip.push(1, d[2] << 8 | d[3], d[0] << 8 | d[1])


def digits(chip, log):
    chip.run(1, source("fpga/parts/digits.pga"))
    number = f"{random.randrange(10_000):04}"
    show(chip, number)
    seen = chip.link.person("Which number do the four digits show?", eyes="digits")
    log["shown"], log["read"] = number, seen
    need(seen == number, f"it was {number}")
    return f"{number} shown and read"


def monitor(chip, log):
    chip.run(1, source("programs/vga_sync.pga"))
    word = "".join(random.sample("ACEFHJKLMNPRTUVWXY", 8))
    chip.run(2, screen(word))
    seen = chip.link.person("Which eight letters does the monitor show?  (Enter alone: there is no monitor)", eyes="monitor")
    if not seen:
        raise Skipped("no monitor")
    log["shown"], log["read"] = word, seen.upper()
    need(seen.upper() == word, f"it was {word}")
    return f"{word} shown and read"


# ---------------------------------------------------------------- all together

def demo(chip, log):
    """Keyboard and serial port, and next to them the digits or the monitor."""
    k = Keyboard(chip, listen=True)
    pc = chip.link.serial(115_200)
    chip.run(3, uart(True, 115_200))
    text, view, new = "POLYGLOT", None, "F1"
    chip.link.person("Type.  F1: the digits.  F2: the monitor.  Backspace, Enter: a new line.  Esc: the end.", keys=["F2", *"zoo", "F1", *"15", "Esc"], ms=80)
    while new != "Esc":
        if new in ("F1", "F2") and new != view:
            view = new                                    # one core learns another trade; the keyboard and the serial port go on
            chip.halt(2)
            chip.run(1, source("fpga/parts/digits.pga" if view == "F1" else "programs/vga_sync.pga"))
        elif new in ("Enter", "Backspace") or new and len(new) == 1:
            text = "" if new == "Enter" else text[:-1] if new == "Backspace" else (text + new.upper())[-8:]
            chip.push(3, *{"Enter": b"\r\n", "Backspace": b"\b \b"}.get(new, new.encode()))
        if new and view == "F1":
            show(chip, text[-4:])
        elif new:
            chip.run(2, screen(text))
        if new:
            chip.link.look(view, text)
        if said := pc.read(100, 0):
            print(said.decode("ascii", "replace"), end="", flush=True)
            log["serial"] = log.get("serial", "") + said.decode("ascii", "replace")
        new = k.pressed()
    log["text"] = text
    pc.close()
    return f"the last line was {text!r}"


TESTS = dict(flash=flash, serial=serial, keyboard=keyboard, digits=digits, monitor=monitor)


# ---------------------------------------------------------------- the real board

class Board:
    now, sleep = staticmethod(time.monotonic), staticmethod(time.sleep)
    erase = False

    def __init__(self, port, uart_port):
        from polyglot.fpga_run import ESP32Bridge
        self.bridge = ESP32Bridge(port)
        self.xfer, self.uart_port = self.bridge.xfer, uart_port

    def say(self, s):
        print(f"      {s} ...", flush=True)

    def look(self, view, text):
        pass

    def person(self, question, keys=None, eyes=None, ms=0):
        if keys:
            return print(f"  >>  {question}", flush=True)
        return input(f"  >>  {question} ").strip()

    def serial(self, baud):
        import serial
        from serial.tools import list_ports
        port = self.uart_port or next((p.device for p in list_ports.comports() if (p.vid, p.pid) == (0x0403, 0x6010)), None)
        need(port, "the serial port of the Basys 3 was not found; give it with --uart")
        try:
            s = serial.Serial(port, baud, timeout=0)
        except serial.SerialException as e:
            raise Failed(f"{e}.  Is it open in another program?") from None

        class Port:
            write, close = s.write, s.close

            @staticmethod
            def read(n, patience):
                s.timeout = patience
                return s.read(n)
        return Port


# ---------------------------------------------------------------- a simulated one

class Sim:
    """onboard_top.v with models of the parts, and of the person in front of it."""
    CODES = {v: k for k, v in {**LETTERS, **KEYS}.items()}
    erase = False

    def __init__(self, lib, make):
        import ctypes as C
        self.C, self.lib = C, C.CDLL(os.path.join(os.path.abspath(lib), "libparts.so"))
        for name, res, args in [("new", C.c_void_p, [C.c_int]), ("run", None, [C.c_void_p, C.c_uint64]), ("free", None, [C.c_void_p]),
                                ("xfer", None, [C.c_void_p, C.c_char_p, C.c_char_p, C.c_int, C.c_int]), ("key", None, [C.c_void_p, C.c_int]),
                                ("keys_left", C.c_int, [C.c_void_p]), ("told", C.c_int, [C.c_void_p, C.c_char_p, C.c_int]), ("told_bad", C.c_int, [C.c_void_p]),
                                ("baud", None, [C.c_void_p, C.c_double]), ("pc_write", None, [C.c_void_p, C.c_char_p, C.c_int]),
                                ("pc_read", C.c_int, [C.c_void_p, C.c_char_p, C.c_int]), ("framing", C.c_int, [C.c_void_p]),
                                ("digits", None, [C.c_void_p, C.POINTER(C.c_uint32)]), ("picture", None, [C.c_void_p, C.POINTER(C.c_uint16)]),
                                ("monitor", None, [C.c_void_p, C.POINTER(C.c_int)]), ("flash", C.POINTER(C.c_uint8), [C.c_void_p]),
                                ("flash_stats", None, [C.c_void_p, C.POINTER(C.c_uint32)]), ("flash_quad", None, [C.c_void_p, C.c_int]),
                                ("flash_delay", None, [C.c_void_p, C.c_int]), ("time", C.c_uint64, [C.c_void_p])]:
            f = getattr(self.lib, "board_" + name)
            f.restype, f.argtypes = res, args
        self.b = self.lib.board_new(make)
        self.make = make

    def call(self, name, *a):
        return getattr(self.lib, "board_" + name)(self.b, *a)

    def xfer(self, data):
        r = self.C.create_string_buffer(len(data))
        self.call("xfer", bytes(data), r, len(data), 40 if data[0] >> 7 else 8)        # writes as slow as the ESP32: a FIFO must keep up
        return r.raw

    def now(self):
        return self.call("time") / F_CLK

    def sleep(self, s):
        self.call("run", round(s * F_CLK))

    def say(self, s):
        pass

    def person(self, question, keys=None, eyes=None, ms=15):
        if keys:
            for k in keys:
                for c in (self.CODES[k], 0xF0, self.CODES[k], 256 + ms):
                    self.call("key", c)
            return None
        return getattr(self, "read_" + eyes)()

    def look(self, view, text):
        """What is seen while somebody types has to be the text."""
        if view == "F1":
            seen, want = self.lit(), [SEGMENTS[c] for c in f"{text:>4}"[-4:]]
        else:
            seen, want = self.read_monitor(), f"{text:8.8}"
        need(seen == want, f"{text!r} was typed, {seen!r} is seen")

    def lit(self):
        o = (self.C.c_uint32 * 32)()
        self.sleep(0.01)
        self.call("digits", o)
        self.sleep(0.02)
        self.call("digits", o)
        out = []
        for i in (3, 2, 1, 0):
            lit = [o[7 * i + k] for k in range(7)]
            need(0.19 < o[28 + i] / (0.02 * F_CLK) < 0.26 and all(x in (0, o[28 + i]) for x in lit), f"digit {i} flickers: {lit} of {o[28 + i]}")
            out.append(sum(1 << k for k, x in enumerate(lit) if x))
        return out

    def read_digits(self):
        return "".join(next((c for c in "0123456789" if SEGMENTS[c] == x), "?") for x in self.lit())

    def picture(self):
        self.sleep(0.051)                                 # three frames
        o = (self.C.c_uint16 * (525 * 477))()
        self.call("picture", o)
        m = (self.C.c_int * 6)()
        self.call("monitor", m)
        return [o[477 * i:477 * i + 477] for i in range(525)], dict(zip(("frames", "lines", "least", "most", "sync", "outside"), m))

    def read_monitor(self):
        """Find the letters in the picture, as an eye would: by their points."""
        pic, m = self.picture()
        need(m["lines"] == 525 and m["least"] == m["most"] == 1908 and m["sync"] == 228 and not m["outside"], f"no VGA picture: {m}")
        ink = [[p >> 8 > 8 for p in row] for row in pic]
        ys = [i for i, row in enumerate(ink) if any(row)]
        rows = [ink[ys[0] + 14 * r + 7] for r in range(7)]
        need(len(ys) == 98 and all(ink[ys[0] + i] == ink[ys[0] + i // 14 * 14 + 7] for i in range(98)), "the lines of a row of points differ")
        x0 = min(x for row in rows for x in range(477) if row[x])
        got = ["".join("01"[row[x0 + 7 * c + 3]] for c in range(48)) for row in rows]
        need(all(row[x] == (0 <= x - x0 < 336 and got[r][(x - x0) // 7] == "1") for r, row in enumerate(rows) for x in range(477)),
             "the points are not 7 ticks wide")
        from screen import FONT
        out = ""
        for i in range(8):
            cell = " ".join(g[6 * i:6 * i + 5] for g in got)
            out += next((c for c, f in FONT.items() if f == cell), " " if "1" not in cell else "?")
        return out

    def serial(self, baud):
        self.call("baud", F_CLK / baud)
        sim = self

        class Port:
            @staticmethod
            def write(d):
                sim.call("pc_write", bytes(d), len(d))

            @staticmethod
            def read(n, patience):
                out, end = b"", sim.now() + patience
                while True:
                    r = sim.C.create_string_buffer(n)
                    k = sim.call("pc_read", r, n - len(out))
                    out += r.raw[:k]
                    if len(out) >= n or sim.now() >= end:
                        return out
                    sim.sleep(1e-5)

            @staticmethod
            def close():
                pass
        return Port


def main():
    ap = argparse.ArgumentParser(description="The parts on a Basys 3")
    ap.add_argument("tests", nargs="*", help=f"{', '.join(TESTS)}, or demo; none: all but demo")
    ap.add_argument("--port", default=os.environ.get("POLYGLOT_PORT", "COM5"), help="the ESP32 bridge")
    ap.add_argument("--uart", help="the serial port of the Basys 3, if it is not found by itself")
    ap.add_argument("--erase", action="store_true", help="empty the last 64 KB of the flash first")
    ap.add_argument("--log", default="onboard.json", help="where the results go")
    ap.add_argument("--sim", metavar="DIR", help="the simulated board of fpga/parts/sim.sh")
    ap.add_argument("--seed", type=int)
    a = ap.parse_args()
    if unknown := set(a.tests) - set(TESTS) - {"demo"}:
        ap.error(f"no test {', '.join(unknown)}")
    if a.seed is not None:
        random.seed(a.seed)
    results = []
    for new in [lambda: Sim(a.sim, 0), lambda: Sim(a.sim, 1)] if a.sim else [lambda: Board(a.port, a.uart)]:
        link = new()
        link.erase = a.erase
        try:
            chip = Chip(link)
        except Failed as e:
            raise SystemExit(str(e)) from None
        results += run_tests(chip, {**TESTS, "demo": demo}, a.tests or list(TESTS) + (["demo"] if a.sim else []))
        if a.sim:
            s = (link.C.c_uint32 * 6)()
            link.call("flash_stats", s)
            assert s[5] == 0 and (s[3], s[4]) == (0, 0), f"the flash was left with status {s[3]:02x} {s[4]:02x}; {s[5]} clocks of two drivers"
    return finish(results, None if a.sim else a.log)


if __name__ == "__main__":
    sys.exit(main())
