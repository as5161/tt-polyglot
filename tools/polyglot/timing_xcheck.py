"""Cross-check the static `.timing` verdicts against the cycle-accurate model.

The static checker (timing.py) says what every stall-free path through a
program must take.  This module runs the program on the model (sim.py),
records when each instruction is presented and when it completes, and checks
that every interval the model produces is one the static analysis allowed.
A mismatch in either direction means the checker or the model is wrong.

SPDX-License-Identifier: Apache-2.0
"""
from .run import Bus, load
from .sim import Cluster, Core


def observe(prog, cycles, pushes=(), core=0, pins=0):
    """Run `prog` on `core` and return dict(pres=[(t, pc)], done=[(t, pc)], stall=[t])
    with t in system clock cycles since enable.  A presentation is the first tick
    an instruction is at the head; `done` is the tick it executes (after any stall)."""
    m = Cluster(aw=8)
    bus = Bus(m)
    load(bus, prog, core, 0)
    for w in pushes:
        bus.cyc(1, 0, 0x80 + 8 * core + 5, w)
    bus.pins = pins
    st = dict(cyc=0, fresh=True, pres=[], done=[], stall=[])
    target = m.cores[core]
    orig_commit, orig_cycle = Core.commit, Cluster.cycle

    def commit(self, s, pc_we, pc_wdata, restart):
        if self is target and s["go"] and not s["ev"]:
            if st["fresh"]:
                st["pres"].append((st["cyc"], self.pc))
                st["fresh"] = False
            if s["active"]:
                st["done"].append((st["cyc"], self.pc))
                st["fresh"] = True
            else:
                st["stall"].append(st["cyc"])
        return orig_commit(self, s, pc_we, pc_wdata, restart)

    def cycle(self, *a, **k):
        st["cyc"] += 1
        return orig_cycle(self, *a, **k)

    Core.commit, Cluster.cycle = commit, cycle
    try:
        bus.cyc(1, 0, 0xA0, (1 << core) | (1 << (4 + core)) | (1 << (8 + core)))
        st["cyc"] = 0
        for _ in range(cycles):
            bus.cyc()
    finally:
        Core.commit, Cluster.cycle = orig_commit, orig_cycle
    return st


def _intervals(obs, a, b, from_done, blocking=frozenset()):
    """Cycle deltas from the start point at pc `a` to the next presentation of pc `b`,
    over stretches that do not pass through `a` again (a != b), contain no stall and
    present no blocking instruction in between (the static analysis does not measure those)."""
    starts = obs["done"] if from_done else obs["pres"]
    pres = obs["pres"]
    out = []
    for t0, pc in starts:
        if pc != a:
            continue
        for t1, pc1 in pres:
            if t1 <= t0:
                continue
            if pc1 == b:
                if not any(t0 < ts < t1 for ts in obs["stall"]) and not any(
                        t0 < tp < t1 and pcp in blocking for tp, pcp in pres):
                    out.append(t1 - t0)
                break
            if pc1 == a and a != b:
                break      # restart at the latest presentation of a
    return out


def check(prog, obs):
    """Compare observed intervals with the static verdicts.  Returns (n_checked, problems)."""
    from .timing import blocking_pcs, check_directives
    blocking = blocking_pcs(prog)
    clkdiv = max(1, prog.cfg["clkdiv"])
    problems, checked = [], 0
    for res, (kind, args, _x) in zip(check_directives(prog), prog.timing):
        if kind == "react":
            continue
        a, b = prog.labels[args[0]], prog.labels[args[1] if kind != "period" else args[0]]
        got = _intervals(obs, a, b, from_done=(kind == "after"), blocking=blocking)
        if res["status"] != "PASS":
            problems.append(f"{res['spec']}: static verdict {res['status']}")
            continue
        allowed = {t * clkdiv for t in res["ticks"]}
        for d in got:
            checked += 1
            if d not in allowed:
                problems.append(f"{res['spec']}: model measured {d} clk, static analysis allows {sorted(allowed)}")
                break
        if not got:
            problems.append(f"{res['spec']}: never observed in the run (stimulus too short?)")
    return checked, problems


def react_latency(prog, wait_label, phases=None, limit=600, warm=80):
    """Cycles from the input edge that releases the blocking `wait gpio` at `wait_label`
    to the first change of the cluster pin outputs, over input phases.  The wait must
    be the program's first blocking instruction.  Returns (min, max)."""
    pc = prog.labels[wait_label]
    w = prog.words[pc]
    pol, idx = (w >> 10) & 1, (w >> 0) & 31
    clkdiv = max(1, prog.cfg["clkdiv"])
    lats = []
    for ph in (range(2 * clkdiv + 1) if phases is None else phases):
        m = Cluster(aw=8)
        bus = Bus(m)
        load(bus, prog, 0, 0)
        bus.pins = 0 if pol else (1 << idx)
        bus.cyc(1, 0, 0xA0, 1 | (1 << 4) | (1 << 8))
        for _ in range(warm + ph):
            bus.cyc()
        before = (m.pout, m.poe)
        bus.pins = (1 << idx) if pol else 0
        for t in range(1, limit):
            bus.cyc()
            if (m.pout, m.poe) != before:
                lats.append(t)
                break
    return min(lats), max(lats)
