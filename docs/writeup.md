# Polyglot: competition write-up

## The idea

**A protocol is a program with a proven clock.** Polyglot has no protocol in
hardware. Four small processors (cores), each with its own 256-word SRAM bank,
move bits between pins and FIFOs at exact clock ticks. A protocol is a short
program, and the cycle on which each pin changes is fixed by the program text.

That last sentence is a property of the *hardware*, proved for *every*
program, not a property of the programs we happened to test. It is what makes
a programmable chip trustworthy for protocols that did not exist when it was
taped out, and the rest of the design follows from it:

* **Proved for any program** (SymbiYosys, unbounded k-induction, the
  instruction memory a free input): every instruction takes exactly
  `1 + delay` ticks; it can only be held up by a WAIT whose condition is not
  met, a full RX FIFO or an empty TX FIFO, which are the program's own
  synchronisation points; a held-up instruction has no side effect; and every
  delay tick counts down by exactly one.
* **Checked for each program before it runs**: `.timing` contracts in the
  source (`period bit 4`, `exact bit sck_trail 2`, ...) are proved by a static
  control-flow and cycle analysis (`pgasm --check-timing`): 225 contracts on
  all 100 programs, all proved, and CI rejects a program without one.
* **Judged from outside**: every program's pin trace is decoded by something
  that shares no code with Polyglot (sigrok, a decoder written from the
  spec, or a reactive device model), including protocols drawn at random
  after the hardware was frozen.

What software cannot do in time is in hardware, per core: a 16/32-bit serial
CRC fed by the shifts, a line-coding unit (NRZ, NRZI, Manchester, BMC,
bit-stuffing, differential drive), a 16.8 fractional divider with an edge-sync
DPLL, joinable FIFOs, side-set, open-drain and multi-pin `wait match`.

## 1. Architecture

* **4 cycle-exact cores**, 256 x 24-bit instructions each in an IHP `256x32`
  SRAM (the spare 8 bits hold a predecode of each instruction, written by the
  host, which is what lets the core close at 76.6 MHz).
* **Protocol-native datapath.** X/Y registers, 16-bit shift registers with
  autopush/autopull, joinable FIFOs (4+4, or 8 deep one way), side-set on up to
  3 pins with any instruction, open-drain mode, `wait match` on a multi-pin
  pattern, 8 inter-core flags and a free-running timer.
* **Host debug** over SPI (`ID 0x504702` at `0xA5`): load banks, start/stop,
  single-step, inject instructions, read registers and CRC, internal
  core-to-core loopback.

Against the RP2040 PIO, which inspired it: PIO's four state machines share 32
instructions and have no CRC, line coding, DPLL or multi-pin `wait match`, so
USB, CAN, Ethernet, BMC and HDLC need a CPU beside them. On Polyglot each runs
alone on one core.

## 2. The program library: 100 programs, plus held-out rounds

`programs/` holds **100 protocol programs**: UART family (8N1, parity, 9-bit,
RS-485, LIN, DMX512, MIDI, S.BUS, Modbus RTU), SPI (modes 0-3, 16-bit, QSPI,
target), I2C master and clock-stretching target, 1-Wire, CAN 2.0A/B TX/RX,
CAN FD, USB 1.1 low- and full-speed TX/RX, USB-PD BMC, S/PDIF, 10BASE-T with
CRC-32, MIL-STD-1553B, ARM SWD, JTAG, DShot600, WS2812, IR remotes, DALI,
ARINC 429, AX.25 HDLC, VGA sync and a logic-analyser edge capture.

**Held-out rounds.** For each round a pool of protocols and the draw rule were
committed first; a public random beacon (drand) then drew four, which were
written on the frozen hardware with no change to the chip, the assembler or the
model, and judged with a negative control each. Round 1 (drand round 6728181):
SAE J2716 SENT, Atmel PDI, Sega Maple Bus, Commodore IEC. Round 2 (drand round
6735409): STM8 SWIM, Tridonic DSI, IEEE-488 GPIB, SDI-12. 8 of 8 pass ([`heldout/RESULTS.md`](../heldout/RESULTS.md)).

## 3. Evidence

| claim | scope | result |
| --- | --- | --- |
| Never late, any program | timing contract of the core, instruction memory free (`formal/pg_core.sby`) | proved (unbounded) |
| The tapeout netlist is the RTL | 7,627 points: 24 pins, all SRAM macro inputs, and next state, clock and reset of all 2,329 flops; RTL don't-cares honoured (`tools/gl/lec`, CI after every gds run) | **7,627 / 7,627 proved**; 13 / 13 planted netlist bugs caught |
| Outside judges | all 100 programs vs `sigrok-cli`, independent decoders or reactive device models (`protocols.yaml`) | **100 / 100** |
| Per-program timing | 225 `.timing` contracts, static; and against the model in every case (`PG_TIMING_XCHECK=1`) | **225 / 225 proved**; 646,796 intervals observed, 0 disagree |
| Held-out protocols | drawn by drand from sealed pools | **8 of 8** in two rounds |
| RTL vs golden model | lock-step co-simulation, random programs, host traffic and pins | 2.5 M cycles, 0 mismatches; 42/42 RTL mutants caught |
| Other formal | FIFO, SPI and pin-retiming invariants; every timing rewrite RTL-vs-RTL equivalent; Hardcaml re-implementation equivalent (7 proofs) | proved |
| Gate level | cocotb suite on the netlist; RTL vs netlist lock-step through the SPI port | pass; 6.4 M cycles, 0 mismatches |
| Basys 3 FPGA, 60 MHz | run-all of 20 multi-core jobs (14 Dec 2026); logic-analyser sweep, captured pins judged by the model's own decoders (16-17 Dec 2026) | 20 / 20; JC 13 / 13, JB 7 / 7, with raw logs, captures and the bitstream hash |

Not claimed: any silicon result (nothing has been fabricated yet).

## 4. Silicon sign-off (tapeout netlist: main `147061b`, gds run 48688253512)

* Declared clock **60 MHz**; all programs give `clkdiv` for 60 MHz.
* Signed off at 13.33 ns: worst slow-corner path **13.063 ns = 76.6 MHz** at
  1.08 V / 125 C, **3.60 ns** of setup margin at 60 MHz; hold slack +0.069 ns
  (fast) / +0.248 (typ) / +0.532 (slow); 0 setup or hold violations.
* DRC / LVS / antenna **0 / 0 / 0**; 34,418 standard cells + 4 SRAM macros;
  19.7 mW typical at 75 MHz. Waived and disclosed: 424 power-grid reports from
  a checker that does not see the SRAM supply stripes (LVS proves them), 188
  Magic overlap reports at the SRAM edges (KLayout DRC clean), 8 slow-corner
  max-slew reports. How it got there: [physical.md](physical.md).

## 5. Reproducing it

* Everything in simulation and proof: the CI workflows (`verify`, `protocols`,
  `test`, `gl_lockstep`, `hardcaml_equiv`, `netlist_lec`), or locally as in
  [verification.md](verification.md#how-to-run-everything).
* The netlist proof: `tools/gl/lec/run.sh <netlist> <liberty>`.
* The board: build or program `fpga/basys3` on a Digilent Basys 3, connect the
  ESP32 SPI bridge to `JA1-JA5` + `GND`, then
  `python tools/polyglot/fpga_runall.py --port <port>` and, with an `fx2lafw`
  analyser, `python fpga/basys3/la_sweep.py --port <port> --bank JC` (or `JB`);
  wiring in [fpga/basys3/README.md](../fpga/basys3/README.md).

Full details: [verification.md](verification.md), [timing.md](timing.md),
[programs.md](programs.md).
