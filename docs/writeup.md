# Polyglot: competition write-up

**Polyglot** is a programmable, cycle-exact protocol emulator ASIC for the
Jane Street protocol emulator competition on Tiny Tapeout (IHP 130 nm
SG13CMOS5L, 8x4 tiles). It has no protocol in hardware. Four small processors
(cores), each with its own IHP `256x32` SRAM bank (1,024 instructions in all),
move bits between pins and FIFOs at exact clock ticks; hardware CRC-16/32 and
a line-coding unit take the bit-level work that software cannot do in time.
Every protocol is a program, so the chip can speak protocols that did not
exist, or were not chosen, when it was taped out.

## 1. Architecture

* **4 cycle-exact cores.** Every instruction takes exactly `1 + delay` ticks
  (`delay` 0..31) unless it stalls on a wait or a FIFO; this timing contract is
  proven on the RTL by unbounded k-induction. Each core has a 16.8 fractional
  clock divider and an edge-sync DPLL on `JMP_PIN`.
* **Protocol-native datapath.** X/Y registers, 16-bit shift registers with
  autopush/autopull, joinable FIFOs (4+4, or 8 deep one way), side-set on up to
  3 pins with any instruction, open-drain mode, `wait match` on a multi-pin
  pattern, 8 inter-core flags and a free-running timer.
* **Line coding and framing in hardware.** NRZ, NRZI, Manchester and BMC
  encode/decode, programmable bit stuffing, differential drive, and a 16/32-bit
  serial CRC fed by the shifts.
* **Host debug.** SPI host port (`ID 0x504702` at `0xA5`): load banks,
  start/stop, single-step, inject instructions, read registers and CRC,
  internal core-to-core loopback.

## 2. Silicon sign-off (tapeout netlist: main `147061b`, gds run 48688253512)

* Declared clock **60 MHz**; all programs give `clkdiv` for 60 MHz.
* Signed off at 13.33 ns: worst slow-corner path **13.063 ns = 76.6 MHz** at
  1.08 V / 125 C, **3.60 ns** of setup margin at 60 MHz; hold slack +0.069 ns
  (fast) / +0.248 (typ) / +0.532 (slow); 0 setup or hold violations.
* DRC / LVS / antenna **0 / 0 / 0**; 34,418 standard cells + 4 SRAM macros;
  19.7 mW typical at 75 MHz. Waived and disclosed: 424 power-grid reports from
  a checker that does not see the SRAM supply stripes (LVS proves them), 188
  Magic overlap reports at the SRAM edges (KLayout DRC clean), 8 slow-corner
  max-slew reports.

## 3. Program library: 100 programs, 4 held-out

`programs/` holds **100 protocol programs**: UART family (8N1, parity, 9-bit,
RS-485, LIN, DMX512, MIDI, S.BUS, Modbus RTU), SPI (modes 0-3, 16-bit, QSPI,
target), I2C master and clock-stretching target, 1-Wire, CAN 2.0A/B TX/RX,
CAN FD, USB 1.1 low- and full-speed TX/RX, USB-PD BMC, S/PDIF, 10BASE-T with
CRC-32, MIL-STD-1553B, ARM SWD, JTAG, DShot600, WS2812, IR remotes, DALI,
ARINC 429, AX.25 HDLC, VGA sync and a logic-analyser edge capture.

**Held-out round.** A pool of 16 protocols and the draw rule were committed
first; a public random beacon (drand round 6728181) then drew four: SAE J2716
SENT, Atmel PDI, Sega Maple Bus and the Commodore IEC bus. All four were
written on the frozen hardware, with no tool change, and pass their judges
([`heldout/RESULTS.md`](../heldout/RESULTS.md)).

## 4. Verification

| layer | scope | result |
| --- | --- | --- |
| Outside decoders and device models | all 100 programs vs `sigrok-cli`, independent decoders or reactive device models (`protocols.yaml`) | **100 / 100** |
| Timing contracts, static | 225 `.timing` contracts on all 100 programs, `--require-pass --require-contract` in CI | **225 / 225 proven** |
| Timing contracts vs the model | every observed interval of every contract during the 100 cases (`PG_TIMING_XCHECK=1`) | **204 / 205 observed, 0 disagree** |
| Held-out protocols | 4 drawn by drand from a sealed pool of 16 | **4 / 4** |
| RTL vs golden model | lock-step co-simulation, random programs, host traffic and pins (`verify.yaml`) | 2.5 M cycles, 0 mismatches; 42/42 RTL mutants caught |
| Formal | timing contract, FIFO and SPI invariants (SymbiYosys, unbounded); Hardcaml re-implementation equivalent (7 proofs) | proven |
| Gate level | cocotb suite on the netlist (`gl_test`); RTL vs post-PnR netlist lock-step, pins + 1,430 register bits every cycle (`gl_lockstep`, run 48709498902) | pass; 6.4 M cycles, 0 mismatches |
| Basys 3 FPGA | 20 automated multi-core jobs over an ESP32 SPI bridge (`fpga/basys3/runall_results.txt`); live `fx2lafw` captures decoded by sigrok | 20 / 20; 6 / 6 clean decodes |

Not claimed: a formal netlist-vs-RTL equivalence proof (see
[open items](verification.md#open-items)), or any silicon result.

## 5. Reproducing the hardware results

1. Build or program `fpga/basys3` on a Digilent Basys 3 and connect the ESP32
   SPI bridge to `JA1-JA5` + `GND` ([fpga/basys3/README.md](../fpga/basys3/README.md)).
2. Run the 20-job suite, with the bridge's serial port:

   ```bash
   python tools/polyglot/fpga_runall.py --port <serial port>
   ```

3. Logic-analyser sweep: `python fpga/basys3/la_sweep.py --port <serial port> --bank JC`
   with an `fx2lafw` analyser on Pmod `JC`.

Full details: [verification.md](verification.md), [timing.md](timing.md),
[programs.md](programs.md).
