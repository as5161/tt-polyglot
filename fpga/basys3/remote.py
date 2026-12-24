"""Teach the board a remote control, then let the board press its buttons.

    python fpga/basys3/remote.py --port COM5 [--log remote.json]
    python3 fpga/basys3/remote.py --sim build/rtl       # the same with the chip's RTL and recorded remotes

An infrared receiver (TSOP38238 or the like) is on ui3 = JA10, an infrared LED
with 150 ohms to ground on uo3 = JC4.  Press a button of any remote: core 1 has
recorded the edges, the PC finds the coding from them (tools/polyglot/learn.py;
no protocol is known beforehand), writes a program for core 3 and checks its
timing contracts.  Core 3 then says the message on uo2 the way a receiver shows
it, and core 2 (ir_carrier.pga) turns it into bursts of 38 kHz on the LED.  Core 1
listens to that too: if the receiver can see the LED, the chip hears itself, and
what it hears has to be the same message.

The ESP32 needs the sketch of fpga/esp32_bridge from 24 Dec 2026 or later: it
fetches the edges by itself, because a PC answers too slowly.

SPDX-License-Identifier: Apache-2.0
"""
import argparse
import json
import os
import sys
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from polyglot import host, learn, timing  # noqa: E402
from polyglot.asm import assemble  # noqa: E402

EAR, LED, MOUTH = 1, 2, 3                         # cores
TICK = 60                                         # the recorder's: 1 us, runs up to 65 ms


def source(path):
    with open(os.path.join(ROOT, path)) as f:
        return f.read()


class Board:
    """The chip behind the ESP32 bridge."""

    def __init__(self, port):
        from polyglot.fpga_run import ESP32Bridge
        self.bridge = ESP32Bridge(port)
        self.xfer = self.bridge.xfer

    def record(self, fifo, wait, quiet, first):
        """The words that come out of a FIFO: from the SPI frame `first` on, for up to `wait` ms until one
        comes, and until none has come for `quiet` ms."""
        s = self.bridge.ser
        s.timeout = (wait + quiet) / 1000 + 8
        b = b"\xff\xff" + b"".join(x.to_bytes(2, "big") for x in (fifo, wait, quiet, len(first))) + first
        s.write(b)
        n = s.read(2)
        if len(n) != 2:
            raise SystemExit("the bridge does not answer: flash fpga/esp32_bridge/esp32_bridge.ino again")
        n = int.from_bytes(n, "big")
        w = s.read(3 * n)
        s.timeout = 2
        return [int.from_bytes(w[i:i + 3], "big") & 0xFFFF for i in range(0, len(w), 3)]


class Remote:
    def __init__(self, link, carrier=38.0):
        self.link, self.pg = link, host.Host(link.xfer)
        if self.pg.chip_id() != host.CHIP_ID:
            raise SystemExit("no chip there: is the board programmed and the bridge connected?")
        self.pg.write(host.R_CTRL, 0xF000)
        self.pg.write(host.R_LOOP, 0)
        self.on, self.p, self.src = 0, None, None
        self.run(EAR, source("tools/polyglot/run_capture.pga").replace(".clkdiv  15", f".clkdiv  {TICK}"))
        self.run(MOUTH, ".program rest\n.side uo2 1\nx:\n jmp x side 1\n")          # high is quiet: only then the LED may start
        self.run(LED, source("fpga/basys3/ir_carrier.pga").replace(".clkdiv  526", f".clkdiv  {round(20000 / carrier)}"))

    def run(self, core, src):
        """Give a core another program while the others work."""
        prog = assemble(src, f"core{core}")
        self.on &= ~(1 << core)
        self.pg.write(host.R_CTRL, self.on)
        self.pg.load(prog, core)
        self.on |= 1 << core
        self.pg.write(host.R_CTRL, self.on | 0x1110 << core)

    def listen(self, wait=15000, first=b""):
        """What the receiver shows until it has been quiet for a quarter of a second: [(level, clocks)]."""
        while self.pg.pop(EAR) is not None:
            pass
        w = self.link.record(host.creg(EAR, host.R_FIFO), wait, 250, first)
        return [(1, None)] + learn.capture_runs([0, *w], TICK) if w else []

    def hear(self, runs):
        """A message in the protocol known so far, or in a new one: [(frame, rest, header, bits)]."""
        if self.p and (said := self.p.read(runs)):
            return said
        why = None
        for before in ([self.p.frames] if self.p else []) + [()]:       # one protocol for all buttons, if there is one
            try:
                p, said = learn.hear(runs, before)
                src = learn.write_program(p)
                con = timing.check_directives(assemble(src, "learned"))
                assert con and all(c["status"] == "PASS" for c in con), "a timing contract does not hold"
                self.p = p
                return said
            except Exception as e:
                why = why or e
        raise ValueError(why)

    def send(self, said):
        """Say a message.  Returns what core 1 heard of it, or None if it is too long to wait in the FIFO."""
        src = learn.write_program(self.p)
        if src != self.src:
            self.run(MOUTH, src)
            self.src = src
        words = [w for _, _, h, b in said if b is not None for w in learn.host_words(self.p, b, h)]
        if len(words) <= 9:
            return self.listen(1000, host.write_frame(host.creg(MOUTH, host.R_FIFO), words))
        while words:
            if not self.pg.tx_full(MOUTH):
                self.pg.push(MOUTH, words.pop(0))
        return None


def told(said):
    """The data of a message, every different frame once."""
    out = []
    for _, _, _, b in said:
        if b and (t := f"{len(b)} bits {int(''.join(map(str, b)), 2):0{(len(b) + 3) // 4}X}") not in out:
            out.append(t)
    return ", ".join(out)


class Sim:
    """The same link to the chip's RTL, and the air: the receiver sees recorded remotes and the LED."""

    def __init__(self, lib):
        sys.path.insert(0, os.path.join(ROOT, "test", "rtl"))
        import rtl_bench as rb
        rb.open_lib(lib)
        self.plan, self.lit = [], -1 << 40
        self.b = rb.ChipBench(stim=self)
        self.b._started = True

    def __call__(self, t):
        if self.b.m.pout >> 11 & 1 if hasattr(self, "b") else 0:
            self.lit = t
        while len(self.plan) > 1 and self.plan[1][0] <= t:
            self.plan.pop(0)
        mark = self.plan and self.plan[0][0] <= t and self.plan[0][1] or t - self.lit < 2000
        return {19: 0 if mark else 1}

    def next_change(self, t):
        after = [x for x, _ in self.plan[:2] if x > t] + ([self.lit + 2000] if self.lit + 2000 > t else [])
        return min(after, default=1 << 62)

    def press(self, d):
        """A button of a real remote: [mark, space, mark ...] in microseconds."""
        t = self.b.t + 600_000
        self.plan = []
        for i, x in enumerate(d):
            self.plan.append((t, 1 - (i & 1)))
            t += min(x, 70_000) * 60
        self.plan.append((t, 0))

    def xfer(self, data):
        return self.b._frame(data)

    def record(self, fifo, wait, quiet, first):
        if first:
            self.xfer(first)
        out, last, limit = [], self.b.t, wait
        while self.b.t - last < limit * 60_000:
            r = host.parse_read(self.xfer(host.read_frame(fifo, 1)), 1)[0]
            if r >> 23:
                out.append(r & 0xFFFF)
                last, limit = self.b.t, quiet
            else:
                self.b._adv(6000)
        return out


def simulate(lib, names):
    """Recorded remotes in front of the simulated board."""
    with open(os.path.join(ROOT, "playground", "remotes.json")) as f:
        examples = json.load(f)
    bad = 0
    for x in examples:
        if names and not any(n.lower() in x["name"].lower() for n in names):
            continue
        air = Sim(lib)
        r = Remote(air)
        air.press(x["raw"])
        said = r.hear(r.listen())
        runs = r.send(said)
        if runs is None:                                       # a long one: the PC feeds the FIFO, nobody listens
            print(f"sent  {x['name']}: {told(said)}")
            continue
        again = r.p.read(runs) if runs else []
        ok = [b for *_, b in said if b is not None] == [b for *_, b in again or []]
        bad += not ok
        print(f"{'PASS ' if ok else 'FAIL '} {x['name']}: {told(said)}; the chip heard itself say {told(again or [])}", flush=True)
    return 1 if bad else 0


def main():
    ap = argparse.ArgumentParser(description="Teach the board a remote control")
    ap.add_argument("--port", default=os.environ.get("POLYGLOT_PORT", "COM5"))
    ap.add_argument("--carrier", type=float, default=38.0, help="kHz")
    ap.add_argument("--log", help="write everything heard and sent to this JSON file")
    ap.add_argument("--sim", metavar="LIB", help="the chip's RTL (test/rtl/build.sh) instead of the board")
    ap.add_argument("names", nargs="*", help="with --sim: which of the recorded remotes")
    a = ap.parse_args()
    if a.sim:
        return simulate(a.sim, a.names)
    r = Remote(Board(a.port), a.carrier)
    buttons, log = [], []

    def note(**x):
        log.append(dict(time=time.strftime("%Y-%m-%d %H:%M:%S"), **x))
        if a.log:
            with open(a.log, "w") as f:
                json.dump(log, f, indent=1)

    print("Enter: listen to a button.  A number: send that button.  q: quit.")
    while True:
        cmd = input("> ").strip().lower()
        if cmd == "q":
            return 0
        if cmd == "":
            print("Hold the remote in front of the receiver and press one button, shortly.")
            runs = r.listen()
            if not runs:
                print("Nothing heard.")
                continue
            old = r.p
            try:
                said = r.hear(runs)
            except ValueError as e:
                print(f"Not understood ({e}); once more?")
                note(heard=runs, error=str(e))
                continue
            if r.p is not old:
                print(f"New protocol: {r.p!r}")
                if old and r.p.frames[:len(old.frames)] != old.frames:
                    buttons = []                               # another remote
            buttons.append(said)
            print(f"Button {len(buttons)}: {told(said)}")
            note(button=len(buttons), protocol=repr(r.p), data=told(said), heard=runs)
        elif cmd.isdigit() and 0 < int(cmd) <= len(buttons):
            said = buttons[int(cmd) - 1]
            runs = r.send(said)
            again = r.p.read(runs) if runs else None
            same = again and [b for *_, b in again] == [b for *_, b in said if b is not None]
            print("Sent" + ("." if runs is None else "; the receiver did not see the LED." if not runs else
                            f"; heard it say {told(again) if again else 'something else'}: {'the same' if same else 'NOT the same'}."))
            note(sent=int(cmd), data=told(said), heard=runs, same=bool(same))


if __name__ == "__main__":
    sys.exit(main())
