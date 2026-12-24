"""What onboard.py and esp32.py share: the chip behind the bridge, and how a test ends.

SPDX-License-Identifier: Apache-2.0
"""
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
if os.path.join(ROOT, "tools") not in sys.path:
    sys.path.insert(0, os.path.join(ROOT, "tools"))
from polyglot import host, timing  # noqa: E402
from polyglot.asm import assemble  # noqa: E402

F_CLK = 60_000_000


class Failed(Exception):
    pass


class Skipped(Exception):
    pass


def need(ok, what):
    if not ok:
        raise Failed(what)


def source(path, *changes):
    """A program of the repository, with other pins or another clock: (pattern, replacement), each of them once."""
    with open(os.path.join(ROOT, path)) as f:
        s = f.read()
    for a, b in changes:
        s, n = re.subn(a, b, s, count=1, flags=re.M)
        assert n == 1, f"{path}: {a}"
    return s


class Chip(host.Host):
    def __init__(self, link):
        super().__init__(link.xfer)
        self.link, self.on = link, 0
        need(self.chip_id() == host.CHIP_ID, "no chip there: is the board programmed, and the bridge on JA1..JA4?")
        self.stop()
        self.write(host.R_CTRL, 0xF000)
        self.write(host.R_LOOP, 0)
        self.write(host.R_FLAGS, 0)

    def run(self, core, src):
        """Give a core another program while the others work."""
        prog = assemble(src, f"core{core}")
        assert all(c["status"] == "PASS" for c in timing.check_directives(prog)), "a timing contract does not hold"
        self.on &= ~(1 << core)
        self.write(host.R_CTRL, self.on)
        self.load(prog, core)
        self.on |= 1 << core
        self.write(host.R_CTRL, self.on | 0x1110 << core)

    def halt(self, core):
        self.on &= ~(1 << core)
        self.write(host.R_CTRL, self.on)

    def push_all(self, core, words):
        """Words that the program must not have to wait for: it stands still until they are all in the FIFO."""
        self.write(host.R_CTRL, self.on & ~(1 << core))
        self.push(core, *words)
        self.write(host.R_CTRL, self.on)

    def rest(self):
        self.on = 0
        self.stop()
        self.write(host.R_CTRL, 0xF000)

    def fetch(self, core, n, patience=2.0):
        """n words out of an RX FIFO, which is filled faster than the bridge empties it."""
        out, tries = [], 0
        while len(out) < n:
            k = min(128, n - len(out))
            got = [w & 0xFFFF for w in host.parse_read(self.xfer(host.read_frame(host.creg(core, host.R_FIFO), k)), k) if w >> 23]
            out += got
            tries = 0 if got else tries + 1
            need(tries * 0.004 < patience, f"{len(out)} of {n} words came")
        return out

    def talk(self, core, words, n, patience=2.0):
        """Words into the TX FIFO as it has room, and n words out of the RX FIFO."""
        words, out, tries = list(words), [], 0
        while words or len(out) < n:
            moved = False
            if words and not self.tx_full(core):
                self.push(core, words.pop(0))
                moved = True
            w = self.pop(core)
            if w is not None:
                out.append(w)
                moved = True
            tries = 0 if moved else tries + 1
            need(tries * 0.008 < patience, f"{len(out)} of {n} words came")
        return out


def run_tests(chip, tests, names, tail=lambda: None):
    """Run some of the tests ({name: function(chip, log)}).  Returns [dict(test=, result=, what= ...)]."""
    results = []
    for name in names:
        log = {}
        try:
            how, what = "PASS", tests[name](chip, log)
        except (Failed, Skipped) as e:
            how, what = type(e).__name__.upper()[:4], str(e)
        chip.rest()
        tail()
        print(f"{how:4}  {name}: {what}", flush=True)
        results.append(dict(test=name, result=how, what=what, time=time.strftime("%Y-%m-%d %H:%M:%S"), **log))
    return results


def finish(results, path):
    if path:
        with open(path, "w") as f:
            json.dump(results, f, indent=1)
        print(f"written to {path}")
    return 0 if all(r["result"] != "FAIL" for r in results) and any(r["result"] == "PASS" for r in results) else 1
