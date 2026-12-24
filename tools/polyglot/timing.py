"""Static control-flow and cycle-exact timing analyzer for Polyglot programs.

Builds the instruction CFG (respecting .wrap / .wrap_target and blocking
wait/push/pull boundaries), checks jump bounds and reachability, identifies
true loop headers via DFS back-edges, and verifies exact tick counts across
every deterministic path between loop headers.

SPDX-License-Identifier: Apache-2.0
"""
from functools import reduce
from math import gcd


def _decode_node(w, pc, n, wb, wt):
    op = (w >> 20) & 0xF
    a = w & 0x7FF
    ticks = 1 + ((w >> 11) & 31)
    is_sync = (op == 1) or (op == 4 and bool((a >> 8) & 1))
    fall = wb if pc == wt else pc + 1            # == n: runs off the end (an error)
    dynamic = False
    if op == 0:  # jmp
        cond = (a >> 7) & 0xF
        tgt = a & 0x7F
        succs = [tgt] if cond == 0 else [tgt, fall]
    elif op in (3, 5) and ((a >> 8) & 7) == 5:  # mov pc, ... / out pc, ...
        succs = []
        dynamic = True
    else:
        succs = [fall]
    return dict(pc=pc, op=op, ticks=ticks, is_sync=is_sync,
                succs=succs, dynamic=dynamic)


def analyze(prog, clock_hz=50_000_000):
    """Return a structured static timing report for an assembled Program."""
    n = len(prog.words)
    wb = prog.wrap_bot if prog.wrap_bot is not None else 0
    wt = prog.wrap_top if prog.wrap_top is not None else max(0, n - 1)
    clkdiv = max(1, prog.cfg["clkdiv"])

    nodes = [_decode_node(w, i, n, wb, wt) for i, w in enumerate(prog.words)]
    errors = []
    warnings = []

    # 1. Check jump bounds
    for nd in nodes:
        for s in nd["succs"]:
            if s == n and nd["pc"] == n - 1 and not (nd["op"] == 0 and prog.words[-1] & 0x7F == n):
                errors.append(f"pc {nd['pc']:02x}: execution runs off the end of the program")
            elif s >= n:
                errors.append(f"pc {nd['pc']:02x}: jump target {s:02x} out of range (len={n})")

    # 2. Reachability and true loop-header discovery (DFS back-edge targets)
    reach = set()
    headers = set()
    color = {}  # 1 = on active stack, 2 = finished

    def dfs_hdr(u):
        color[u] = 1
        reach.add(u)
        for v in nodes[u]["succs"]:
            if v >= n:
                continue
            if color.get(v, 0) == 0:
                dfs_hdr(v)
            elif color.get(v) == 1:
                headers.add(v)
        color[u] = 2

    if n > 0:
        dfs_hdr(0)
        if wb < n and wb not in reach:
            dfs_hdr(wb)

    dead = sorted(set(range(n)) - reach)
    if dead:
        warnings.append("unreachable pc(s): " + ", ".join(f"0x{x:02x}" for x in dead))

   # 3. Strongly connected components on the non-blocking subgraph
    # (separates true cyclic bit loops from one-time phase exits like EOP/idle)
    def det_reach(src):
        seen = set()
        st = [s for s in nodes[src]["succs"] if s < n]
        while st:
            u = st.pop()
            if u in seen or nodes[u]["is_sync"]:
                continue
            seen.add(u)
            st.extend(s for s in nodes[u]["succs"] if s < n)
        return seen

    reach_map = {u: det_reach(u) for u in range(n) if not nodes[u]["is_sync"]}
    scc_id = {}
    next_scc = 0
    for u in range(n):
        if u in scc_id or u not in reach_map:
            continue
        comp = {v for v in reach_map[u] if u in reach_map.get(v, ())}
        comp.add(u)
        for v in comp:
            scc_id[v] = next_scc
        next_scc += 1

    # 4. Map labels to PCs
    pc_labels = {}
    for name, pc in prog.labels.items():
        pc_labels.setdefault(pc, []).append(name)
    if wb not in pc_labels and n > 0:
        pc_labels[wb] = [".wrap_target"]

    # Keep only non-blocking loop headers that actually cycle in their SCC
    anchors = sorted(h for h in headers
                     if not nodes[h]["is_sync"] and h in reach_map.get(h, ()))
    anchor_set = set(anchors)

    # 5. Enumerate deterministic paths staying inside the same SCC
    loops = []
    for start in anchors:
        ticks_found = set()
        targets_hit = set()
        paths = 0
        my_scc = scc_id.get(start)

        def dfs_path(u, acc, visited):
            nonlocal paths
            if paths >= 128 or len(visited) >= 64:
                return
            for v in nodes[u]["succs"]:
                if v >= n or scc_id.get(v) != my_scc:
                    continue
                if v in anchor_set:
                    ticks_found.add(acc)
                    targets_hit.add(v)
                    paths += 1
                elif nodes[v]["is_sync"] or v in visited:
                    continue
                else:
                    dfs_path(v, acc + nodes[v]["ticks"], visited | {v})

        dfs_path(start, nodes[start]["ticks"], {start})
        if not ticks_found:
            continue
        ts = sorted(ticks_found)
        g = reduce(gcd, ts)
        lo, hi = ts[0], ts[-1]
        if lo == hi:
            status = "EXACT"
        elif g == lo and all(t % lo == 0 for t in ts):
            status = "EXACT_MULT"
        else:
            status = "SKEW"
            lbl = "/".join(pc_labels.get(start, [f"pc_{start:02x}"]))
            warnings.append(
                f"loop '{lbl}' (0x{start:02x}) has non-uniform "
                f"branch ticks {ts} (delta={hi - lo})"
            )
        slot_cyc = lo * clkdiv
        rate_hz = clock_hz / slot_cyc if slot_cyc else 0.0
        loops.append(dict(
            pc=start,
            label="/".join(pc_labels.get(start, [f"pc_{start:02x}"])),
            ticks=ts,
            base_ticks=lo,
            cycles=slot_cyc,
            rate_hz=rate_hz,
            status=status,
            targets=sorted("/".join(pc_labels.get(t, [f"pc_{t:02x}"])) for t in targets_hit),
        ))

    checks = check_directives(prog)
    for c in checks:
        if c["status"] in ("FAIL", "ERROR"):
            errors.append(f".timing {c['spec']}: {c['detail']}")
        elif c["status"] == "UNKNOWN":
            warnings.append(f".timing {c['spec']}: UNKNOWN ({c['detail']})")

    return dict(
        name=prog.name,
        checks=checks,
        words=n,
        clkdiv=clkdiv,
        clock_hz=clock_hz,
        wrap=(wb, wt),
        loops=loops,
        errors=errors,
        warnings=warnings,
    )

# ---------------------------------------------------------------------------
# `.timing` contracts.  A program may state timing it promises, e.g.
#
#   .timing period bit 8          every pass round the loop at `bit` takes 8 ticks
#   .timing exact start bit 8     start -> bit is always 8 ticks
#   .timing range a b 5 7         a -> b takes 5..7 ticks
#   .timing after getbyte start 8 8   from the *completion* of a blocking
#                                 instruction to the presentation of `start`
#   .timing react w 3             pin write at most 3 ticks after blocking `w` completes
#
# Time base: an instruction is *presented* when the previous one's 1+delay
# ticks are over; its side-set (and, if it does not stall, its main-op pin
# write) happens on that tick.  `exact/range/period` measure presentation to
# presentation and only follow stall-free paths: a path that reaches another
# blocking instruction (wait/pull/push/autopull/autopush) before the end
# point is dropped ("blocked"), since its length depends on the outside world.
#
# Results: PASS is sound for the stall-free paths (every branch outcome is
# treated as possible).  FAIL comes with a witness path, which may be
# infeasible when the branch conditions exclude it.  UNKNOWN: a data-dependent
# loop, a dynamic `mov pc`/`out pc`, the path cap, or no stall-free path.
# ---------------------------------------------------------------------------
PATH_CAP = 4096


def writes_pins(w, cfg):
    """True if the instruction can write pin values or directions when presented/executed."""
    op = (w >> 20) & 0xF
    f3 = ((w & 0x7FF) >> 8) & 7
    if (w >> 19) & 1 and cfg.get("side_cnt", 0):
        return True
    if op in (3, 5) and f3 in (0, 4) and cfg.get("out_cnt", 0):  # out / mov -> pins, pindirs
        return True
    if op == 7 and f3 in (0, 4) and cfg.get("set_cnt", 0):       # set -> pins, pindirs
        return True
    return False


def _has_side(w, cfg):
    return bool((w >> 19) & 1 and cfg.get("side_cnt", 0))


def _label_pc(prog, name, n):
    if name not in prog.labels:
        raise KeyError(f"unknown label '{name}'")
    pc = prog.labels[name]
    if pc >= n:
        raise KeyError(f"label '{name}' points past the last instruction")
    return pc


def _walk(nodes, n, src, start_t, is_end, restart_at_src=True, skip=frozenset()):
    """Enumerate stall-free paths from `src`.  `start_t` is the presentation
    time of the instruction after `src` relative to the reference point.
    Returns (times, blocked, unknown_reason, witnesses)."""
    times = {}
    blocked = 0
    unknown = []
    paths = [0]

    def visit(v, t, path):
        nonlocal blocked
        paths[0] += 1
        if paths[0] > PATH_CAP:
            if "path cap" not in unknown:
                unknown.append("path cap")
            return
        if v >= n:
            return
        if is_end(v):
            times.setdefault(t, path)
            return
        if restart_at_src and v == src:
            return                      # measurement restarts at the latest presentation of src
        if v in skip:
            return                      # declared error exit (`!label`): not measured
        if nodes[v]["dynamic"]:
            unknown.append(f"dynamic pc write at 0x{v:02x}")
            return
        if nodes[v]["blocking"]:
            blocked += 1
            return
        if v in path:
            unknown.append(f"data-dependent loop through 0x{v:02x}")
            return
        for s in nodes[v]["succs"]:
            visit(s, t + nodes[v]["ticks"], path + [v])

    for s in nodes[src]["succs"]:
        visit(s, start_t, [src])
    return times, blocked, unknown


def _decode_all(prog):
    n = len(prog.words)
    wb = prog.wrap_bot if prog.wrap_bot is not None else 0
    wt = prog.wrap_top if prog.wrap_top is not None else max(0, n - 1)
    nodes = [_decode_node(w, i, n, wb, wt) for i, w in enumerate(prog.words)]
    for nd in nodes:    # may stall: wait, blocking push/pull, and OUT/IN with autopull/autopush
        nd["blocking"] = (nd["is_sync"] or (nd["op"] == 3 and bool(prog.cfg.get("autopull")))
                          or (nd["op"] == 2 and bool(prog.cfg.get("autopush"))))
    return nodes


def blocking_pcs(prog):
    return {nd["pc"] for nd in _decode_all(prog) if nd["blocking"]}


def check_directives(prog):
    """Evaluate the program's `.timing` directives. Returns a list of result dicts."""
    n = len(prog.words)
    nodes = _decode_all(prog)
    clkdiv = max(1, prog.cfg["clkdiv"])
    out = []
    for kind, args, excl in getattr(prog, "timing", []):
        res = dict(kind=kind, spec=" ".join([kind] + [str(a) for a in args] + (["!" + "|".join(excl)] if excl else [])),
                   status="UNKNOWN", ticks=[], detail="", blocked=0)
        try:
            if kind in ("exact", "range", "period", "after"):
                if kind == "period":
                    a_name, = args[:1]
                    b_name = a_name
                    lo, hi = (args[1], args[1])
                elif kind == "exact":
                    a_name, b_name, lo = args
                    hi = lo
                else:
                    a_name, b_name, lo, hi = args
                a = _label_pc(prog, a_name, n)
                bs = {_label_pc(prog, x, n) for x in b_name.split("|")}
                skip = frozenset(_label_pc(prog, x, n) for x in excl)
                if kind != "after" and nodes[a]["blocking"]:
                    res["detail"] = f"'{a_name}' is a blocking instruction; use 'after' to measure from its completion"
                    out.append(res)
                    continue
                times, blocked, unknown = _walk(nodes, n, a, nodes[a]["ticks"],
                                                lambda v, bs=bs: v in bs, skip=skip)
                res["blocked"] = blocked
                res["ticks"] = sorted(times)
                bad = [t for t in times if not lo <= t <= hi]
                if bad:
                    res["status"] = "FAIL"
                    wpath = " -> ".join(f"0x{x:02x}" for x in times[bad[0]])
                    res["detail"] = (f"path takes {bad[0]} ticks, contract {lo}..{hi} (witness {wpath}; "
                                     f"may be infeasible)")
                elif unknown:
                    res["detail"] = "; ".join(sorted(set(unknown)))
                elif not times:
                    res["detail"] = "no stall-free path reaches the end point"
                else:
                    res["status"] = "PASS"
                    res["detail"] = f"{res['ticks']} ticks"
                    if not prog.cfg.get("clkfrac", 0):
                        res["detail"] += f" = {[t * clkdiv for t in res['ticks']]} clk"
                    if blocked:
                        res["detail"] += f"; {blocked} path(s) end in a blocking instruction (not measured)"
            elif kind == "react":
                a_name, bound = args
                a = _label_pc(prog, a_name, n)
                skip = frozenset(_label_pc(prog, x, n) for x in excl)
                if not nodes[a]["blocking"]:
                    res["detail"] = f"'{a_name}' is not a blocking instruction"
                    out.append(res)
                    continue
                cfg = prog.cfg
                words = prog.words

                def is_ev(v):
                    return writes_pins(words[v], cfg) and (not nodes[v]["blocking"] or _has_side(words[v], cfg))
                times, blocked, unknown = _walk(nodes, n, a, nodes[a]["ticks"], is_ev, restart_at_src=False, skip=skip)
                res["blocked"] = blocked
                res["ticks"] = sorted(times)
                if times and max(times) > bound:
                    res["status"] = "FAIL"
                    res["detail"] = f"latency up to {max(times)} ticks, contract <= {bound}"
                elif unknown:
                    res["detail"] = "; ".join(sorted(set(unknown)))
                elif not times:
                    res["detail"] = "no stall-free path reaches a pin write"
                else:
                    res["status"] = "PASS"
                    t = max(times)
                    res["detail"] = f"{res['ticks']} ticks"
                    w = words[a]
                    gpio_wait = ((w >> 20) & 0xF) == 1 and ((w >> 8) & 3) == 0
                    if gpio_wait and not prog.cfg.get("clkfrac", 0):
                        res["detail"] += (f"; input edge to pout: {t * clkdiv + 1}..{t * clkdiv + clkdiv} clk "
                                          f"(+1 to the pad)")
            else:
                res["detail"] = f"unknown .timing kind '{kind}'"
        except (KeyError, ValueError) as e:
            res["status"] = "ERROR"
            res["detail"] = e.args[0] if e.args else str(e)
        out.append(res)
    return out


def format_report(rep):
    """Format an analyze() dictionary into a concise terminal report."""
    lines = [
        f"{rep['name']}: {rep['words']}/128 words, clkdiv={rep['clkdiv']}, "
        f"wrap=0x{rep['wrap'][0]:02x}..0x{rep['wrap'][1]:02x} (@ {rep['clock_hz']/1e6:.1f} MHz)"
    ]
    if rep["loops"]:
        for lp in rep["loops"]:
            t_str = ",".join(str(t) for t in lp["ticks"])
            rate = lp["rate_hz"]
            rate_s = f"{rate/1e6:.3f} MHz" if rate >= 1e6 else f"{rate/1e3:.2f} kHz"
            lines.append(
                f"  [{lp['status']:10s}] {lp['label']:14s} (0x{lp['pc']:02x}): "
                f"ticks={{{t_str}}}  slot={lp['cycles']} cyc ({rate_s})"
            )
    else:
        lines.append("  (no deterministic non-blocking loops)")
    for c in rep.get("checks", []):
        lines.append(f"  [{c['status']:7s}] .timing {c['spec']}: {c['detail']}")
    for w in rep["warnings"]:
        lines.append(f"  WARN:  {w}")
    for e in rep["errors"]:
        lines.append(f"  ERROR: {e}")
    return "\n".join(lines)