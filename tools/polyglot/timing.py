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
    fall = wb if pc == wt else (pc + 1) % n
    dynamic = False
    if op == 0:  # jmp
        cond = (a >> 7) & 0xF
        tgt = a & 0x7F
        succs = [tgt] if cond == 0 else [tgt, fall]
    elif op == 5 and ((a >> 8) & 7) == 5:  # mov pc, ...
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
            if s >= n:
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

    return dict(
        name=prog.name,
        words=n,
        clkdiv=clkdiv,
        clock_hz=clock_hz,
        wrap=(wb, wt),
        loops=loops,
        errors=errors,
        warnings=warnings,
    )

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
    for w in rep["warnings"]:
        lines.append(f"  WARN:  {w}")
    for e in rep["errors"]:
        lines.append(f"  ERROR: {e}")
    return "\n".join(lines)