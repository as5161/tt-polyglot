# Timing contracts (`.timing`)

A program states the timing it promises, and the assembler checks it on every
path of the program (`./pg asm prog.pga`). What that check takes for granted
about the chip, that an instruction takes `1 + delay` ticks and goes nowhere but where
the graph says, is then proved for this program on the RTL of the whole chip, in each of the
four cores, with the pins, the host and the other cores left free (`./pg prove prog.pga`,
[verification.md](verification.md#programs-on-the-rtl)).

```
.timing period bit 8            ; every pass round the loop at `bit` takes 8 ticks
.timing exact start bit 8       ; start -> bit is always 8 ticks
.timing range a b 5 7           ; a -> b takes 5..7 ticks
.timing after getb start 8 8    ; from the moment a blocking `getb` gets through, to `start`
.timing react w 3               ; pin write at most 3 ticks after blocking `w` completes
```

The end label of `exact`, `range` and `after` may be several, `b1|b2|...`: the
first one reached ends the measurement (`exact hl0 hl0|hl1|dl0|dl1 12`). Trailing
`!lbl|lbl` names exits whose paths are not measured: error exits (`!serr|ferr`), or a normal way
out into a loop that waits for something.

Labels name instructions. Times are in **ticks** (`1 + delay` per instruction);
the report also gives system clocks (ticks x `clkdiv`).

## Time base

An instruction is *presented* when the previous one's `1 + delay` ticks are over.
Its side-set (and its main-op pin write, if it does not stall) happens on that
tick. `exact`, `range` and `period` measure presentation to presentation. They may end at a
blocking instruction, but not start at one: use `after`.

`after A B` starts on the tick on which the blocking instruction `A` gets through, so `A`'s own
`1 + delay` ticks count: `out pins, 1` followed by `jmp bit` is 2. `react` starts there too.
`pull ifempty` and `push iffull` count as blocking.

Only **stall-free paths** are measured. A path that reaches another blocking
instruction (`wait`, blocking `push`/`pull`, `out` with autopull, `in` with
autopush) before the end point is not measured: its length depends on the outside
world. The report says how many such paths there were.

## Verdicts

| verdict | meaning |
|---|---|
| PASS | every measured path meets the contract. Sound: every branch outcome is treated as possible |
| FAIL | some path does not; the witness path is printed. It may be infeasible if the branch conditions exclude it. A contract across a loop counted with `jmp x--` fails like this, on the path that goes round once: state the period and the entry, or unroll the loop |
| UNKNOWN | a data-dependent loop between the end points, a dynamic `mov pc` / `out pc`, more than 4096 paths, or no stall-free path. One branch into such a loop is enough: exclude it with `!label` |
| ERROR | the directive itself is wrong (unknown label, wrong argument count) |

CI accepts nothing but PASS (`pgasm --check-timing --require-pass --require-contract`).

With a fractional `.clkdiv` a contract is about ticks: where it lands in clocks moves by one from tick to tick.

## Reaction latency

`react` bounds ticks from the completion of a blocking `wait` to the first
instruction that writes a pin. For `wait ... gpio` the report also gives the
input-edge-to-`pout` latency in clocks: with `T` ticks and divider `d`,
**`T*d + 1 .. T*d + d`**. From pad to pad add 3 clocks: 2 for the input synchroniser and 1 for
the output register (`isa.md`). That formula is
checked against the model for every input phase (`test_timing_proof.py`).
It is not claimed for `wait ... pin/flag/match` or for fractional dividers.

## Contracts in the program library

**All 100 programs in `programs/` carry contracts: 225 in all, every one
PASS.** Each states the protocol's own timing at 60 MHz (a UART bit of 520
clocks, a 1.5-bit start-to-sample delay, a CAN FD data bit of 30 clocks, the
1 us E pulse of an HD44780, a 40-tick USB low-speed bit and the 80-tick bit
after a stuffed one...) as ticks x `.clkdiv`, with the reason in a comment.
CI (`verify.yaml`, job `asm`) runs every program (and the held-out ones in
`heldout/`) through

```
pgasm prog.pga --check-timing --require-pass --require-contract
```

which fails on FAIL, on **UNKNOWN**, and on a program with no contract.

Loops through blocking instructions are split at the blocking point instead of
being left unmeasured: a bit loop whose `out` autopulls is stated as two
contracts, `exact`/`after` from the bit to the `out` and from the `out`'s
completion back to the bit (`jtag_master`, `usb_ls_rx`, `spdif_tx`...). A
loop exit that is not a pass round the loop is excluded with `!label`
(`.timing period pre 4 !hdr`); every exclusion names the instruction where the
loop is left.

Writing the remaining contracts found three comment errors (no program bug):
`am2302_rx`'s start pulse is 32 x 32 us = 1.02 ms, not 1.06 ms; the HD44780
long wait is 256 x 32 ticks = 4.1 ms (plus the 40 us that follows, so the
4.1 ms minimum still holds), not 33 ticks; `apa102` holds CLK low for 4 ticks
at an LED boundary instead of 2 (harmless for APA102, now stated in the
contract).

### Cross-check against the model, for the whole library

`PG_TIMING_XCHECK=1 python3 test/sigrok/runner.py` records every core of every
bench while the 100 protocol cases run (`tools/polyglot/timing_xcheck.py`,
`Recorder`), counting time in the core's own ticks, so it is exact under
fractional dividers and the edge-sync DPLL. Every interval the model produces
between a contract's end points (on stall-free stretches, outside excluded
exits) must be one the static analysis allows. Result: **204 of the 205**
contracts of the 94 programs run on the shared bench are observed (646,796
intervals), **0 disagree**. The one not observed is the `hl1` CAN header entry
of `can_rx`; the 6 programs run by their own suites (`swd`, `dshot600`,
`edge_capture`, `eth_10baset_tx`, `usb_fs_rx`, `usb_ls_rx`) have their contracts
proven statically and their behaviour checked by their own device-model suites.
Negative control: adding one tick to every static result makes every observed
contract disagree.

## What this does not prove

Real-time behaviour of the outside world, stall durations, the contents of X/Y
(a `jmp x--` loop is UNKNOWN between its end points), or that a branch is
actually taken. The tick counts are about the program; the model cross-check ties
them to the RTL-equivalent model, and the RTL is proven against the model elsewhere
(`verification.md`).
