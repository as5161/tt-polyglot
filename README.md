![](../../workflows/gds/badge.svg) ![](../../workflows/docs/badge.svg) ![](../../workflows/test/badge.svg) ![](../../workflows/verify/badge.svg) ![](../../actions/workflows/hardcaml_equiv.yaml/badge.svg)

# Polyglot: a chip that learns protocols after it is made

Polyglot is an open-source, general-purpose **protocol emulator ASIC** for the
[Jane Street Protocol Emulator competition](https://tinytapeout.com/competitions/jane-street-tt-protocol-emulator/)
on Tiny Tapeout (IHP 130 nm CMOS5L, 8x4 tiles).

It contains **no UART, no SPI, no I2C**. It has four tiny cycle-exact
processors whose instructions are all about pins, shift registers and time.
Every protocol is a program, so the chip can be taught protocols nobody
planned for.

```
              ┌───────────────── Host SPI Port ───────────────────┐
 RP2350 ─SPI─►│ load SRAMs / start / step / inject / FIFOs / dbg  │
              └──┬────────────┬────────────┬────────────┬─────────┘
           ┌─────▼────┐ ┌─────▼────┐ ┌─────▼────┐ ┌─────▼────┐  each core:
           │  core 0  │ │  core 1  │ │  core 2  │ │  core 3  │  256x24 SRAM bank,
           │ 256w RAM │ │ 256w RAM │ │ 256w RAM │ │ 256w RAM │  X, Y, ISR, OSR,
           │ div  CRC │ │ div  CRC │ │ div  CRC │ │ div  CRC │  16.8 fractional
           │ TX⇅RX    │ │ TX⇅RX    │ │ TX⇅RX    │ │ TX⇅RX    │  divider + DPLL,
           └─────┬────┘ └─────┬────┘ └─────┬────┘ └─────┬────┘  joinable FIFOs, CRC-16/32,
                 │            │            │            │       LCU (NRZ/NRZI/Manch/BMC),
                 ?            ?            ?            ?       side-set, open-drain
                 └──────── 8 flags ── timer ── pin arbitration
                       ui[4:0]  uo[6:0]  uio[7:0] (bidirectional)
```

## What it speaks today: 100 programs, every one checked against an outside decoder

[`programs/`](programs) holds **100 protocol programs** (2,105 words in all,
4 to 122 words each). Every one is run on the cycle-accurate model and checked
by something that shares no code with it: a **sigrok-cli** decoder, an
**independent decoder written from the spec**, or a **reactive device model**
(EEPROM, PHY, SD card, JTAG TAP, PS/2 keyboard...) that answers on the pins and
checks the timing. Full list with sizes and checkers: [docs/programs.md](docs/programs.md).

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

Four cores run concurrently on independent 256-word SRAM banks (1,024 words
total). Both `i2c_target` (79 words) and `usb_ls_rx` (49 words) fit comfortably
in a single core's bank, and the test suite runs all four cores simultaneously
(including a 256-word Page 0 <-> Page 1 crossing test).

## What makes the architecture different

- **A hard timing contract**: every instruction takes exactly `1 + delay`
  ticks. Stalls change nothing but side-set pins. These properties are
  **formally proven** (unbounded k-induction), not just simulated.
- **Per-core SRAM banks**: 4 cores (`AW=8`), each with its own 256 x 24-bit
  instruction bank in an IHP `256x32` SRAM macro (`0x400 + 0x100*core`).
- **Free side-set**: up to 3 pins change in parallel with any instruction,
  with a per-instruction enable bit so no delay bits are sacrificed.
- **Open-drain mode**: I2C, SMBus and 1-Wire with no extra instructions.
- **`wait match`**: wait for a multi-pin pattern (`(pins & Y) == X`), for
  example USB SE0, I2C START/STOP, or SPI `{CS_n, SCK}`, in one instruction.
- **Serial CRC-16/32 engine per core** with programmable 16- or 32-bit
  polynomial (`POLY` + `POLY_HI`), fed for free by 1-bit shifts (Ethernet
  CRC-32, USB-PD, Modbus, USB, CCITT, SMBus PEC, 1-Wire, CRC-5).
- **Universal PHY Line Coding Unit (LCU)** per core: hardware NRZ, NRZI,
  Manchester (Thomas / IEEE 802.3), and BMC (USB-PD / S/PDIF) on 1-bit
  pin shifts, with programmable bit-stuffing/unstuffing (1..7) and
  differential `{!b, b}` output.
- **Fractional clock divider** (16.8): exact non-integer bit rates (`.clkdiv 12.5` for DShot600, `.clkdiv 4.5`).
- **Edge-sync DPLL**: the divider re-phases on a `JMP_PIN` edge, so a receiver tracks the sender's clock.
- **Joinable FIFOs**: 4+4, 8-deep TX or 8-deep RX from the same storage (a mode change empties them, never exposes stale words).
- **Internal loopback** (`R_LOOP`): cores talk to each other over pins 0-7 without external wires (used by the self-tests).
- **`pgasm --check-timing`**: static control-flow + cycle analysis of a program before it touches silicon.
- **Right-justified pushes**: bytes arrive as bytes, whatever the shift direction.
- **`mov pins, !pins`**: one-instruction NRZI / toggle encoding.
- **On-silicon debugger**: stop, single-step, inject any instruction, read
  X/Y/CRC/PC.
- **Glitch-free host FIFO reads**: a word is consumed only after it has been
  completely clocked out.

## Verification (details: [docs/verification.md](docs/verification.md))

| layer | result |
|---|---|
| lock-step co-simulation, RTL vs golden model, random programs + host traffic + pins, ~55 fields/cycle | **2.5 M cycles, 0 mismatches**, 55/55 opcode bins |
| mutation testing of the checker (`test/cosim/mutate.py`, CI) | **42/42** injected RTL bugs caught; a mutant whose pattern no longer matches the RTL now fails the job instead of being skipped |
| RTL-vs-RTL formal equivalence (yosys `equiv_*`, SymbiYosys) | every v2.2 timing rewrite of the core **proven equivalent** to the previous core (both fetch modes, all outputs and next-state functions); the v2.3 pin-state retiming **proven** cycle-exact against the shared pin register it replaces (k-induction) |
| formal (SymbiYosys + Z3, unbounded) | timing contract, FIFO and SPI invariants **proven** (and found a latent SPI bug) |
| protocol tests through the real SPI port (cocotb, RTL) | **19/19** (includes USB-LS TX->RX loopback, CAN TX, 4-core + 256w page crossing, fractional `clkdiv`, DPLL, FIFO join and FIFO-join-clears, `R_LOOP` UART showcase) |
| protocol device-model suite (golden model) | **25/25** (1-Wire, SPI target, I2C target, USB-LS RX, USB 1.1 FS 12 Mbit/s enumeration, CAN 2.0A TX/RX, CAN 2.0B Extended & CAN FD BRS, 4-core simultaneous, SWD vs ADIv5 SW-DP, DShot600, DMX512, LIN, NEC IR, MIDI, edge capture, learn-and-replay synthesis, MIL-STD-1553B RT, 10BASE-T 10 Mbit/s TX + CRC-32, USB-PD 300 kbit/s BMC, S/PDIF 3 Mbit/s BMC, Basys 3 I2C, UART, SPI and four-core benches, `.timing` proofs; all new v3.0 suites include independent decoders and kill 100% of injected program mutants) |
| same cocotb suite on the IHP gate-level netlist | passing on CI (`gl_test`) |
| RTL vs the post-PnR netlist, random lock-step through the SPI port (24 pins + 1,430 named register bits every cycle) | **6.4 M cycles, 0 mismatches** on CI (`gl_lockstep.yaml`, 32 seeds incl. FIFO stress and mid-run resets); a seed with no activity, or fewer compared bits than the floor after exclusions, now fails. This is simulation, not a formal netlist proof (see [open items](docs/verification.md#open-items)) |
| Hardcaml (HC-1) vs Verilog RTL formal equivalence (Yosys `equiv_induct`) | **7/7** sequential equivalence proofs passing on CI (`hardcaml_equiv.yaml`) across core, cluster, FIFO, SPI, and top-level hierarchy |
| `.timing` contracts, static (`pgasm --check-timing --require-pass --require-contract`) | **all 100 programs** carry contracts: **225 / 225 proven** (PASS), none UNKNOWN; CI fails on any contract that is not proven or any program without one |
| the same contracts against the cycle-accurate model under every protocol case (`PG_TIMING_XCHECK=1 test/sigrok/runner.py`) | **204 of the 205** contracts of the 94 programs run on the shared bench observed (646,796 intervals, counted in the core's own ticks), **0** disagreeing with the static analysis; a planted off-by-one in the analyser is caught |
| held-out round: 4 protocols drawn by a public random beacon from a pool sealed beforehand ([`heldout/`](heldout/RESULTS.md)) | **4 / 4 fit** on the frozen hardware (SAE J2716 SENT, Atmel PDI with LDCS read-back, Sega Maple Bus, Commodore IEC with EOI), each judged by sigrok or an independent decoder plus a device model, each with a negative control; found two bugs in sigrok's `avr_pdi` decoder, none in Polyglot |
| 100 programs vs sigrok-cli decoders, independent decoders and device models (`test/sigrok`) | **100/100** on CI (`protocols.yaml`); mutation: **81 %** of 746 semantic mutants killed (65 % of 1,098 with one-tick delay mutants, most of which stay within protocol tolerance); the bench's idle fast-forward is cross-checked bit-exact against single-stepping |
| Verilator `-Wall` lint | clean |
| Basys 3 FPGA hardware-in-the-loop (`fpga/basys3`) | **20/20** automated multi-core jobs passing over ESP32 SPI bridge (`runall_results.txt`), plus live `fx2lafw` logic-analyzer captures on Pmod `JC` decoded by `sigrok-cli` (`ws2812`, `usb_ls_tx` w/ CRC-16, `ir_nec_tx`, `ir_rc5_tx`, `ir_rc6_tx`, `dali_tx`) |

## Physical (closed GDS, LibreLane + IHP SG13CMOS5L, 8x4 tiles)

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

The **tapeout netlist** is main `147061b` (v3.3: same constraints, LibreLane 3.1.0rc1 from the TT action, and a one-line declaration-order fix in `pg_cluster.v`), gds run 48688253512: worst path **13.063 ns (76.6 MHz at 1.08 V / 125 C)**, setup slack **+0.267 ns** (slow) / +5.193 ns (typ), hold slack **+0.069 ns** (fast) / +0.248 / +0.532 ns (typ / slow), 0 setup or hold violations in any corner, DRC / LVS / antenna **0 / 0 / 0**, 34,418 standard cells + 4 SRAM macros, 19.7 mW (typ), `gl_test`, `precheck` and the RTL-vs-netlist lock-step (`gl_lockstep`, run 48709498902) green.

| metric | post-PnR result (v3.3 tapeout netlist, main `147061b`, gds run 48688253512, LibreLane 3.1.0rc1) |
|---|---|
| DRC / LVS / antenna violations | **0 / 0 / 0** (308 antenna cells, 82 diodes) |
| standard cells + macros | 34,418 cells + 4 SRAM macros (`55.6%` utilization, `46.9%` stdcell, 2,329 sequential) |
| setup slack @ 13.33 ns (slow 1.08 V / 125 C) | **+0.267 ns**: the worst path needs 13.063 ns (**76.6 MHz** worst case; typ 1.20 V / 25 C: **+5.193 ns**; fast: +8.022 ns) |
| hold slack (fast / typ / slow) | **+0.069** / **+0.248** / **+0.532 ns** (0 hold violations) |
| max-cap / max-slew / max-fanout violations | **0** / **8** slow, 1 typ, 1 fast / **1** (a reported, not failing, check: Tiny Tapeout does not count them) |
| total power (typ, at the 75 MHz sign-off clock) | **19.7 mW** |
| waived checks, disclosed | 424 power-grid connectivity reports (276 VPWR, 148 VGND) from OpenROAD's PSM, which does not see the SRAM supply stripes added by `Project.ExtendPowerStripes` (`ERROR_ON_PDN_VIOLATIONS: 0`; the SRAM supplies are proven connected by LVS and the precheck); 188 Magic "illegal overlap" reports at the SRAM macro boundaries (`ERROR_ON_ILLEGAL_OVERLAPS: 0`; KLayout DRC is clean); 1 disconnected pin (not critical) |

Clock: `info.yaml` declares **60 MHz**, the board clock Tiny Tapeout has
confirmed, which leaves **3.60 ns** of setup margin at the slow corner (the
tapeout netlist closes at 76.6 MHz). The example programs quote `clkdiv` values for 60 MHz.

See [docs/verification.md](docs/verification.md) for the full routing and
signal-integrity closure history.

## Quick start

```sh
pip install cocotb pytest                          # + iverilog
cd tools
python -m polyglot.asm ../programs/uart_tx.pga     # listing
python -m polyglot.run ../programs/uart_tx.pga --push 0x48,0x69 --vcd uart.vcd   # simulate, no hardware
cd ../test && make                                 # 19 cocotb protocol tests on the RTL
python3 cosim/run_cosim.py --seeds 50 --cov        # co-simulation
```

On the demo board: `firmware/polyglot_mp.py` (MicroPython, RP2350).

## Repository

| path | contents |
|---|---|
| `src/` | RTL: `pg_core.v` (core), `pg_cluster.v` (banks, FIFOs, pins, registers), `pg_bank.v` (SRAM bank), `pg_host_spi.v`, `pg_fifo.v` (`pg_fifo` and the joinable `pg_fifo_pair`), `project.v` (top) |
| `hardcaml/` | Independent Hardcaml (HC-1) RTL implementation proven cycle-for-cycle equivalent to `src/` |
| `librelane_plugin_polyglot.py`, `flow/`, `src/pdn_cfg.tcl` | SRAM power-stripe and pin-diode flow steps, adapted (Apache-2.0) from kdp1965/ihp-um-janestreet-prism via josusanmartin/wirelingo |
| `tools/polyglot/` | assembler (`asm.py`), static timing checker (`timing.py`, `--check-timing`), cycle-accurate golden model (`sim.py`), simulator CLI (`run.py`), host driver (`host.py`) |
| `programs/` | 100 protocol programs ([list](docs/programs.md)) |
| `test/` | cocotb protocol tests, `proto/` device-model tests, `cosim/` co-simulation and mutation testing |
| `formal/` | SymbiYosys property proofs and Yosys Hardcaml HC-1 sequential equivalence (`hc_equiv.ys`) |
| `synth/`, `tools/gl/` | area / netlist / timing estimation, gate-level model helper, RTL-vs-netlist random lock-step (`lockstep.py`) |
| `firmware/` | RP2350 MicroPython host driver |
| `docs/` | [ISA](docs/isa.md), [registers & SPI](docs/registers.md), [writing a new protocol](docs/programming.md), [competition write-up](docs/writeup.md), [verification write-up](docs/verification.md), [datasheet](docs/info.md) |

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
