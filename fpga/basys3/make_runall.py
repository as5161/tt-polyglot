"""Build fpga/basys3/runall.json: every protocol case that can run on the
Basys 3 with jumpers only, with the RX words the golden model expects.

Each case in test/sigrok/cases*.py is run on the model with the Bench
recorded: which programs go on which cores (source text, after any patch the
case applies to a partner program), the words pushed to each TX FIFO, the
wired nets, and the RX words each core received. A bench becomes a board job
when it can be reproduced by `fpga_runall.py` exactly:

  * two or more cores (one core alone gives the board nothing to check
    without a logic analyser);
  * no external stimulus (`stim`): the board has no pattern generator;
  * every pushed word fits in the TX FIFO before the cores start (the bridge
    cannot keep a FIFO fed in real time). A case that pushes more is kept
    with its payload cut to the FIFO depth ("(cut)"): the RX words then come
    from the model, so the job is an exact board-vs-model check of the same
    programs, not the case's protocol check;
  * every RX word fits in the RX FIFO (the board drains it after the run);
  * the RX words do not change when the run is twice as long (the board runs
    longer than the model);
  * the RX words do not change with 2 or 3 clocks of input latency (the
    tt_um_polyglot input synchronisers, which the cluster model leaves out).

Nets become Pmod jumpers. Every uio net also gets a pull-up (the XDC enables
none, and the model reads an undriven uio pin as 1).

    python3 fpga/basys3/make_runall.py          # writes fpga/basys3/runall.json

sigrok-cli is not needed: decoding is stubbed, only the RX words are used.

SPDX-License-Identifier: Apache-2.0
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "test", "sigrok"))

from polyglot import bench  # noqa: E402

LAT_MAX_CYCLES = 600_000        # latency re-runs are cycle by cycle; skip longer jobs

# Pmod pin of each model pin (uio0..7 = 0..7, uo0..7 = 8..15, ui0..7 = 16..23)
PMOD = {}
for k, p in enumerate(["JB1", "JB2", "JB3", "JB4", "JB7", "JB8", "JB9", "JB10"]):
    PMOD[k] = p
for k, p in enumerate(["JC1", "JC2", "JC3", "JC4", "JC7", "JC8", "JC9"]):
    PMOD[8 + k] = p
for k, p in enumerate(["JA7", "JA8", "JA9", "JA10", "JC10"]):
    PMOD[16 + k] = p


def name(p):
    return ("uio%d" % p) if p < 8 else ("uo%d" % (p - 8)) if p < 16 else ("ui%d" % (p - 16))


# --- recording -------------------------------------------------------------
B = bench.Bench
REC = []
_init, _load, _push, _run, _start = B.__init__, B.load, B.push, B.run, B.start


def r_init(self, nets=(), stim=None, loop=0):
    _init(self, nets, stim, loop)
    self._rec = dict(nets=[[bench.pin(p) for p in n] for n in nets], stim=stim is not None,
                     loop=loop, loads=[], pushes=[[] for _ in range(4)], cycles=0,
                     late=False, fits=True, obj=self)
    REC.append(self._rec)


def r_load(self, core, prog, origin=0, patch=None):
    if isinstance(prog, str):
        path = os.path.join(ROOT, prog)
        if os.path.exists(path):
            src, label = open(path).read(), prog
        else:
            src, label = prog, "<inline>"
        if patch:
            src = patch(src)
            label += " (patched)"
    else:
        src, label = None, "<Program>"
    self._rec["loads"].append(dict(core=core, src=src, label=label, origin=origin))
    return _load(self, core, prog, origin, patch)


def r_push(self, core, *words):
    if getattr(self, "_started", False):
        self._rec["late"] = True
    self._rec["pushes"][core] += [w & 0xFFFF for w in words]
    return _push(self, core, *words)


def r_start(self):
    _start(self)
    if any(self.q):
        self._rec["fits"] = False


def r_run(self, cycles, *a, **k):
    self._rec["cycles"] += cycles
    return _run(self, cycles, *a, **k)


B.__init__, B.load, B.push, B.run, B.start = r_init, r_load, r_push, r_run, r_start
B.decode = lambda self, *a, **k: []


# --- replay with board differences -------------------------------------------
_raw_pins = B._pins


class LatBench(B):
    """Bench whose cores see every pin `lat` clocks late (input synchronisers)."""

    def __init__(self, nets, loop, lat):
        _init(self, nets, None, loop)
        self.lat = lat
        self.hist = {}
        self.first = None

    def _pins(self, ext=None):
        raw = _raw_pins(self, ext)
        if self.first is None:
            self.first = raw            # before the run: the pins as they were at start
        self.hist[self.t] = raw
        self.hist.pop(self.t - self.lat - 2, None)
        return self.hist.get(self.t - self.lat, self.first)


def replay(rec, cycles, lat=0):
    old = bench.FAST
    if lat:
        bench.FAST = False
        b = LatBench(rec["nets"], rec["loop"], lat)
    else:
        b = B.__new__(B)
        _init(b, rec["nets"], None, rec["loop"])
    try:
        for ld in rec["loads"]:
            _load(b, ld["core"], ld["src"], ld["origin"])
        for c in range(4):
            if rec["pushes"][c]:
                _push(b, c, *rec["pushes"][c])
        _start(b)
        b._started = True
        _run(b, cycles)
    finally:
        bench.FAST = old
    return [[w & 0xFFFF for w in r] for r in b.rx], b.m.flags


def tx_cap(rec, core):
    """TX capacity of `core` after its program loads (8 when .fifo_join tx)."""
    return 8 if rec["obj"].m.cores[core].cfg.fifo_join == 1 else 4


def rx_cap(rec, core):
    """RX capacity of `core` after its program loads (8 when .fifo_join rx)."""
    m = rec["obj"].m
    return 8 if m.cores[core].cfg.fifo_join == 2 else 4


def main():
    import runner
    cases = runner.load_cases()
    jobs, skipped = [], []
    for c in cases:
        REC.clear()
        try:
            c["fn"](None)
        except Exception as e:      # decode stubbed: some checks fail after the runs
            _ = e
        for i, rec in enumerate(REC):
            jname = c["name"] + (f"#{i + 1}" if len(REC) > 1 else "")
            cores = sorted({ld["core"] for ld in rec["loads"]})
            rx = [[w & 0xFFFF for w in r] for r in rec["obj"].rx]
            why = None
            if len(cores) < 2:
                why = "one core (needs a logic analyser)"
            elif rec["stim"]:
                why = "external stimulus"
            elif rec["late"] or not rec["fits"]:
                why = "TX words do not fit the FIFO before start"
            elif any(ld["src"] is None for ld in rec["loads"]):
                why = "program object, no source"
            elif any(len(rx[k]) > rx_cap(rec, k) for k in range(4)):
                why = "RX words overflow the FIFO"
            elif not any(w for r in rx for w in r):
                why = "no non-zero RX words"
            trunc = False
            if why == "TX words do not fit the FIFO before start" and len(cores) > 1 and not rec["stim"]:
                # same programs, payload cut to what the TX FIFOs hold: still an exact
                # board-vs-model check, though no longer the case's protocol check
                rec = dict(rec, pushes=[w[:tx_cap(rec, k)] for k, w in enumerate(rec["pushes"])])
                rx, _ = replay(rec, rec["cycles"])
                trunc, why = True, None
                if any(len(rx[k]) > rx_cap(rec, k) for k in range(4)):
                    why = "RX words overflow the FIFO"
                elif not any(w for r in rx for w in r):
                    why = "no non-zero RX words with the payload cut to the FIFO"
            if not why:
                base, flags = replay(rec, rec["cycles"])
                if base != rx:
                    why = "replay differs from the case"
                elif replay(rec, 2 * rec["cycles"])[0] != rx:
                    why = "RX changes with a longer run"
            lat_ok = None
            if not why and rec["cycles"] <= LAT_MAX_CYCLES:
                bad = [lat for lat in (2, 3) if replay(rec, rec["cycles"] + 200, lat)[0] != rx]
                lat_ok = not bad
                if bad:
                    why = f"RX changes with {bad} clocks of input latency"
            if why:
                skipped.append(dict(name=jname, why=why))
                continue
            wires, pullups = [], []
            for net in rec["nets"]:
                if len(net) > 1:
                    wires.append(" -- ".join(f"{PMOD[p]} ({name(p)})" for p in net))
                if any(p < 8 for p in net):
                    pullups.append(" / ".join(PMOD[p] for p in net if p < 8))
            jobs.append(dict(
                name=jname + (" (cut)" if trunc else ""), prog=c["prog"], what=c["what"],
                payload_cut=trunc,
                # src is null when the program is loaded unchanged from its file
                cores=[dict(core=ld["core"], label=ld["label"], origin=ld["origin"],
                            src=None if ld["label"] != "<inline>" and "(patched)" not in ld["label"]
                            else ld["src"]) for ld in rec["loads"]],
                push={str(k): v for k, v in enumerate(rec["pushes"]) if v},
                loop=rec["loop"], nets=[[name(p) for p in n] for n in rec["nets"]],
                wires=wires, pullups=pullups,
                wait=max(0.1, round(2 * rec["cycles"] / bench.F_CLK + 0.05, 3)),
                expect={str(k): v for k, v in enumerate(rx) if v},
                cycles=rec["cycles"], flags=flags, latency_checked=bool(lat_ok)))
    out = os.path.join(HERE, "runall.json")
    with open(out, "w") as f:
        json.dump(dict(jobs=jobs, skipped=skipped), f, separators=(",", ":"))
    print(f"{len(jobs)} board jobs, {len(skipped)} skipped -> {os.path.relpath(out, ROOT)}")
    for j in jobs:
        print(f"  {j['name']:<22} wires {j['wires'] or '-'}  pull-ups {j['pullups'] or '-'}")


if __name__ == "__main__":
    main()
