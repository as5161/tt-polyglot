# Physical design: how Polyglot reached 76.6 MHz

The tapeout is gds run [51598709603](https://github.com/as5161/tt-polyglot/actions/runs/51598709603) on main `a778560`. The RTL and the constraints are those of
v3.3 (`147061b`, run 48688253512). Tiny Tapeout's action moved from LibreLane 3.1.0rc1 to 3.1.0 in between: the netlist has the same logic cells and
connections, one antenna diode fewer, one elsewhere, and other filler cells next to them. The numbers are in the table at the end, and
every run that led there is in [verification-log.md](verification-log.md#physical-evolution-and-closed-gds-results).

Moving from a shared flop-based IMEM (v1) to four dedicated IHP `256x32` SRAM
macros (v2) eliminated 768 instruction flops and their shared read muxes,
allowing 4 cores with 1,024 total instruction words to close cleanly on an 8x4
tile. The v2.1 features pushed routing over the edge (Metal3 72 %, 77 global-
routing overflows); area-oriented synthesis (`SYNTH_STRATEGY "AREA 0"`, no ABC
fanout buffering) plus a 6 ns post-CTS setup-repair margin brought it back to
Metal3 50 % and 2 overflows, with 27 % less wire. Timing repair on the
global-routing parasitics (`RUN_POST_GRT_RESIZER_TIMING`, off by default in
LibreLane) then won back the ~3 ns that real wires cost after CTS: slow-corner
setup slack +2.76 -> +5.63 ns and 50x more fast-corner hold margin, at +0.7 %
area, in a 54 min flow.

v2.2 then went after the clock itself. Most worst paths start at an SRAM
output (5.5 ns clock-to-output at the slow corner) and end in a register, so
the decode that sat between them was moved *into the SRAM*: the spare bits
[31:24] of every bank word now hold a predecode of the instruction (shift
amount and one-hot opcode class), written by the host interface, and the core
was restructured so that configuration-only terms (pin windows, autopush
thresholds) are computed before the late instruction bits arrive. Each
rewrite is proven formally equivalent to the core it replaces. With the flow
then asked for the real target (`CLOCK_PERIOD` 14.29 ns, small repair
margins), the worst case went from 19.37 ns to **14.20 ns: 51.6 -> 70.4 MHz
at 1.08 V / 125 C**, for +5.7 % cells.

v2.3 removed the next wall. At 75 MHz every failing path still ran from an
SRAM output, through that core's OUT/SET logic, across the die into the one
shared pin register that merges the four cores' pin writes (the SRAMs sit up
to 1.3 mm apart). Each core's writes are now registered next to the core, and
the pin state is formed from those registers and the previous state, so the
pins change on exactly the same cycles as before (proven by k-induction, and
checked against the golden model every cycle). On the same 75 MHz probe the
post-routing slack went from -1.26 to -0.48 ns and the hold-fix buffers from
2,133 to 15; the worst case is now **13.63 ns: 73.4 MHz at 1.08 V / 125 C**.

v3.0 added the per-core **Universal PHY Line Coding Unit (LCU)** (NRZ, NRZI,
Manchester, BMC, programmable bit-stuffing/unstuffing, and differential drive)
plus **32-bit CRC** support (`CRC_WIDE`, `POLY_HI`, `CRC_HI`) while keeping
timing closed at `13.70 ns`: slow-corner worst path **13.60 ns (73.5 MHz at
1.08 V / 125 C)** with zero DRC, LVS, antenna, setup, hold, or max-cap
violations.

v3.2 (toolchain move to LibreLane 3.1.0.dev8) first cost 0.07 ns at 13.70 ns (-0.069 ns, 4 endpoints). Setting `MAX_TRANSITION_CONSTRAINT` to 0.75 ns forced the resizer to fix the 1.84 ns-slew nets on the SRAM-to-OUT-shifter path, and timing closed at 13.33 ns, but with only +0.009 ns of fast-corner hold. Raising `GRT_RESIZER_HOLD_SLACK_MARGIN` to 0.1 gave the v3.2 sign-off: worst path 13.255 ns (75.4 MHz at 1.08 V / 125 C), setup slack +0.075 ns (slow corner), hold slack +0.067 ns (fast corner), run 47967566155.

v3.3 is main `147061b` (same constraints, LibreLane 3.1.0rc1 from the TT action, and a one-line declaration-order fix in `pg_cluster.v`), gds run 48688253512: worst path **13.063 ns (76.6 MHz at 1.08 V / 125 C)**, setup slack **+0.267 ns** (slow) / +5.193 ns (typ), hold slack **+0.069 ns** (fast) / +0.248 / +0.532 ns (typ / slow), 0 setup or hold violations in any corner, DRC / LVS / antenna **0 / 0 / 0**, 34,418 standard cells + 4 SRAM macros, 19.7 mW (typ), `gl_test`, `precheck` and the RTL-vs-netlist lock-step (`gl_lockstep`, run 48709498902) green.

The tapeout, v3.5:

| metric | post-PnR result (tapeout netlist, gds run 51598709603, LibreLane 3.1.0) |
|---|---|
| DRC / LVS / antenna violations | **0 / 0 / 0** (307 antenna cells, 81 diodes) |
| standard cells + macros | 34,417 cells + 4 SRAM macros (`55.6%` utilization, `46.9%` stdcell, 2,329 sequential) |
| setup slack @ 13.33 ns (slow 1.08 V / 125 C) | **+0.280 ns**: the worst path needs 13.050 ns (**76.6 MHz** worst case; typ 1.20 V / 25 C: **+5.208 ns**; fast: +8.028 ns) |
| hold slack (fast / typ / slow) | **+0.071** / **+0.247** / **+0.539 ns** (0 hold violations) |
| max-cap / max-slew / max-fanout violations | **0** / **7** slow, 1 typ, 1 fast / **1** (a reported, not failing, check: Tiny Tapeout does not count them) |
| total power (typ, at the 75 MHz sign-off clock) | **19.7 mW** |
| waived checks, disclosed | 424 power-grid connectivity reports (276 VPWR, 148 VGND) from OpenROAD's PSM, which does not see the SRAM supply stripes added by `Project.ExtendPowerStripes` (`ERROR_ON_PDN_VIOLATIONS: 0`; the SRAM supplies are proven connected by LVS and the precheck); 188 Magic "illegal overlap" reports at the SRAM macro boundaries (`ERROR_ON_ILLEGAL_OVERLAPS: 0`; KLayout DRC is clean); 1 disconnected pin (not critical) |

Clock: `info.yaml` declares **60 MHz**, the board clock Tiny Tapeout has
confirmed, which leaves **3.62 ns** of setup margin at the slow corner (the
tapeout netlist closes at 76.6 MHz). The example programs quote `clkdiv` values for 60 MHz.

See [verification-log.md](verification-log.md) for the full routing and
signal-integrity closure history.
