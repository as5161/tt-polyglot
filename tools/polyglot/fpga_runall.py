"""Run every board job in fpga/basys3/runall.json on the Basys 3 and compare
each core's RX words (and FLAGS) with the golden model's.

The jobs come from fpga/basys3/make_runall.py: the protocol cases from
test/sigrok that need only jumpers and pull-ups. Jobs are grouped by wiring;
before each group the script prints the jumpers to fit and waits for Enter.

    pip install pyserial
    python tools/polyglot/fpga_runall.py --port COM5              # everything
    python tools/polyglot/fpga_runall.py --list                   # wiring groups only
    python tools/polyglot/fpga_runall.py --only uart,dmx --port COM5

Exit status 0 when every job that ran matched. Results also go to
fpga/basys3/runall_results.txt.

SPDX-License-Identifier: Apache-2.0
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from polyglot import asm, host  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
JOBS = os.path.join(ROOT, "fpga", "basys3", "runall.json")
OUT = os.path.join(ROOT, "fpga", "basys3", "runall_results.txt")


def wiring_key(j):
    return (tuple(j["wires"]), tuple(j["pullups"]))


def groups(jobs):
    g = {}
    for j in jobs:
        g.setdefault(wiring_key(j), []).append(j)
    return sorted(g.items(), key=lambda kv: (len(kv[0][0]), kv[0]))


def show_wiring(key):
    wires, pulls = key
    print("  Remove every jumper and pull-up from JA7-JA10, JB and JC, then fit:")
    for w in wires or ["(no jumpers)"]:
        print(f"    jumper  {w}")
    for p in pulls:
        print(f"    pull-up 4.7k-10k from {p} to 3.3 V (Pmod pin 6 or 12)")


CLEAR_PINDIRS = [asm.assemble(".program clr_a\n.set uio0 5\n    set pindirs, 0\n", "clr_a"),
                 asm.assemble(".program clr_b\n.set uio5 3\n    set pindirs, 0\n", "clr_b")]


def run_job(pg, j, verbose):
    pg.stop()
    pg.write(host.R_CTRL, 0xF000)          # clear every FIFO
    # Pin directions outlive stop/load and a program's `set pindirs` only
    # touches its own pins: start every job with every uio pin an input on
    # every core, as the golden model does.
    for core in range(4):
        for clr in CLEAR_PINDIRS:
            pg.load(clr, core, 0)
            pg.exec(core, clr.relocated(0)[0])
    pg.write(host.R_LOOP, j["loop"])
    pg.write(host.R_FLAGS, 0)
    mask = 0
    for c in j["cores"]:
        if c["src"] is None:                # unchanged program: load it from its file
            prog = asm.load_file(os.path.join(ROOT, c["label"]))
        else:
            prog = asm.assemble(c["src"], os.path.splitext(os.path.basename(c["label"].split()[0]))[0])
        pg.load(prog, c["core"], c["origin"])
        mask |= 1 << c["core"]
    for core, words in j["push"].items():
        pg.push(int(core), *words)
    pg.enable(mask, restart=True, divsync=True)
    time.sleep(j["wait"])
    pg.stop()
    flags = pg.read(host.R_FLAGS) & 0xFF
    got = {}
    for core in range(4):
        rx = []
        while len(rx) < 16:
            w = pg.pop(core)
            if w is None:
                break
            rx.append(w)
        if rx:
            got[str(core)] = rx
    ok = got == j["expect"] and flags == j["flags"]
    lines = []
    if not ok or verbose:
        for core in sorted(set(got) | set(j["expect"])):
            g, e = got.get(core, []), j["expect"].get(core, [])
            mark = "  " if g == e else "!!"
            lines.append(f"    {mark} core {core} RX got {[hex(w) for w in g]} want {[hex(w) for w in e]}")
        if flags != j["flags"]:
            lines.append(f"    !! FLAGS got {flags:#04x} want {j['flags']:#04x}")
    return ok, lines


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--port", default=os.environ.get("POLYGLOT_PORT", "COM5"))
    ap.add_argument("--only", default="", help="comma-separated substrings of job names")
    ap.add_argument("--list", action="store_true", help="print the wiring groups and exit")
    ap.add_argument("--yes", action="store_true", help="don't stop for wiring changes")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    data = json.load(open(JOBS))
    jobs = data["jobs"]
    if args.only:
        keys = [k.strip() for k in args.only.split(",") if k.strip()]
        jobs = [j for j in jobs if any(k in j["name"] for k in keys)]
    gs = groups(jobs)

    if args.list:
        for n, (key, js) in enumerate(gs, 1):
            print(f"Group {n}: {', '.join(j['name'] for j in js)}")
            show_wiring(key)
        print(f"\n{len(jobs)} jobs in {len(gs)} wiring groups; "
              f"{len(data['skipped'])} cases need more than jumpers (see runall.json 'skipped').")
        return 0

    import serial                                   # only needed on the bench
    from fpga_run import ESP32Bridge  # noqa: E402  (same directory)
    _ = serial
    bridge = ESP32Bridge(args.port)
    results = []
    try:
        pg = host.Host(bridge.xfer)
        cid = pg.chip_id()
        assert cid == host.CHIP_ID, f"Bad Chip ID: {cid:#x} (bridge or bitstream?)"
        print(f"Connected to Polyglot (ID {cid:#08x})\n")
        for n, (key, js) in enumerate(gs, 1):
            print(f"Group {n}/{len(gs)}: {', '.join(j['name'] for j in js)}")
            show_wiring(key)
            if not args.yes:
                input("  Press Enter when wired (Ctrl-C to stop) ")
            for j in js:
                try:
                    ok, lines = run_job(pg, j, args.verbose)
                except Exception as e:          # keep going: one bad job must not hide the rest
                    ok, lines = False, [f"    !! {e!r}"]
                tag = "PASS" if ok else "FAIL"
                print(f"  {tag} {j['name']}")
                for ln in lines:
                    print(ln)
                results.append((j["name"], tag, lines))
            print()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        bridge.close()

    npass = sum(1 for _, t, _ in results if t == "PASS")
    summary = f"{npass}/{len(results)} board jobs match the golden model ({len(jobs)} selected)"
    print(summary)
    with open(OUT, "w") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M") + "  " + summary + "\n")
        for name, tag, lines in results:
            f.write(f"{tag} {name}\n" + "".join(ln + "\n" for ln in lines))
    print(f"results -> {os.path.relpath(OUT, ROOT)}")
    return 0 if npass == len(results) == len(jobs) else 1


if __name__ == "__main__":
    sys.exit(main())
