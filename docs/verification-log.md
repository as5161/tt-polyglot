# Verification: the long version

[verification.md](verification.md) is the page to read first. This one keeps the detail and the history, layer by layer; numbers here are those of the
version named with them.

Polyglot's verification is built around one idea: **the instruction set is
defined by an executable golden model, and the RTL is continuously proven to
agree with it.** That model, the assembler and the host driver are the same
Python code users run to develop new protocols, so what is verified is what
gets shipped.

```
         programs/*.pga ── pgasm ──┐
  ┌───────────────┐                ▼               ┌───────────────┐      formal (SymbiYosys)
  │ golden model  │◄── stimulus ──┤ RTL (iverilog) │◄──── k-induction proofs
  │ tools/sim.py  │                │   src/*.v     │      of the timing contract
  └──────┬────────┘                └──────┬────────┘
         └──── ~55 state fields compared every cycle ───┘
                    ▲
       mutation testing proves the checker can fail
```

Six layers, each catching a different class of bug:

| # | layer | what it proves | tool | where |
|---|---|---|---|---|
| 1 | Lock-step co-simulation | RTL == golden model, cycle by cycle, for random programs, configs, host traffic and pins | iverilog + Python | `test/cosim/run_cosim.py` |
| 2 | Functional coverage | every opcode x variant executed, every stall type hit | Python | `--cov` |
| 3 | Mutation testing | the checker detects realistic bugs (42 injected, 42 killed) | Python | `test/cosim/mutate.py` |
| 4 | Formal (unbounded) | timing contract, counter bounds, FIFO and SPI invariants | SymbiYosys + Z3 | `formal/*.sby` |
| 5 | Protocol tests | real protocols work end-to-end through the SPI host port + device-model tests | cocotb + Python | `test/test.py`, `test/proto/` |
| 6 | Gate-level simulation | the IHP-mapped netlist behaves like the RTL | cocotb + IHP cells | `make GATES=yes` |

## 1. Constrained-random lock-step co-simulation

`run_cosim.py` generates, for each seed:

- random programs across the per-core instruction memory banks, biased towards
  valid encodings, with 3% fully random words so reserved opcodes and odd
  field values are covered;
- random configuration of all four cores (dividers, wraps, shift directions,
  thresholds, CRC, open-drain, pin bases);
- random host traffic **every cycle** at a per-seed rate: FIFO pushes and pops,
  register reads with side effects, `EXEC` injection, PC writes, `CTRL`
  restart/divsync/enable, single-step, flag writes, reconfiguration while
  running, and **self-modifying IMEM writes**;
- a random walk on all 24 input pins at a per-seed toggle rate.

The same stimulus drives the RTL cluster (via `tb_cosim.v`) and
`tools/polyglot/sim.py`. After every clock the full architectural state is
compared: host read data, pin outputs and enables, flags, enables, and per
core PC, X, Y, ISR, OSR, CRC, both shift counts, delay counter, FIFO levels,
RX FIFO head and EXEC-pending. The testbench also asserts the
**fetch-pipeline invariant** (`IR == imem[PC]` for every core, every cycle).

Seeds vary the opcode mix (half the seeds focus on random subsets of
opcodes) and force pin-range overlaps on a quarter of seeds. Both changes
were added because mutation testing found holes (see 3).

**Result on the RTL:** 500 seeds x 5,000 cycles = **2.5 M cycles** with zero
mismatches and 55/55 opcode/variant coverage bins hit. Earlier RTL revisions
passed a further 700 seeds (3.5 M cycles). CI runs 100 seeds x 4,000 cycles
with `--cov` on every push, plus a lock-step check comparing `pg_bank.v`
against the IHP `RM_IHPSG13_1P_256x32_c2_bm_bist` Verilog model.

## 2. Coverage

The model records which (opcode, variant) pairs actually *executed* and which
instruction types stalled:

```
coverage: 55/55 opcode/variant bins hit
  stall events by opcode: {'out': 159348, 'wait': 536813, 'push/pull': 130562, 'in': 78288}
cosim: 500/500 seeds passed, 2500000 cycles compared
```

## 3. Mutation testing: checking the checker

A green regression only means something if it can go red. `mutate.py`
injects 42 realistic single-line bugs into the RTL (off-by-one thresholds,
inverted conditions, priority swaps, missing auto-clear, wrong CRC tap,
FIFO depth, divider running while disabled, missing fetch bypass, ...) and
requires the co-simulation to fail on each.

The first run scored **17/19**. Two mutants survived:

- *push data not right-justified*: RX FIFO contents were only compared
  when the random host happened to pop them. Fix: compare the RX head every
  cycle.
- *side-set vs. OUT priority swapped*: random pin bases rarely overlapped.
  Fix: a "side" seed mode that forces overlaps.

After both fixes: **21/21 killed**. The set has since grown to **39/39**, covering the fetch pipeline, fractional `clkdiv`, DPLL edge-sync, FIFO joining (including "a FIFO_JOIN change keeps stale contents"), `R_LOOP`, and the v2.2 predecode (a bank word stored without its predecode, a wrong EXEC predecode, a missing OUT stall hold, the autopush threshold and the IN fit check). v2.3 adds three for the retimed pin state (pin state never updated, pin-write priority reversed, pindir write using the pin-value window): **42/42**. One candidate (a pin value outside its write window leaking) survived and was shown to be equivalent: `pg_core` already zeroes pin values outside their masks, so the cluster's extra AND was redundant and removed.

## 4. Formal verification

SymbiYosys with Z3, `prove` mode (k-induction, so the results are
**unbounded**: they hold for all time, not just N cycles):

- **pg_core**: the timing contract that makes Polyglot a protocol engine:
  - a stalled instruction changes no architectural state (PC, X, Y, ISR, OSR,
    CRC, counts);
  - a completed instruction loads exactly its delay field;
  - every delay tick decrements by exactly one and executes nothing;
  - no tick and no EXEC means the core is frozen;
  - **never late, for any program**: an issued instruction can be held up
    only by a WAIT whose condition is not met yet, a full RX FIFO or an empty
    TX FIFO (the program's own synchronisation points); every other
    instruction completes in its issue cycle, so together with the delay
    properties the cycle of every pin change is fixed by the program text
    alone. Proved with the instruction memory a free input, i.e. for every
    possible program, in both fetch modes; weakening it (dropping the TX-FIFO
    case) makes the proof fail;
  - shift counts never exceed 16; the core never pushes into a full FIFO
    or pops an empty one; nothing has side effects unless issued.
- **pg_fifo**: occupancy bounds and pointer consistency.
- **pg_fifo_pair** (joinable 4+4 / 8-deep FIFOs): occupancy and pointer invariants in every join mode, under the contract that the join mode only changes on the cycle after a clear or reset, which `pg_cluster` guarantees by clearing the FIFOs whenever `FIFO_JOIN` changes.
- **pg_host_spi**: one bus operation per cycle; only FIFO reads can have
  side effects; bit counters bounded.
- **pg_pinmerge_retime** (v2.3): the retimed pin state (per-core write
  registers + previous state) equals the old shared pin register on every
  cycle, for any write sequence and any reset (1-inductive). Two planted
  bugs (priority reversed, pin state not updated) must fail, and do.

A vacuity check (weakening one assertion to be false) confirms the proofs
can fail.

**RTL-vs-RTL equivalence (v2.2).** The timing work rewrote the core's decode
and datapath. Each rewrite is checked against the core it replaces with
Yosys' equivalence flow (`equiv_make`, `equiv_simple -seq 2`,
`equiv_induct -seq 2`, flattened, 256-word banks), for both fetch modes
(`EXT_IR` 0 and 1), over every output and register next-state function:

| change | `EXT_IR=0` | `EXT_IR=1` | planted bug |
|---|---|---|---|
| predecode in the spare SRAM bits, one-hot execute, late-signal restructuring | 354/354 | 330/330 | caught (2 bugs) |
| pin windows formed from configuration before the late `is_set` mux | 1368/1368 | 1296/1296 | caught (wrong base: 32 unproven) |

For the predecode change the new core is fed `imem_pd = pg_predecode(imem)`,
which is exactly the contract `pg_cluster` keeps on its host write path (and
an assumption in the `pg_core` k-induction proof). One rewrite that *was*
equivalent (forming OUT pin data as a rotated OSR plus a window compare) was
dropped because it synthesised deeper, not shallower.

**Formal found a real bug.** Induction on the SPI front-end produced a
counterexample where CS is released and re-asserted within two clocks of a
word boundary. A pending prefetch then lands during the next header and
leaves a stale "valid FIFO word" flag. In the current design that flag is
always overwritten before use, so the bug was latent, but it was exactly
the sort of thing that bites after a later edit. Fixed by flushing the read
pipeline on CS high.

## 5. Protocol tests (cocotb top-level + device-model suite)

Every cocotb test in `test/test.py` drives the **real SPI host port** bit by
bit, as the RP2350 does: assemble `programs/*.pga`, load SRAM banks,
configure, start. Independent Python protocol models then check the pins:

| test (`test/test.py`) | checks |
|---|---|
| host interface | ID, per-bank SRAM/register read-back, EXEC into a stopped core, single-step |
| UART TX | 8N1 decode of 6 bytes incl. 0x00/0xFF |
| UART RX + Modbus CRC | 6-byte frame; hardware CRC equals reference CRC-16/MODBUS; residue 0 after appending CRC; framing error raises flag 0 |
| SPI master | mode-0 slave model, full duplex, auto chip-select, CS returns high |
| I2C master | EEPROM model with **clock stretching**: write 3 bytes, set pointer, **repeated START**, read 3 bytes (ACK, ACK, NACK+STOP), NACK from a missing address |
| WS2812 | high-pulse widths exactly 4 / 8 ticks, 48 bits decoded |
| Manchester / 10BASE-T | TD+/TD- complementary, a mid-bit transition on every bit, 48 bits decoded at **6 clocks/bit (10 Mbit/s at 60 MHz)** |
| USB low-speed TX | NRZI decode, **bit-stuffing** (0xFFFF payload), CRC16, EOP = 2 bits SE0 then J, done flag |
| three protocols at once | UART + SPI + a pulse meter **written inside the test** run concurrently, then core 2 is stopped, reloaded as a WS2812 driver and restarted while the others keep running |
| bank ownership | running core's SRAM bank is protected from host writes/reads; accessible again once stopped |
| USB low-speed loopback | on-chip Core 0 (`usb_ls_tx`) wired to Core 1 (`usb_ls_rx`), NRZI bit-stuffing, CRC-16/USB, TX done and RX EOP flags |
| four cores + 256w bank | all 4 cores running concurrently (UART TX, SPI master, WS2812, and a 256-word Page 0 <-> Page 1 jump program on Core 3) |
| v2.1 primitives (`clkdiv` frac, DPLL, FIFO join, `R_LOOP`) | fractional divider accuracy, edge-sync DPLL lock, 8-deep TX/RX FIFO join, `uio[7:0]` push-pull/open-drain loopback, and zero-jumper 8-byte UART TX->RX showcase |
| FIFO_JOIN change clears | rewriting the same mode keeps the FIFO; split -> 8 TX, 8 TX -> split and 8 RX -> split all empty it (no stale words). Fails on the pre-fix RTL |
| CAN 2.0A TX | a CAN 2.0A frame from `can_tx.pga` through the SPI port, checked on RTL and the gate-level netlist |

In addition, twenty-five standalone device-model tests in `test/proto/` run in CI
against the cycle-accurate golden model:

| test (`test/proto/`) | checks |
|---|---|
| `test_onewire.py` | 1-Wire reset/presence detect (present and absent), LSB-first byte writes (`0xCC`, `0x44`), byte reads (`0xA5`, `0x3C`) |
| `test_spi_target.py` | reactive Mode-0 SPI target: MISO tri-state when idle, single-byte and 4-byte full-duplex bursts, pre-queued TX across frames, empty-TX `0x00` fallback |
| `test_i2c_target.py` | reactive I2C target (`0x42`): multi-byte write ACK, wrong-address NACK + recovery, write + repeated START + 2-byte read, and live hardware clock stretching (155 cycles on empty TX) |
| `test_usb_ls_rx.py` | independent Python USB-LS TX (ACK, IN token, DATA0 with bit-stuffing + CRC-16/USB) plus Core 0 TX -> Core 1 RX loopback |
| `test_four_cores.py` | all 4 cores running simultaneously (SPI master, I2C target, 1-Wire master, and Core 3 crossing Page 0 <-> Page 1 in its 256-word bank) |
| `test_can.py` | CAN 2.0A TX at 500 kbit/s: 5-bit stuffing, hardware CRC-15, ACK/NACK slot detection, bitwise arbitration loss and recovery |
| `test_can_rx.py` | CAN 2.0A RX on core 1 against `can_tx` on core 0 on one bus (no other node, so the transmitter's ACK can only come from the receiver). 25 checks: data frames DLC 0-8 with all-0 / all-1 payloads, remote frames DLC 0/4/8/15 and data frames DLC 9/15 decode exactly (ID, RTR, DLC, data, CRC) and agree with an independent RTR-aware bus decoder; every header-to-data handoff path is statically 12 ticks; lock with the sender -0.55 % and +0.47 % off nominal through the DPLL on 11 frames (DPLL off: 1 of 5 decodes at nominal); a corrupted bit gives the CRC-error flag and no ACK; 8 dominant bits give the stuff-error flag; recovery after both; transceiver wiring (separate TXD/RXD, 0 and 250 ns loop delay) decodes and ACKs, loses arbitration to a third node and recovers; a receiver left on single-pin wiring puts no ACK on the bus. Catches 9/9 program mutants (DPLL off, no de-stuffing, no ACK, CRC check skipped, wrong bit timing, header read in one run, remote-frame length off, DLC 9-15 length off, wrong kernel state after DLC3). Extended (29-bit) frames and error frames are not supported |
| `test_swd.py` | ARM SWD host against an ADIv5 SW-DP model: line reset, DPIDR-first rule, request parity/stop/park, turnaround, ACK, data parity, WDATAERR, ABORT, CTRL/STAT power-up handshake; SWDIO sampled with one cycle of setup. Kills 4/4 program mutants (sample after rise, data on rise, MSB first, SWDIO not released) |
| `test_dshot.py` | DShot600 against an ESC-style decoder: value, CRC nibble, throttle/telemetry, bit period +-3 %, T1H/T0H +-5 % over 5 frames. Kills 4/4 program mutants (integer divider, LSB first, short T1H, idle high) |
| `test_dmx512.py` | DMX512-A transmitter against an E1.11 receiver model: BREAK detected at >= 88 us and checked >= 92 us, MAB >= 12 us, 250 kbit/s slots with every edge on the 4 us grid (+-2 %) and both stop bits high; 3 packets (start codes 0x00 / 0x17, 8 / 2 / 24 slots) decode exactly, back-to-back slots 44 us apart, idle at mark. Kills 4/4 program mutants (32 us BREAK, 8 us MAB, one stop bit, MSB first) |
| `test_lin.py` | LIN 2.x commander against a responder model that detects BREAK (>= 11 bits), measures the bit time from the SYNC field's falling edges and samples at that rate: BREAK >= 13 bits, delimiter >= 1 bit, SYNC 0x55, 19.2 kbit/s +-0.5 %, PID parity, classic (0x3C) and enhanced checksums, T_frame <= 1.4 x nominal, over 5 frames (1/2/4/8 data bytes and a header-only frame). Kills 4/4 program mutants (10-bit BREAK, no delimiter, short SYNC, MSB first) |
| `test_ir_nec.py` | NEC IR transmitter against an envelope decoder: carrier 38 kHz +-2 % and 25-50 % duty in every burst; 9 ms leader, 4.5 ms space, 562.5 us bursts, 562.5 / 1687.5 us spaces and the stop burst all within +-5 %; standard (complemented address) and extended-address messages queued back to back, the second leader >= 108 ms after the first. Kills 5/5 program mutants on a 20 ms prefix (33 kHz carrier, 2/3 duty, '1' space = '0' space, MSB first, short leader). Slowest proto test (~2 min: 280 ms of 60 MHz clock) |
| `test_midi.py` | MIDI IN receiver against a 31250 baud sender: a running-status stream (Note On, CC, Program Change, a clock byte inside a message, pitch bend, active sensing) arrives byte-exact in the RX FIFO and parses to the right messages with the sender at 0 / +1 % / -1 %; a low stop bit sets flag 1 and the receiver resynchronises. Kills 4/4 program mutants (wrong baud, sampling at the bit edge, no stop-bit check, MSB first) |
| `test_edge_capture.py` | edge_capture (a software logic analyser) against random stimulus on 4 watched pins plus noise on an unwatched pin: every watched change recorded in order with the right state, none for the unwatched pin, timestamp lag constant within one 4-cycle sampling period over 2 seeds (83 / 90 edges), edges 3 cycles apart merge into one record with the final state. Kills 3/3 program mutants (no ISR clear, window too wide, state not saved) |
| `test_usb_fs_enum.py` | USB 1.1 Full-Speed (12 Mbit/s) TX/RX using v3.0 LCU (`nrzi stuff 6 diff`): 12 Mbit/s SETUP/DATA0 loopback with 6-bit stuffing & CRC-16/USB, plus full device enumeration (GET_DESC Dev, SET_ADDR 5, GET_DESC Cfg, SET_CFG 1). Kills 4/4 program mutants |
| `test_learn_replay.py` | End-to-end learn-and-replay: Core 0 (`edge_capture.pga`) captures unknown PWM and 4-pin parallel strobe waveforms, `tools/polyglot/learn.py` infers `clkdiv` and synthesizes a `.pga` replay program, Core 1 replays it within the 4-cycle sampling tolerance. Kills 2/2 program mutants |
| `test_mil1553.py` | MIL-STD-1553B Remote Terminal (1 Mbit/s Manchester II, `manchester thomas diff`) against an independent Bus Controller: Command Word RX + Status Word TX with 1.5 us syncs and odd parity. Kills 4/4 program mutants |
| `test_can_ext_fd.py` | CAN 2.0B Extended (29-bit ID) data frame + bitwise arbitration on `can_tx.pga`, plus CAN FD dual-rate BRS (500 kbit/s -> 2.000 Mbit/s, 12B payload, CRC-17, ACK) on `can_fd_tx.pga`. Kills 3/3 program mutants |
| `test_eth_10baset.py` | 10BASE-T Ethernet (10.000 Mbit/s, `manchester ieee diff`) ICMP ping frame with hardware CRC-32 FCS (`0xEDB88320 reflect out`) verified against `zlib.crc32`. Kills 4/4 program mutants |
| `test_usb_pd_bmc.py` | USB-PD 300 kbit/s BMC (`linecode bmc`) GoodCRC and Source_Capabilities (5V/3A PDO) frames with 64-bit preamble, SOP/EOP K-codes, 4B5B, and CRC-32. Kills 4/4 program mutants |
| `test_spdif.py` | S/PDIF (IEC 60958) 3.000 Mbit/s BMC audio TX with 8-cell B-preamble, 24-bit PCM, V/U/C flags, and even parity. Kills 4/4 program mutants |
| `test_fpga_i2c_bench.py` | the Basys 3 I2C bench (`i2c_master` on core 0, `fpga/basys3/i2c_target_uio67.pga` on core 1, external wired-AND between uio4/5 and uio6/7) reproduces the words read back from the FPGA: write gives master RX `0x108, 0x1bc` and target RX `0xde`; write + repeated-START read of `0x5A` gives master RX `0x108, 0x1bc, 0x10a, 0xb5`; with the target's TX empty it stretches the clock (SCL held low, master stops at `0x10a`); the same read plus a UART transfer on cores 2/3 runs on all four cores at once |
| `test_fpga_uart_bench.py` | the Basys 3 UART bench (`uart_tx` on core 0, `uart_rx` on core 1, jumper uo0 -> ui0): `0x48 0x69` and `0x55 0x00 0xff 0xa5` arrive intact with no framing error; with the receiver's idle-line wait removed it reproduces the board's first-run glitch (`0x90 0x69`, flag 0); no jumper, no data |
| `test_fpga_spi_bench.py` | the Basys 3 SPI bench (`spi_master` on core 0, `fpga/basys3/spi_target_uio47.pga` on core 1, four jumpers) with the chip's 2-flop input synchronisers modelled as an input delay: at `clkdiv 8` both directions are exact for 2-6 clocks of delay (board: `0x5a 0x3c` / `0xa5 0x0f`); at `clkdiv 4` 2 clocks pass and 3 put the master one bit late (board: `0x6d 0x1e`) |
| `test_timing_proof.py` | `.timing` contracts (`pgasm --check-timing`): static proofs on `uart_tx`, `ws2812`, `spi_master` and `can_rx` (every CAN bit-kernel entry reaches the next in exactly 12 ticks on every path; ACK slot driven 12 ticks), cross-checked against the cycle-accurate model; 8 delay mutants, a `clkdiv` mutant and 2 `can_rx` mutants are FAIL; `react` latency formula swept over `clkdiv`; UNKNOWN/ERROR honesty cases. See `docs/timing.md` |

### Bugs found by the protocol tests

- **Lost RX data on every SPI read.** The host interface prefetched the next
  word at the end of every read and popped the FIFO, so the last pop of each
  frame was thrown away. The cluster-level co-simulation could not see this
  because it bypasses the SPI front-end. Fix: reads became side-effect-free
  peeks, and a FIFO word is consumed only after it has been completely
  transferred and was valid.
- Empty-FIFO reads returned uninitialised RAM (X in simulation, random bits
  on silicon). Now they return zeros.
- Several bugs in my own *programs* (label targets, USB slot timing off by a
  tick, I2C SDA changing on the same tick as SCL falling) were found by
  hand-timing every program in comments, then confirmed by the models.
- **Stale FIFO words after a join-mode change** (v2.1). The joinable FIFOs
  re-map the same storage, so changing `FIFO_JOIN` with data inside left the
  pointers describing words that belonged to the other mode. Found in RTL
  review; fixed by clearing both FIFOs on a mode change (RTL, golden model and
  formal contract), with a cocotb test that fails on the old RTL and a new
  mutant.
- **Host driver silently dropped v2.1 settings.** `firmware/polyglot_mp.py`
  did not write the fractional divider, DPLL mode or FIFO join bits from the
  assembler output. Fixed.

## 5b. The 100-program suite: outside decoders, device models, mutants

All 100 programs ([list](programs.md)) run on the cycle-accurate golden model
under [`test/sigrok/runner.py`](../test/sigrok/runner.py), driven by a small
bench ([`tools/polyglot/bench.py`](../tools/polyglot/bench.py)) that feeds
the FIFOs, wires pins together (wired-AND nets for open-drain buses) and
records any 8 pins per cycle. Every case is checked by something that does
not share code with the program or the model:

- **sigrok-cli protocol decoders** (40 decoders used: uart, spi, i2c, can,
  lin, dmx512, ir_nec, ir_rc5, ir_rc6, cec, dali, jtag, mdio, microwire +
  eeprom93xx, sdcard_spi, sdcard_sd, am230x, max7219, tlc5620, qi, morse,
  dcf77, rc_encode, tdm_audio, seven_segment, graycode, onewire_link,
  usb_power_delivery, ...). The capture is handed to `sigrok-cli` as a raw
  logic file, exactly as a logic analyser would.
- **Independent decoders written from the specification** where sigrok has
  none or is too lenient: NRZI/HDLC with CRC-16/X.25 (AX.25), ARINC 429
  bipolar RZ, SAE J1850 VPW with CRC-8, IEEE Manchester, IrDA SIR, Sony SIRC,
  and a strict UART framing checker (every edge on the bit grid, stop bits
  high for their whole length).
- **Reactive device models** that answer the program on its pins with
  realistic clock-to-out delays and check its timing: 93C46 EEPROM (status
  polling, tSV), Clause 22 PHY, SD card in SPI and native mode (checks every
  command CRC7, returns R1/R2/R3/R7 with their CRC7), JTAG TAP (16-state
  machine, IDCODE/BYPASS), HDMI-CEC follower, AM2302 sensor, HD44780 (PW_EH,
  tDSW and busy-time checker), TM1637 with ACKs, HX711, QSPI flash (0x6B),
  APA102 strip, PS/2 device clocking a host-to-device byte, 74HC595 chain, an
  8080 bus checker and a PDM microphone.

### The bench's idle fast-forward is exact

Programs with slow clocks (DCF77: one tick per ms) would take hours cycle by
cycle in Python, so the bench skips cycles on which no core ticks: on those
cycles the model only advances the dividers, the timer and the DPLL edge
detector. [`xcheck_fast.py`](../test/sigrok/xcheck_fast.py) runs every case
both ways and compares the full pin trace and every FIFO word: **bit-exact on
all 91 cases short enough to single-step**. Not compared: the 7 cases checked
by their own model scripts (no bench runs) and the 2 longest (AX.25 at
1200 baud, 65 M cycles; DCF77, 10.8 G cycles).

### Mutation testing of the suite

The runner mutates each program (one instruction at a time, deterministic
seed) with seven operators and requires the case to fail:

| operator | mutation |
|---|---|
| count | an immediate loaded into X/Y +-1 (bit, byte and slot counts) |
| wait | `wait` polarity inverted |
| jmp | jump condition swapped (X/Y, pin/!pin, !osre/txne) |
| shift | IN/OUT width -1, or pins <-> null |
| mov | a MOV source's inversion added or removed |
| side | one side-set bit flipped |
| delay | one more tick on an instruction |

Result with up to 12 mutants per program (1,098 mutants: the smallest programs have fewer candidates, and the 7 programs whose
checks live in their own model scripts are excluded here):

| operator | killed |
|---|---|
| jmp | 177 / 194 (91 %) |
| shift | 118 / 136 (87 %) |
| side | 107 / 135 (79 %) |
| wait | 51 / 66 (77 %) |
| mov | 62 / 82 (76 %) |
| count | 89 / 133 (67 %) |
| **all semantic operators** | **604 / 746 (81 %)** |
| delay | 112 / 352 (32 %) |
| **total** | **716 / 1,098 (65 %)** |

The first run of this harness killed 57 %; reading the survivors led to the
strict checks above (UART framing grid, SPI clock polarity / CS framing /
clock counts, CAN frames with long runs that force stuffing, exact Morse and
PT2262 timing, 8080 CS framing, SD-card power-up MOSI level), which raised it
to 62 %. A second pass added scenarios that a clean transfer never reaches
([`cases_d.py`](../test/sigrok/cases_d.py)): a BREAK and a line that is busy
at start-up for the UART and IR receivers, no device answering for I2C, 1-Wire
and TM1637, a 1553 bus controller with no remote terminal, two polls of the NES
pad in one run, strict 8N1 framing behind CTS, exact PWM timing, and CAN frames
with no form error or NACK anywhere; that took it to 65 % (81 % of the semantic
mutants). Most remaining survivors are equivalent under the protocol's own
tolerances, for example one more tick on an idle instruction, a UART
receiver's sample point moved by 1/8 bit, a 33-bit MDIO preamble (32 is the
minimum), a sixth TMS-high clock in a JTAG reset, or an extra TCK pulse in
Run-Test/Idle. They are listed by `runner.py --mutants N`
("survived: program line N operator") so each can be judged.

### Bugs the outside decoders found

- `midi_rx` pushed a glitch byte when the line started low (now waits for
  idle first); `usb_pd_bmc_tx` ended without the trailing edge a USB-PD
  receiver needs to time the last half bit (sigrok would not report EOP).
- `tm1637` gave an extra clock pulse between bytes, which corrupts the chip's
  bit count (the device model saw shifted digits).
- `microwire_master` sampled DO in the same cycle CS rose (the 93C46 needs
  tSV = 1 us) and gave a 17th clock in READ (sigrok: "not enough word bits").
- `sbus_rx` sampled the parity in the stop bit; `uart_rx_9bit` lost the stop
  bit to a loop delay; `ir_sirc_rx` and `ir_nec_rx` missed the next mark after
  a 0 bit; `qi_tx` ran its preamble past the 16-bit OSR; `apa102` start and
  end frames overran the OSR into the LED data; `ax25_hdlc_tx` let autopull
  refill the OSR in the middle of the header; `seven_seg_mux` lit all digits
  for one tick at power-up; `servo_pwm` pulses were 0.5 us long.
- Test-side: two of my device models were wrong and the decoders showed it
  (a PHY with zero clock-to-out; a PS/2 device that clocked the start bit).

## 6. Gate-level simulation

`synth/synth.ys` maps the design onto the IHP `sg13cmos5l` standard-cell
library, and the **entire cocotb suite passes on the gate-level netlist**
(19/19). Icarus 12 does not drive the `delayed_*` nets of the IHP cell
models, so `tools/gl/make_functional_models.sh` makes a functional copy for
local runs. CI's `gl_test` job runs the full cocotb suite on the final
LibreLane post-PnR netlist (including the IHP SRAM behavioral models).

### Random lock-step against the post-PnR netlist

[`tools/gl/lockstep.py`](../tools/gl/lockstep.py) runs the RTL and the final
post-PnR netlist (the `tt_submission` netlist of the gds run) side by side in
one Icarus simulation on the same random pin stimulus, and on every cycle
compares the 24 output pins and every RTL register whose name survives in the
netlist. All stimulus goes through the real SPI host port: the configuration
of all four cores, then random TX pushes, RX pops, register reads, EXEC
injection, PC writes, CTRL start/restart/FIFO clear, single-step, flags,
loopback, reconfiguration while running and bank writes, as SPI frames with
4-6 clocks per SCK half-period, bursts, and frames cut short mid-header or
mid-word. The four SRAM banks start with the same random, correctly
predecoded programs on both sides; the input pins random-walk; some seeds
pulse reset in the middle of the run; 30 % of the seeds stress the FIFOs
(every bank repeats non-blocking PULL, PUSH, PUSH, and most host frames push
or pop bursts of up to 8 words).

The post-PnR netlist keeps the names of 1,430 register bits (OpenROAD writes
nets bit by bit and renames buffered ones); the rest are checked through the
pins. Names that exist in a netlist but are not driven there (synthesis leaves
them behind for registers it stores inverted, e.g. the reset-to-1 MOSI/CS
synchronisers) are detected and skipped, and a register that is X on one side
only fails the run.

| netlist | seeds x cycles | result |
|---|---|---|
| post-PnR (gds run 48017521597, CI `gl_lockstep.yaml` run 48665104745; the tapeout netlist of gds run 48688253512 passes the same 32 seeds in run 48709498902) | 32 x 200,000 = **6.4 M cycles** | **0 mismatching pins, 0 mismatching register bits, no X on the gate side only**; 9,240 host SPI writes, 1,917 RX FIFO pops, 2,230 core pushes into RX FIFOs (396-673 per core), 3.83 M instructions completed |
| Yosys mapping (2,336 bits compared; 120 names there are undriven aliases) | 2 FIFO-stress seeds x 150,000 | 0 mismatches; core 3's RX FIFO (`rx_cnt`, `rx_wp`, `mem0-7`) compared on every cycle over 165 core pushes |

The harness catches planted RTL bugs: a swapped jump condition (`x != y` read
as `x == y`) shows up at the pins, and a CRC shift error fails 3 of 6 seeds of
40,000 cycles at the first wrong CRC step (internal state), 2 of them later at
the pins too.

### Formal equivalence: the RTL vs the tapeout netlist

[`tools/gl/lec/run.sh`](../tools/gl/lec/run.sh) proves the post-PnR
`tt_submission` netlist of a gds run equal to the RTL in `src/`, for all inputs,
all SRAM contents and all time from reset. It runs in CI after every gds run
([`netlist_lec.yaml`](../.github/workflows/netlist_lec.yaml)), on Yosys 0.71,
the version LibreLane used to synthesise the chip.

1. **Both sides as and-inverter graphs.** The RTL is read as synthesis reads
   it (`-DPG_SRAM_MACRO`); the netlist gets each cell's function from the IHP
   `sg13cmos5l` liberty of the PDK commit the flow used. Both are flattened.
   The four SRAM macros are cut out: their outputs become inputs shared by
   both sides and their inputs (address, data, mask, enables, clock) become
   compared outputs, so the result holds whatever the SRAMs contain.
2. **Every flop paired.** 2,290 of the 2,329 netlist flops still carry their
   RTL register name on one of the names of their Q net (OpenROAD's buffer and
   hold-fix names are aliases of it). The other 39 are the registers that reset
   to 1, which the flow stores inverted because IHP has only reset-to-0 flops;
   they are paired as inverted through a named inverter output or by their
   next-state functions under random simulation. Pairing only proposes: every
   pair is then proved.
3. **Every point proved.** With each pair's current state as one shared input
   (inverted where stored inverted), ABC proves equal all **7,627 compared
   points**: the 640 outputs (24 pins and every SRAM macro input) and, for each
   of the 2,329 flops, its next state, its clock pin and its reset pin. Reset
   values are checked to agree. By induction over cycles from reset, equal
   next-state functions, equal resets and equal outputs make the two designs
   equal at every cycle. `iprove`: **UNSATISFIABLE** (no input, state or SRAM
   word on which they differ); 5,301 points are structurally identical after
   hashing, the rest are proved by SAT sweeping.
4. **RTL don't-cares are don't-cares.** Where the RTL itself leaves a value
   undefined, a point is only required to match where the RTL is defined (the
   RTL side is dual-rail encoded, 0/1/x). There are two sources: `x` from
   `proc` and out-of-range `$shiftx`, and the core's main decode, a
   `case (1'b1)` marked `(* parallel_case *)`: Yosys defines a `$pmux` with
   two selects active as undefined. That case is reached only by a bank word
   whose stored predecode (bits 31:24) disagrees with its instruction, which
   the host write path never stores. The check's first counterexample was
   exactly such a word (an OUT predecode on a JMP), resolved by modelling the
   `$pmux` as Yosys defines it, not by any assumption about the SRAM.

It catches planted netlist bugs (`tools/gl/lec/plant.py`, one bug per copy
of the netlist, 14 runs): every functional change is caught, 13 of 13 (a
NAND2 made NOR2 twice, an A21OI made O21AI, a buffer made an inverter twice,
mux inputs swapped twice, a tie cell flipped, an XOR2 made XNOR2, two flops'
D inputs swapped, two SRAM data bits swapped, and the reset disconnected on
two flops that have a reset in the RTL). The 14th disconnected the reset of a
FIFO storage flop whose reset pin is already tied high (the RTL gives it no
reset): it is proved equal, correctly.

As a second, independent check, both designs are run side by side from reset
for 60 cycles in 1,024 random runs with every pair compared each cycle (0
divergent flops), and the random lock-step below runs the netlist for 6.4 M
cycles through the real SPI port.

The first attempt at this proof, before v3.4 (Yosys `equiv_*`, induction),
proved 1,906 of 2,970 points; it could not pair the inverted registers and
took the RTL's undefined `parallel_case` corner as a difference.

## 7. Timing contracts on every program, cross-checked on the model

All 100 programs state their timing in `.timing` contracts (225 in all) and
`pgasm --check-timing --require-pass --require-contract` proves every one
(PASS; CI fails on UNKNOWN and on a program without a contract). While the
100 protocol cases run, `PG_TIMING_XCHECK=1` records every core and compares
every interval the model produces with the static result: 204 of the 205
contracts of the 94 programs on the shared bench are observed, 646,796
intervals, 0 disagreements. Details, and the three comment errors the
exercise found: [timing.md](timing.md#contracts-in-the-program-library).

## 8. Held-out rounds

To test "protocols it was not built for" without choosing them ourselves, a
pool of 16 protocols not in `programs/` and a draw rule were committed first
([`heldout/POOL.md`](../heldout/POOL.md), commit `402375a`, 19:12:19 UTC);
drand mainnet round 6728181 (19:27:30 UTC) then drew SAE J2716 SENT, Atmel
PDI, Sega Maple Bus and the Commodore IEC bus. All four were written from
their specifications on the frozen RTL, with no tool change, and pass:
sigrok (`avr_pdi`, `maple_bus`, `iec`) or an independent J2716 decoder, plus
device models for the PDI target and an IEC listener, each case with a
negative control. The round found two bugs in sigrok's `avr_pdi` decoder and
none in Polyglot.

Round 2 (17 Dec 2026): a new pool of 24 ([`POOL2.md`](../heldout/POOL2.md),
commit `755b284`, 07:26:06 UTC); drand round 6735409 (07:41:30 UTC) drew STM8
SWIM, Tridonic DSI, IEEE-488 GPIB and SDI-12. All four pass: sigrok (`swim`,
`dsi`, `ieee488`) or an independent SDI-12 decoder, plus an STM8 SWIM target
model and an IEEE 488.1 listener model, each with a negative control.
**8 of 8** over the two rounds. [Results](../heldout/RESULTS.md);
`python3 heldout/run.py`.

## 9. On the FPGA (Basys 3, 60 MHz)

- **Run-all, 14 Dec 2026: 20/20** board jobs match the golden model
  (`fpga/basys3/runall_results.txt`).
- **Logic-analyser sweep, 16-17 Dec 2026** (fx2lafw, 24 MHz, the model's own
  sigrok decoders and checkers on the captured pins): Pmod JC 13/13, Pmod JB
  7/7, with raw logs, `.sr` captures and the bitstream SHA-256 in
  `fpga/basys3/` ([details](../fpga/basys3/README.md)).

## 10. Version 3.5 (24 December 2026)

The RTL and the tapeout netlist are those of v3.4. What is new is what looks at them.

**Changes to the RTL by machine** (`test/cosim/campaign.py`, workflow `mutation`). First complete run (run 51510162609): 1,276 changes, 19 do not
elaborate, 98 proved to be the same circuit, 1,012 noticed by the co-simulation, 72 by programs on the chip, 75 by nobody. Then:

* a second kind of proof, "unseen": from the reset on, no input can make a pin of the two designs differ. Registers may differ while nothing reads them (the
  instruction to inject when none is pending, the shift register of the SPI port behind its bit counter, the word that the SRAM of a stopped core shows while
  the host sends an address); the solver shows that they are not read then. The words in the SRAM are taken to be written through the chip, and CS to be high for the
  first three clocks after a reset;
* `test/rtl/host.py`: random SPI frames at the pins against the register map, with resets, cut frames, FIFO bursts, and every index of the pin space;
* MISO must be low on every clock in which no word is read, in every bench of `test/rtl`;
* the co-simulation starts a clock divider from the value that the reset left in it, and from a time without division.

Last run (run 51573389240): 1,270 changes, 19 do not elaborate, 158 make no difference at a pin (97 the same circuit, 61 unseen), 1,010 noticed by the co-simulation, 83 at the pins of
the chip, 0 by nobody. The proof was tested the other way round as well: of 127 changes that a test had noticed, it called none harmless.

**Changes to the programs** (`test/rtl/mutants.py`): 5,220 one-instruction changes of 118 programs, 941 noticed by the contracts, 2,323 by the test on the chip.
Without those that only add a tick: 1,969 of 2,523. Reading the rest found that `i2c_master` held SCL low for 2.9 us around START, STOP and the
acknowledge, and that `i2c_target` put data on SDA 17 ns before it released SCL. Both now keep the standard-mode minimum times.

**Remote controls** (`test/learn/remotes.py`, workflow `remotes`, run 51735089205): Flipper-IRDB at commit 677dcea, without its converted files.

```
8106 recordings of 739 remotes; 8106 sent back by the chip (100.00 %), 216.2 billion clocks
  8052 by a program for the protocol that was learned (99.33 %); in 261 of them a frame was damaged, and the recording was repeated as heard as well
  54 have no coding and were repeated as heard: 46 no frame, 8 no coding fits these frames
  as heard, the farthest time is 5 us off
codings: pairs 4114, symbols 2112, nrz 843, biphase 562, steps 346, runs 75; at most 94 words; 33179 contracts
frames: 24963 heard, 24408 sent
times: 1043912 compared with the recording; 88.30 % within 5 %, 97.27 % within 10 %, 99.60 % within 20 %
  all of them within 25 % or 100 us in 7824 recordings; 1222 are not, in the other 228
IRremoteESP8266 finds one of its protocols in 5033 of the recordings and reads the same from the chip in 4959, the same and the frame after it in 53
  only from the chip, not from the recording: 140
  only from the recording: 29
  72 protocols: NEC 1230, SYMPHONY 387, SAMSUNG36 305, PANASONIC 229, JVC 221 ...
taught 1 button of a remote: says 6831 of the 7321 others; 547 of 650 remotes complete; the judge reads 4042 of 4074
taught 2 buttons of a remote: says 7032 of the 7218 others; 602 of 650 remotes complete; the judge reads 4064 of 4091
taught 3 buttons of a remote: says 7044 of the 7170 others; 617 of 650 remotes complete; the judge reads 4071 of 4098
```

**Benches with real parts** (`fpga/parts`, workflow `parts`), in simulation: the ESP32's own sketch, compiled for the PC, wired to the RTL, with models of its UART, I2C
and CAN controllers and JTAG ports; and the parts on the Basys 3 (two makes of SPI flash, keyboard, serial port, digits, monitor). All pass; without any one of the ten wires the test
that needs it fails. Not run on the board yet.

What the recordings changed in `learn.py`: the first version tried its codings in a fixed order with fixed tolerances and fitted 6,851 of the 8,106 signals (on paper; not all of these
fits were good ones). Now the description that takes the fewest bits wins, there are two more codings (pulses of up to eight kinds, and a space that grows with a
number), a frame may come without its header or with another one, and programs for such protocols take the number of the header in the first host word.
The new learner was checked against 3,000 invented protocols on paper and 200 on the RTL.
Run 51573325547 (24 Dec 2026) said 8,034 back. Of the other 72, four were the test's own mistakes (it counted the rests from the planned end of a frame, not
the real one, and stopped before a slow frame was out), four had a first mark that is a counter overflow, one was longer than the limit of 8 s, 17 were too noisy and 46 have no frame.
Since then a receiver that ends its marks at the wrong time is recognised by the time from mark to mark, and what has no coding is repeated as heard.

**The bench for a real remote** (`fpga/basys3/remote.py`): runs in CI with the RTL for a board and 17 recordings for a hand; the chip hears its own LED.

## Open items

- Nothing has been fabricated: every result is simulation, proof, analysis or
  the FPGA.

## Physical evolution and closed-GDS results

### Area-driven RTL decisions (v1 pre-layout)

Measured with Yosys against the IHP `sg13cmos5l` library:

- A 16-bit, n-bit-per-cycle CRC cost 20,000 um^2 **per core**. Serial
  protocols feed CRCs one bit per instruction anyway, so the CRC became a
  1-bit engine fed automatically by 1-bit shifts: ~200 um^2.
- The fetch was pipelined (an instruction register with a host-write
  bypass) to take the IMEM read mux out of the execute path. It is
  architecturally invisible, which the co-simulation and an explicit
  invariant check prove. Estimated critical path: 15.4 ns to 14.3 ns (typical).
- The datapath feeding the shared shifter, CRC and justify units was moved
  out of the execute `always` block. This removed a false combinational loop
  that Verilator flagged (`UNOPTFLAT`) and shortened the critical path from
  14.3 ns to 12.8 ns (typical). The co-simulation, mutation and formal
  suites were rerun after the change.
- Dropping computed jumps (`out pc`) was measured to save only ~10%, so the
  ISA was kept intact.

### Tiny Tapeout flow history (LibreLane + OpenROAD on IHP SG13CMOS5L)

The GitHub `gds` action (LibreLane + OpenROAD) is the authoritative check.
Early v1 runs hit routing congestion on the 3-layer signal stack, which drove
the v2 move from shared flop-based IMEM to four dedicated IHP `256x32` SRAM
macros:

| stage | symptom | cause | fix |
|---|---|---|---|
| v1 runs 1-2 | `GPL-0302 target density too low`, then `GRT-0010 Instance _061735_ is not placed` | IHP I/O pad output drivers (`IOPadOut4mA/16mA/30mA`) lacked `dont_use`, so ABC picked 120 x 120 um pads as buffers | `"EXTRA_EXCLUDED_CELLS": ["sg13cmos5l_IOPad*"]` in `src/config.json` |
| v1 run 3 | placement at **67% utilization** (55,364 cells, 764,000 um^2) | LibreLane synthesis + buffering was ~1.65x larger than bare `synth; abc` | halved flop IMEM from 64 to 32 words (-23% area) |
| v1 run 7 | placement 44.9%, 0 setup violations, but **Metal3 horizontal routing at 104%** (102,358 DRVs) | 2.4:1 wide die with Metal2-Metal4 signal routing; shared flop IMEM read muxes saturated Metal3 | v1 fallback to 3 cores, then redesigned in v2 to **4 per-core IHP `256x32` SRAM macros** (eliminating 768 IMEM flops and all shared read muxes) |
| v2 (`v4-both`) | **clean GDS closure** with 4 cores and 1,024 instruction words | per-core SRAM banks cut standard cells to 34,183 (52.5% utilization) and removed horizontal mux congestion | custom PDN stripes + pin-diode flow (`librelane_plugin_polyglot.py`, `src/pdn_cfg.tcl`) |
| v2.1 attempts | 16.67 ns target: 6 h timeouts (detailed routing stuck at 200, then 6 Metal2 shorts), then 536 DRC / 17 LVS / setup -4.44 ns | the critical path is SRAM clk->q (5.37 ns) plus decode/execute in one cycle, too long for 60 MHz at the slow corner; `GRT_ADJUSTMENT` 0.22 cut router capacity 14 % | back to 25 ns and `GRT_ADJUSTMENT` 0.1 |
| v2.1 on the v2 config | routes (all green) but sits at the edge: Metal3 72 %, **77 global-routing overflows** | the ABC `DELAY 4` script left ~9,000 synthesis buffers | `SYNTH_STRATEGY "AREA 0"` (no ABC buffering): Metal3 50 %, 2 overflows, but ~4 ns slower post-CTS, which failed slow-corner setup |
| v2.1 (`v21-am6`) | **clean closure**, 1 h 16 min flow, slow-corner setup +2.76 ns | | `AREA 0` + `PL_RESIZER_SETUP_SLACK_MARGIN 6` (post-CTS timing repair on every path within 6 ns of failing) |
| v2.1 (`v21-postgrt`) | post-CTS repair reached about +5.7 ns, but the routed design signed off at +2.76: real wires cost ~3 ns and nothing repaired timing after routing. Of the 51 paths that would fail at 48 MHz, 31 were SRAM clk->q (5.46 ns) -> decode -> pin merge with ~1 ns slews on weak buffers, and 20 started at the host write strobe (the worst carried a 51-buffer chain inserted by setup repair) | `RUN_POST_GRT_RESIZER_TIMING` is off by default in LibreLane | `RUN_POST_GRT_RESIZER_TIMING` + `GRT_RESIZER_SETUP_SLACK_MARGIN 5`: slow setup **+5.63 ns**, fast hold +0.026 ns, 54 min flow. Also tried: setup margin 10 (failed fast-corner hold), `DELAY 1/2` synthesis (Metal3 58 %, slower) |
| v2.2 predecode (25 ns flow) | all green, but only 19.37 -> 18.73 ns: the worst path (SRAM -> pin merge) ran through `buf_1` fanout trees with ~1 ns slews, which repair left alone because it had slack at 25 ns | the flow optimises to the constraint, not beyond it | set `CLOCK_PERIOD` to the real target and the repair margins small (PL 1, GRT 0.5). Full builds: 18 ns +0.72, 16.67 ns +0.73, 15.38 ns +0.58, 14.29 ns +0.07 (all clean): the period, not the margin, sets the result |
| v2.2 (`v22-pm70`, gds #111) | at 14.29 ns the post-GRT worst path was still SRAM -> OUT shift/rotate -> pin merge | pin windows were rotated after the SRAM-derived `is_set` mux | windows formed from configuration first (formally equivalent): post-GRT WNS before repair -2.62 -> -2.15 ns; routed **+0.093 ns at 14.29 ns (70.4 MHz)**, fast hold +0.008 -> +0.034 ns |
| v2.3 (`v22-pr73`, gds #117) | at 13.33 ns (75 MHz) post-GRT repair stopped at -1.26 ns: all worst paths ran core0 SRAM -> OUT logic -> the shared `pout`/`poe` register (4-core merge, SRAMs up to 1.3 mm apart); tighter targets no longer helped | one cluster-level pin register fed combinationally by all four cores | per-core pin-write registers + retimed pin state (proven cycle-exact): 75 MHz probe -1.26 -> -0.48 ns, CTS hold buffers 2,133 -> 15; full builds 13.33 ns -0.14 (13.47 ns), **13.70 ns +0.074 (13.63 ns, 73.4 MHz)** |
| v3.0 (`v3-lcu-crc32`, run 46745551620) | added Universal PHY LCU (NRZ/NRZI/Manchester/BMC, bit-stuffing, differential drive) and 32-bit CRC per core (+3,817 stdcells) | 1-bit LCU path kept parallel to the main shift path (`lc_in_act`/`lc_out_act`) so non-LCU paths stay shallow | GRT probe closed post-GRT setup +0.187 ns / hold +0.070 ns (6 overflows); full build closed **13.70 ns +0.098 ns (13.60 ns, 73.5 MHz)**, 0 DRC/LVS/antenna, `gl_test` and `precheck` green |
| v3.2 (`pm75-full`, run 47821551711 / main run 47885295406; final `hold-margin`, run 47967566155) | toolchain LibreLane 3.1.0.dev8 cost 0.07 ns at 13.70 ns (-0.069 ns, 4 endpoints); the 13.33 ns fix left only +0.009 ns of fast-corner hold | weak drivers with 1.84 ns slew on the `sh16[3]` shifter-select fanout; `MAX_TRANSITION_CONSTRAINT` 0.75 (0.6 was worse, `MAX_FANOUT_CONSTRAINT` 16 did not help); hold risk from `GRT_RESIZER_HOLD_SLACK_MARGIN` 0.05 | `MAX_TRANSITION_CONSTRAINT` 0.75 closed **13.33 ns +0.223 ns (13.107 ns, 76.3 MHz)** with fast hold +0.009 ns; `GRT_RESIZER_HOLD_SLACK_MARGIN` 0.1 then gave the v3.2 sign-off: 13.33 ns, setup +0.075 ns (worst path 13.255 ns, 75.4 MHz), fast hold +0.067 ns, 0 DRC/LVS/antenna, `gl_test` and `precheck` green |
| v3.3 (main `147061b`, run 48688253512) | the TT action moved to LibreLane 3.1.0rc1; `pg_cluster.v` declared `lc_err` after its use, which Icarus 13 rejects | | `lc_err` declared before use (same logic), same constraints: **13.33 ns, setup +0.267 ns (worst path 13.063 ns, 76.6 MHz), fast hold +0.069 ns**, 0 setup/hold violations in any corner, 0 DRC/LVS/antenna, `gl_test`, `precheck` and `gl_lockstep` green |
| v3.5 tapeout (main `a778560`, run 51598709603) | the TT action moved to LibreLane 3.1.0 | | same RTL and constraints; the netlist differs from v3.3 in one antenna diode fewer, one elsewhere, and filler cells: **13.33 ns, setup +0.280 ns (worst path 13.050 ns, 76.6 MHz), fast hold +0.071 ns**, 34,417 + 4 SRAM, 0 setup/hold violations in any corner, 0 DRC/LVS/antenna; `netlist_lec` run 51619001879 green |

### Post-PnR signoff summary (8x4 tiles; flow constraint 25 ns for v2/v2.1, 14.29 ns for v2.2, 13.70 ns for v2.3/v3.0, 13.33 ns for v3.2/v3.3)

| metric | v2 (`v4-both`) | v2.1 (`v21-am6`, gds #85/#86) | v2.1 (`v21-postgrt`, gds #95) | v2.2 (`v22-pm70`, gds #111) | v2.3 (`v22-pr73`, gds #117) | **v3.0 (`919c14d`, run 46745551620)** | **v3.2 (`hold-margin`, run 47967566155)** | **v3.3 (main `147061b`, run 48688253512)** |
|---|---|---|---|---|---|---|---|---|
| DRC / LVS / antenna violations | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 | **0 / 0 / 0** | **0 / 0 / 0** | **0 / 0 / 0** |
| standard cells + macros | 34,183 + 4 SRAM (52.5 %) | 26,421 + 4 SRAM (45.6 %) | 26,626 + 4 SRAM (45.9 %) | 28,154 + 4 SRAM (47.5 %) | 28,969 + 4 SRAM (49.1 %) | **32,786 + 4 SRAM (52.75 %)** | **34,729 + 4 SRAM (55.76 %)** | **34,418 + 4 SRAM** |
| wirelength | 2.42 m | 1.77 m | 1.76 m | 1.88 m | 1.94 m | **2.76 m (GRT est.)** | **2.21 m** | not recorded |
| setup slack, slow 1.08 V / 125 C | +5.06 ns | +2.76 ns (about 45 MHz) | +5.63 ns (worst path 19.37 ns, 51.6 MHz) | +0.093 ns at 14.29 ns (worst path 14.20 ns, 70.4 MHz) | +0.074 ns at 13.70 ns (worst path 13.63 ns, 73.4 MHz) | **+0.098 ns at 13.70 ns** (worst path 13.60 ns, **73.5 MHz**) | **+0.075 ns at 13.33 ns** (worst path 13.255 ns, **75.4 MHz**) | **+0.267 ns at 13.33 ns** (worst path 13.063 ns, **76.6 MHz**) |
| setup slack, typ 1.20 V / 25 C | +12.69 ns | +10.97 ns (about 71 MHz) | +12.93 ns (about 83 MHz) | +5.46 ns (8.83 ns, about 113 MHz) | +5.22 ns (8.48 ns, about 118 MHz) | **+5.316 ns** (8.38 ns, about 119 MHz) | **+5.092 ns** (8.24 ns, about 121 MHz) | **+5.193 ns** (8.14 ns, about 123 MHz) |
| hold slack, slow / typ / fast | +0.55 / not recorded / +0.055 ns | +0.34 / +0.12 / +0.0005 ns | +0.38 / +0.15 / +0.026 ns | +0.40 / +0.17 / +0.034 ns | +0.40 / +0.17 / +0.030 ns (0.25 ns clock uncertainty included) | **+0.319 / +0.145 / +0.032 ns** (0.25 ns clock uncertainty included) | **+0.398 / +0.194 / +0.067 ns** | **+0.532 / +0.248 / +0.069 ns** |
| max-cap / max-slew violations (slow) | 0 / 21 | 0 / 6 | 0 / 6 | 0 / 9 | 0 / 12 | **0 / 11** | **0 / 16** | **0 / 8** |
| total power (typ) | 6.37 mW | 6.48 mW | 6.48 mW | 11.3 mW (at 70 MHz) | 13.0 mW (at 73 MHz) | **13.79 mW** (at 73 MHz) | **19.69 mW** (at 75 MHz) | **19.7 mW** (at 75 MHz) |
| flow time | 3 h 03 | 1 h 16 | 54 min | 64 min | 85 min | **2 h 22** | 1 h 42 | 2 h 43 |

v3.3 figures are from `tt_submission/stats/metrics.csv` of main gds run 48688253512 (LibreLane 3.1.0rc1; the slow-corner slews are 8 nets, 1 at typ and 1 at fast).

v3.2 cell count, wirelength, typical-corner setup, slow/typ hold, slew
count and power are from `tt_submission/stats/metrics.csv` of the main gds
run 47995399584 (commit 99b7a94, the same tree as `hold-margin` @5a08b66);
its slow setup (+0.075 ns) and fast hold (+0.067 ns) match run 47967566155.
Power is OpenROAD's estimate at the 13.33 ns flow clock (internal 16.66 +
switching 2.99 + leakage 0.04 mW).

The remaining slew violations are long nets into SRAM input pins (the SRAM
library is characterized to 0.595 ns input transition); timing still closes
with margin.

Lessons: early area estimates from a plain Yosys run were 1.65x optimistic
for this flow, and on this stack the real budget is horizontal wiring on
Metal3, not cell area. Moving instruction memory into four hard SRAM macros
both freed Metal3 and multiplied total instruction capacity from 32 shared
words to 1,024 words (256 per core).

## How to run everything

```sh
cd test && make                                  # 19 protocol tests, RTL
cd test && make GATES=yes PDK_ROOT=...           # 19 protocol tests, gate level
python3 test/cosim/run_cosim.py --seeds 200 --cov   # lock-step co-simulation
python3 test/cosim/mutate.py                     # mutation score
python3 test/sigrok/runner.py --mutants 12       # 100 programs vs sigrok + device models, with mutants
python3 test/sigrok/xcheck_fast.py               # fast-forward bit-exact vs single-step
PG_TIMING_XCHECK=1 python3 test/sigrok/runner.py # 100 programs + every .timing contract against the model
python3 heldout/run.py                           # the 8 held-out protocols
python3 test/proto/test_onewire.py               # + test_spi_target, test_i2c_target, test_usb_ls_rx, test_four_cores, test_can, test_can_rx, test_swd, test_dshot, test_dmx512, test_lin, test_ir_nec, test_midi, test_edge_capture, test_usb_fs_enum, test_learn_replay, test_mil1553, test_can_ext_fd, test_eth_10baset, test_usb_pd_bmc, test_spdif, test_fpga_i2c_bench, test_fpga_uart_bench, test_fpga_spi_bench, test_timing_proof
python3 tools/gl/lockstep.py --netlist tt_um_polyglot.v --pdk $PDK_ROOT/ihp-sg13cmos5l --seeds 8 --cycles 200000  # RTL vs gate level, lock-step
cd formal && sby -f pg_core.sby                  # proofs (also pg_fifo, pg_fifo_pair, pg_host_spi, pg_pinmerge_retime)
```
