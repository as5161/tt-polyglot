# Timing contracts (`.timing`)

A program can state the timing it promises, and `pgasm --check-timing` proves it
on the control-flow graph. The model (`tools/polyglot/sim.py`) is then run against
the same program to make sure the proof and the model agree
(`tools/polyglot/timing_xcheck.py`, `test/proto/test_timing_proof.py`).

```
.timing period bit 8            ; every pass round the loop at `bit` takes 8 ticks
.timing exact start bit 8       ; start -> bit is always 8 ticks
.timing range a b 5 7           ; a -> b takes 5..7 ticks
.timing after getb start 8 8    ; from the completion of blocking `getb` to `start`
.timing react w 3               ; pin write at most 3 ticks after blocking `w` completes
```

The end label of `exact`, `range` and `after` may be several, `b1|b2|...`: the
first one reached ends the measurement (`exact hl0 hl0|hl1|dl0|dl1 12`). Trailing
`!lbl|lbl` names error exits (`!serr|ferr`) whose paths are not measured.

Labels name instructions. Times are in **ticks** (`1 + delay` per instruction);
the report also gives system clocks (ticks x `clkdiv`).

## Time base

An instruction is *presented* when the previous one's `1 + delay` ticks are over.
Its side-set (and its main-op pin write, if it does not stall) happens on that
tick. `exact`, `range` and `period` measure presentation to presentation.
`after` and `react` start when a blocking instruction *completes*.

Only **stall-free paths** are measured. A path that reaches another blocking
instruction (`wait`, blocking `push`/`pull`, `out` with autopull, `in` with
autopush) before the end point is not measured: its length depends on the outside
world. The report says how many such paths there were.

## Verdicts

| verdict | meaning |
|---|---|
| PASS | every measured path meets the contract. Sound: every branch outcome is treated as possible |
| FAIL | some path does not; the witness path is printed. It may be infeasible if the branch conditions exclude it |
| UNKNOWN | a data-dependent loop between the end points, a dynamic `mov pc` / `out pc`, more than 4096 paths, or no stall-free path |
| ERROR | the directive itself is wrong (unknown label, wrong argument count) |

FAIL and ERROR make `pgasm --check-timing` exit 1; UNKNOWN is a warning
(an error with `--strict`).

## Reaction latency

`react` bounds ticks from the completion of a blocking `wait` to the first
instruction that writes a pin. For `wait ... gpio` the report also gives the
input-edge-to-`pout` latency in clocks: with `T` ticks and divider `d`,
**`T*d + 1 .. T*d + d`** (plus one clock to the pad, per `isa.md`). That formula is
checked against the model for every input phase (`test_timing_proof.py`).
It is not claimed for `wait ... pin/flag/match` or for fractional dividers.

## Contracts in the program library

61 of the 100 programs in `programs/` carry 100 contracts between them. Each
one states the protocol's own timing at 60 MHz (a UART bit of 520 clocks, a
1.5-bit start-to-sample delay, a CAN FD data bit of 30 clocks, a 100 us
quadrature step, an SD-card clock at 400 kHz...) as ticks x `.clkdiv`, with the
reason in a comment. CI (`verify.yaml`, job `asm`) assembles every program
with `--check-timing` and fails on any FAIL. Programs whose bit loops pass
through a blocking instruction (autopull, `wait`) have no stall-free path to
measure and are checked against decoders and device models instead
(`test/sigrok`).

## What this does not prove

Real-time behaviour of the outside world, stall durations, the contents of X/Y
(a `jmp x--` loop is UNKNOWN between its end points), or that a branch is
actually taken. The tick counts are about the program; the model cross-check ties
them to the RTL-equivalent model, and the RTL is proven against the model elsewhere
(`verification.md`).
