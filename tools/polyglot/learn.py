"""Polyglot protocol learner: infer timing from edge_capture and synthesize .pga replay.

Takes (pin_state, 16-bit TIME) records captured by programs/edge_capture.pga,
unwraps timestamps, infers a base clock divider (timing quantum), and emits a
valid Polyglot assembly (.pga) program that replays the observed waveform.

SPDX-License-Identifier: Apache-2.0
"""
import math


def unwrap_records(recs):
    """Convert [(state, ts16), ...] into [(state, abs_cycle), ...]."""
    if not recs:
        return []
    out = [(recs[0][0], recs[0][1])]
    acc = recs[0][1]
    prev = recs[0][1]
    for state, ts in recs[1:]:
        dt = (ts - prev) & 0xFFFF
        acc += dt
        out.append((state, acc))
        prev = ts
    return out


def extract_segments(recs):
    """Return [(state, duration_cycles), ...] for all active segments after initial idle."""
    unwrapped = unwrap_records(recs)
    if len(unwrapped) < 2:
        return []
    # Skip initial startup idle record (index 0) and compute duration of each subsequent state
    segs = []
    for i in range(1, len(unwrapped) - 1):
        st = unwrapped[i][0]
        dt = unwrapped[i + 1][1] - unwrapped[i][1]
        if dt > 0:
            segs.append((st, dt))
    # Final state (held at end of capture)
    segs.append((unwrapped[-1][0], 0))
    return segs


def infer_quantum(durations, tol=4):
    """Infer the largest base tick quantum Q such that every duration is within
    +/- tol cycles of an integer multiple of Q."""
    durs = [d for d in durations if d > 0]
    if not durs:
        return 1
    d_min = min(durs)
    best_q = 1
    # Search candidate quanta from d_min down to 1
    for q in range(max(1, d_min + tol), 0, -1):
        ok = True
        for d in durs:
            k = max(1, round(d / q))
            if abs(d - k * q) > tol:
                ok = False
                break
        if ok:
            best_q = q
            break
    return best_q


def synthesize_replay(recs, name="learned_replay", out_base="uo0", n_pins=4, tol=4):
    """Synthesize a .pga program that replays the captured (state, ts16) waveform.

    Returns (pga_source_str, clkdiv, segments_in_ticks).
    """
    segs = extract_segments(recs)
    if not segs:
        raise ValueError("Not enough edge records to synthesize a replay program")

    durs = [dt for _, dt in segs[:-1]]
    clkdiv = infer_quantum(durs, tol=tol)
    tick_segs = [(st, max(1, round(dt / clkdiv))) for st, dt in segs[:-1]]
    final_state = segs[-1][0]

    lines = [
        f"; Auto-synthesized by polyglot.learn ({len(tick_segs)} active segments, clkdiv={clkdiv})",
        f".program {name}",
        f".clkdiv {clkdiv}",
        f".set    {out_base} {n_pins}",
        "    flag clr 0",
    ]
    for st, ticks in tick_segs:
        rem = ticks
        first = True
        while rem > 0:
            chunk = min(32, rem)
            dly = f" [{chunk - 1}]" if chunk > 1 else ""
            if first:
                lines.append(f"    set pins, {st}{dly}")
                first = False
            else:
                lines.append(f"    nop{dly}")
            rem -= chunk
    lines.append(f"    set pins, {final_state}")
    lines.append("    flag set 0")
    lines.append("done:")
    lines.append("    jmp done")
    return "\n".join(lines) + "\n", clkdiv, tick_segs + [(final_state, 0)]
