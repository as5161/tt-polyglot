![](../../workflows/gds/badge.svg) ![](../../workflows/docs/badge.svg) ![](../../workflows/test/badge.svg) ![](../../workflows/verify/badge.svg) ![](../../actions/workflows/netlist_lec.yaml/badge.svg) ![](../../actions/workflows/protocols.yaml/badge.svg) ![](../../actions/workflows/hardcaml_equiv.yaml/badge.svg)

# Polyglot: a chip that learns protocols after it is made

Polyglot is an open-source, general-purpose **protocol emulator ASIC** for the
[Jane Street Protocol Emulator competition](https://tinytapeout.com/competitions/jane-street-tt-protocol-emulator/)
on Tiny Tapeout (IHP 130 nm CMOS5L, 8x4 tiles).

It contains **no UART, no SPI, no I2C**. It has four small cycle-exact
processors whose instructions are about pins, shift registers and time, and
every protocol is a program. The idea in one line:

> **A protocol is a program with a proven clock.** Every pin change lands on
> a cycle fixed by the program text, and that is a *proven property of the
> hardware for every possible program*, not a property of the 100 programs we
> happened to test. Programs are written once, checked statically before they
> run, and judged by decoders that share no code with Polyglot.

```
              ┌───────────────── Host SPI Port ───────────────────┐
 RP2350 ─SPI─►│ load SRAMs / start / step / inject / FIFOs / dbg  │
              └──┬────────────┬────────────┬────────────┬─────────┘
           ┌─────▼────┐ ┌─────▼────┐ ┌─────▼────┐ ┌─────▼────┐  each core:
           │  core 0  │ │  core 1  │ │  core 2  │ │  core 3  │  256-word SRAM bank,
           │ 256w RAM │ │ 256w RAM │ │ 256w RAM │ │ 256w RAM │  X, Y, ISR, OSR,
           │ div  CRC │ │ div  CRC │ │ div  CRC │ │ div  CRC │  16.8 fractional
           │ TX⇅RX    │ │ TX⇅RX    │ │ TX⇅RX    │ │ TX⇅RX    │  divider + DPLL,
           └─────┬────┘ └─────┬────┘ └─────┬────┘ └─────┬────┘  joinable FIFOs, CRC-16/32,
                 │            │            │            │       LCU (NRZ/NRZI/Manch/BMC),
                 └──────── 8 flags ── timer ── pin arbitration  side-set, open-drain
                       ui[4:0]  uo[6:0]  uio[7:0] (bidirectional)
```

## Claims and evidence

Every claim below links to the thing that checks it. CI runs all of it on
every push; the board results are committed raw logs and captures.

| claim | result | evidence |
|---|---|---|
| **Never late, for any program**: an instruction takes exactly `1 + delay` ticks and can only be held up by a WAIT, a full RX FIFO or an empty TX FIFO | proved, unbounded k-induction, instruction memory a free input | [`formal/pg_core.sby`](formal/pg_core.sby), properties in [`src/pg_core.v`](src/pg_core.v) (`ifdef FORMAL`), CI [`verify`](../../actions/workflows/verify.yaml) |
| **The tapeout netlist is the RTL** | **7,627 / 7,627** points proved equal (all 2,329 flops paired; outputs, SRAM inputs, next state, clock, reset); 13 / 13 planted netlist bugs caught | [`tools/gl/lec/`](tools/gl/lec), CI [`netlist_lec`](../../actions/workflows/netlist_lec.yaml) after every gds run, [details](docs/verification.md#formal-equivalence-the-rtl-vs-the-tapeout-netlist) |
| **100 protocols, each judged from outside** | **100 / 100** against `sigrok-cli` decoders, decoders written from the specs, or reactive device models | [`test/sigrok`](test/sigrok), CI [`protocols`](../../actions/workflows/protocols.yaml), [list](docs/programs.md) |
| **Protocols it was not built for** | **8 of 8 in two rounds** drawn by a public random beacon from sealed pools, written on the frozen hardware | [`heldout/RESULTS.md`](heldout/RESULTS.md) |
| **Every program's timing checked before it runs** | 225 / 225 `.timing` contracts on all 100 programs proved statically; 204 / 205 observed on the model, 0 disagree | [`tools/polyglot/timing.py`](tools/polyglot/timing.py), [docs/timing.md](docs/timing.md), CI [`verify`](../../actions/workflows/verify.yaml) |
| **Signed-off silicon** | **76.6 MHz** at the slow corner (1.08 V / 125 C), 3.60 ns margin at the declared 60 MHz, DRC / LVS / antenna 0 / 0 / 0 | gds run 48688253512 (tapeout netlist `147061b`), [physical](#physical-closed-gds-librelane--ihp-sg13cmos5l-8x4-tiles) |
| **It runs on real hardware** | Basys 3 at 60 MHz: run-all **20 / 20** (14 Dec 2026); logic-analyser sweep with the model's own decoders on the captured pins, **JC 13 / 13, JB 7 / 7** (16-17 Dec 2026) | [`fpga/basys3`](fpga/basys3), raw logs, `.sr` captures and the bitstream SHA-256 |
| **An independent second implementation** | Hardcaml re-implementation proved equivalent to the Verilog, 7 / 7 | [`hardcaml/`](hardcaml), CI [`hardcaml_equiv`](../../actions/workflows/hardcaml_equiv.yaml) |

Not claimed: any silicon measurement (nothing has been fabricated yet).

## What it speaks today: 100 programs

[`programs/`](programs) holds **100 protocol programs** (2,105 words in all,
4 to 122 words each), plus the held-out programs in [`heldout/`](heldout).
Full list with sizes and checkers: [docs/programs.md](docs/programs.md).

| family | programs |
|---|---|
| UART family (20) | 8N1/8E1/9-bit TX/RX, 9-bit multidrop **address filtering**, RTS/CTS flow control, **auto-baud**, RS-485, Modbus RTU TX/RX (**hardware CRC-16**), MIDI, S.BUS TX/RX (inverted 8E2, parity in the CRC unit), DMX512 TX/RX, LIN TX/RX (BREAK detection), IrDA SIR TX/RX (3/16 pulses, per-pulse re-timing) |
| synchronous serial (22) | SPI modes 0-3, 16-bit, LSB-first, SPI target, I2C master/target (clock stretching), Microwire 93C46, MDIO Clause 22, **JTAG master (walks the TAP itself)**, SWD, **QSPI quad-output flash read**, **SD card SPI and native-bus commands with CRC7 in hardware**, TM1637, HX711, 74HC595, MAX7219, TLC5620, NES/SNES pad |
| single-wire / pulse-coded (14) | 1-Wire standard and **overdrive**, AM2302/DHT22, WS2812 TX/RX, APA102, DShot600, Wiegand TX/RX (`wait match` on two lines), PS/2 device and **host (both directions)**, HDMI-CEC with ACK, DALI TX/RX |
| automotive, avionics, industrial (7) | CAN 2.0A/B TX/RX, CAN FD BRS TX, **SAE J1850 VPW (CRC-8 in hardware)**, **ARINC 429 (parity in hardware)**, MIL-STD-1553B remote terminal and **bus controller** |
| USB, Ethernet, line codes (11) | USB 1.1 LS/FS TX/RX, USB-PD BMC TX, 10BASE-T TX with CRC-32, Manchester TX/RX, S/PDIF TX, **AX.25/HDLC (NRZI + zero insertion + FCS all in hardware)**, Qi wireless-power packets |
| audio and video (8) | I2S TX/RX, TDM8 (6.144 MHz from the fractional divider), PDM microphone decimator, **VGA 640x480 sync, exact to the tick**, 7-segment mux, 8080 display bus (100 ns/byte), HD44780 LCD |
| infrared, remotes, time codes (10) | NEC TX/RX, RC-5 TX/RX (Manchester in the line-coding unit), RC-6, Sony SIRC TX/RX, PT2262 433 MHz, DCF77, Morse (computed-jump element table) |
| motion, PWM, measurement (8) | PWM out, PWM capture (+-1 cycle), servo (20.000 ms exact), RC PPM, step/dir, quadrature encoder TX and **4x decoder (jump table)**, logic-analyser edge capture |

## The architecture, and how it differs

Four cores run at once, each from its own 256-word SRAM bank (1,024
instructions in all). Each core has:

- **A hard timing contract**: `1 + delay` ticks per instruction, stalls only
  on the program's own synchronisation points (proved, see above).
- **Free side-set** on up to 3 pins with any instruction, **open-drain mode**
  (I2C, SMBus, 1-Wire with no extra instructions), and **`wait match`** on a
  multi-pin pattern (`(pins & Y) == X`: USB SE0, I2C START/STOP, SPI
  `{CS_n, SCK}`) in one instruction.
- **Bit-level work in hardware**: a 16/32-bit serial CRC with programmable
  polynomial, fed for free by the shifts (Ethernet CRC-32, USB, Modbus, CAN,
  SMBus PEC, 1-Wire, CRC-5); a **line-coding unit** doing NRZ, NRZI,
  Manchester and BMC, programmable bit-stuffing/unstuffing (1..7) and
  differential drive.
- **Clocking**: a 16.8 fractional divider (exact non-integer bit rates, e.g.
  `.clkdiv 12.5` for DShot600) and an edge-sync DPLL so receivers track the
  sender.
- **FIFOs** joinable as 4+4, 8-deep TX or 8-deep RX; right-justified pushes;
  internal core-to-core loopback; 8 inter-core flags and a shared timer.
- **On-silicon debugger**: stop, single-step, inject any instruction, read
  X/Y/CRC/PC over the host SPI port.

**Compared with the RP2040 PIO**, which inspired it: PIO's four state machines
share 32 instructions; Polyglot's cores have 256 each. PIO has no CRC, no
line coding, no fractional-rate DPLL and no multi-pin `wait match`, so USB,
CAN, Ethernet, BMC and HDLC need a CPU beside it; on Polyglot each runs alone
on one core. **Compared with the other multi-core entries**, Polyglot runs four
cores (not three or a time-shared barrel), each with its own line-coding unit
and 32-bit CRC, and closes at 76.6 MHz worst case.

## Verification (details: [docs/verification.md](docs/verification.md))

| layer | result |
|---|---|
| RTL vs the tapeout netlist, formal (`tools/gl/lec`, CI `netlist_lec` after every gds run) | **7,627 / 7,627** points proved equal, every one of the 2,329 flops paired; 13 / 13 planted netlist bugs caught |
| formal properties (SymbiYosys + Z3, unbounded k-induction) | never-late timing contract for any program, FIFO, SPI and pin-retiming invariants **proved** (and found a latent SPI bug) |
| RTL-vs-RTL formal equivalence (Yosys `equiv_*`) | every timing rewrite of the core **proved** equivalent to the core it replaced |
| Hardcaml (HC-1) vs Verilog RTL | **7/7** sequential equivalence proofs |
| 100 programs vs sigrok-cli, independent decoders and device models (`test/sigrok`) | **100/100** on CI; mutation: **81 %** of 746 semantic program mutants killed; the bench's idle fast-forward is cross-checked bit-exact against single-stepping |
| `.timing` contracts, static (`--require-pass --require-contract`) | **225 / 225 proved**, none UNKNOWN; cross-checked on the model: 646,796 intervals, 0 disagree |
| held-out protocols ([`heldout/`](heldout/RESULTS.md)) | **8 of 8 in two rounds**, each with a negative control; found two bugs in sigrok's `avr_pdi` decoder, none in Polyglot |
| lock-step co-simulation, RTL vs golden model, random programs + host traffic + pins | **2.5 M cycles, 0 mismatches**, 55/55 opcode bins; **42/42** injected RTL bugs caught |
| RTL vs the post-PnR netlist, random lock-step through the SPI port | **6.4 M cycles, 0 mismatches** (32 seeds incl. FIFO stress and mid-run resets) |
| protocol tests through the real SPI port (cocotb) on the RTL and on the gate-level netlist | **19/19** on both; device-model suite **25/25** |
| Basys 3 FPGA at 60 MHz (`fpga/basys3`) | run-all **20/20**; logic-analyser sweep **JC 13/13, JB 7/7** (raw logs, captures, bitstream hash); 13 cases not measurable on that bench, with reasons |
| Verilator `-Wall` lint | clean |

## Physical (closed GDS, LibreLane + IHP SG13CMOS5L, 8x4 tiles)

The tapeout netlist is main `147061b` (v3.3), gds run 48688253512. How it got
from 51.6 to 76.6 MHz (SRAM banks, predecode stored in the SRAM, pin-path
retiming, routing fixes) is in [docs/physical.md](docs/physical.md).

| metric | tapeout netlist (LibreLane 3.1.0rc1) |
|---|---|
| DRC / LVS / antenna violations | **0 / 0 / 0** (308 antenna cells, 82 diodes) |
| standard cells + macros | 34,418 cells + 4 SRAM macros (`55.6%` utilization, `46.9%` stdcell, 2,329 flops) |
| setup slack at 13.33 ns (slow 1.08 V / 125 C) | **+0.267 ns**: the worst path needs 13.063 ns (**76.6 MHz** worst case; typ 1.20 V / 25 C: **+5.193 ns**; fast: +8.022 ns) |
| hold slack (fast / typ / slow) | **+0.069** / **+0.248** / **+0.532 ns** (0 hold violations) |
| max-cap / max-slew / max-fanout | **0** / **8** slow, 1 typ, 1 fast / **1** (reported, not failing, in Tiny Tapeout) |
| total power (typ, 75 MHz sign-off clock) | **19.7 mW** |
| waived, disclosed | 424 power-grid reports from OpenROAD's PSM, which does not see the SRAM supply stripes (LVS and the precheck prove them connected); 188 Magic "illegal overlap" reports at the SRAM edges (KLayout DRC is clean); 1 disconnected, non-critical pin |

Clock: `info.yaml` declares **60 MHz**, the board clock, which leaves
**3.60 ns** of setup margin at the slow corner. The example programs quote
`clkdiv` values for 60 MHz.

## Quick start

```sh
pip install cocotb pytest                          # + iverilog
cd tools
python -m polyglot.asm ../programs/uart_tx.pga     # listing
python -m polyglot.asm ../programs/uart_tx.pga --check-timing   # prove its .timing contracts
python -m polyglot.run ../programs/uart_tx.pga --push 0x48,0x69 --vcd uart.vcd   # simulate, no hardware
cd ../test && make                                 # 19 cocotb protocol tests on the RTL
python3 sigrok/runner.py                           # all 100 programs vs their outside judges
```

On the demo board: `firmware/polyglot_mp.py` (MicroPython, RP2350). Writing
a new protocol: [docs/programming.md](docs/programming.md).

## Repository

| path | contents |
|---|---|
| `src/` | RTL: `pg_core.v` (core), `pg_cluster.v` (banks, FIFOs, pins, registers), `pg_bank.v` (SRAM bank), `pg_host_spi.v`, `pg_fifo.v` (`pg_fifo` and the joinable `pg_fifo_pair`), `project.v` (top) |
| `programs/`, `heldout/` | 100 protocol programs ([list](docs/programs.md)); held-out rounds (sealed pools, draws, programs, results) |
| `tools/polyglot/` | assembler (`asm.py`), static timing checker (`timing.py`), cycle-accurate golden model (`sim.py`), simulator CLI (`run.py`), host driver (`host.py`), FPGA run-all |
| `tools/gl/` | netlist equivalence (`lec/`), RTL-vs-netlist lock-step (`lockstep.py`), gate-level helpers |
| `test/` | cocotb protocol tests, `sigrok/` outside-judge suite, `proto/` device models, `cosim/` co-simulation and mutation testing |
| `formal/` | SymbiYosys property proofs, Hardcaml equivalence (`hc_equiv.ys`) |
| `hardcaml/` | independent Hardcaml (HC-1) implementation, proved equivalent to `src/` |
| `fpga/basys3/` | Basys 3 top, ESP32 bridge, logic-analyser sweep, committed board results |
| `librelane_plugin_polyglot.py`, `flow/`, `src/pdn_cfg.tcl` | SRAM power-stripe and pin-diode flow steps, adapted (Apache-2.0) from kdp1965/ihp-um-janestreet-prism via josusanmartin/wirelingo |
| `docs/` | [ISA](docs/isa.md), [registers & SPI](docs/registers.md), [writing a protocol](docs/programming.md), [write-up](docs/writeup.md), [verification](docs/verification.md), [timing contracts](docs/timing.md), [physical](docs/physical.md), [datasheet](docs/info.md) |

## Pinout

| pin | function |
|---|---|
| `ui[4:0]` | general inputs (pin space 16-20) |
| `ui[7:5]` | host SPI CS_n / SCK / MOSI |
| `uo[6:0]` | general outputs (pin space 8-14) |
| `uo[7]` | host SPI MISO |
| `uio[7:0]` | general bidirectional (pin space 0-7) |

## AI use

Designed and built with an AI assistant (Claude). How that was made
trustworthy, and the bugs it introduced and then caught, are described in
[docs/verification.md](docs/verification.md#use-of-ai-tools).

## License

Apache-2.0
