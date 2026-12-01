![](../../workflows/gds/badge.svg) ![](../../workflows/docs/badge.svg) ![](../../workflows/test/badge.svg) ![](../../workflows/verify/badge.svg)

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
           └─────┬────┘ └─────┬────┘ └─────┬────┘ └─────┬────┘  joinable FIFOs, CRC-16,
                 │            │            │            │       side-set, open-drain
                 └──────── 8 flags ── timer ── pin arbitration
                       ui[4:0]  uo[6:0]  uio[7:0] (bidirectional)
```

## What it speaks today (16 programs in `programs/`, all tested)

| protocol | words | notes |
|---|---|---|
| UART TX / RX | 4 / 8 | 8N1, any baud via divider, framing-error flag |
| Modbus RX | 9 | **hardware CRC-16/MODBUS** at line rate (one `.crc` line) |
| SPI master / target | 11 / 25 | mode 0, full duplex, auto CS_n, reactive target with MISO tri-state |
| I2C master / target | 19 / 79 | open-drain, **repeated START, hardware clock stretching**, ACK/NACK |
| 1-Wire master | 22 | open-drain, reset/presence pulse, bit slots |
| WS2812 / NeoPixel | 4 | *never planned*: exact 400/800 ns pulses |
| 10BASE-T-style Manchester TX | 6 | *never planned*: differential TD+/TD-, 6 clocks/bit (**10 Mbit/s at 60 MHz**, a typical-corner clock; 8.3 Mbit/s at the 50 MHz slow-corner clock). Transmit only, no link pulses: a line-code demo, not an Ethernet PHY |
| USB 1.1 low-speed TX / RX | 30 / 49 | *never planned*: NRZI, **bit stuffing/unstuffing**, SE0 EOP, on-chip TX-to-RX loopback |
| CAN 2.0A TX | 122 | *never planned*: open-drain **bitwise arbitration**, 5-bit stuffing, **hardware CRC-15**, ACK/NACK (500 kbit/s at 60 MHz) |
| CAN 2.0A RX | 121 | *never planned*: every base frame (data DLC 0-15, remote frames); SOF hard sync + **DPLL re-sync on every falling edge**, de-stuffing, **hardware CRC-15 check**, drives the ACK slot, stuff/form/CRC error flags; locks to a sender -0.55 % to +0.47 % off nominal (1 frame in 5 without the DPLL); wired-AND bus or a CAN transceiver (one `.define`) |
| ARM SWD host | 14 | *never planned*: Serial Wire Debug PHY (SWCLK/SWDIO turnaround), tested against an ADIv5 SW-DP model (line reset, ACK, parity, WDATAERR, power-up handshake) |
| DShot600 | 4 | *never planned*: drone ESC protocol; `.clkdiv 12.5` (fractional divider) gives exactly 1.667 us/bit at 60 MHz |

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
- **Serial CRC engine per core** with programmable polynomial, fed for free
  by 1-bit shifts (Modbus, USB, CCITT, SMBus PEC, 1-Wire, CRC-5).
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
| mutation testing of the checker | **32/32** injected bugs caught |
| formal (SymbiYosys + Z3, unbounded) | timing contract, FIFO and SPI invariants **proven** (and found a latent SPI bug) |
| protocol tests through the real SPI port (cocotb, RTL) | **19/19** (includes USB-LS TX->RX loopback, CAN TX, 4-core + 256w page crossing, fractional `clkdiv`, DPLL, FIFO join and FIFO-join-clears, `R_LOOP` UART showcase) |
| protocol device-model suite (golden model) | **9/9** (1-Wire, SPI target, I2C target, USB-LS RX, CAN 2.0A TX, CAN 2.0A RX against `can_tx` on a shared bus, 4-core simultaneous, SWD vs ADIv5 SW-DP, DShot600 vs ESC decoder; SWD, DShot and CAN RX catch 4/4, 4/4 and 9/9 program mutants) |
| same cocotb suite on the IHP gate-level netlist | passing on CI (`gl_test`) |
| Verilator `-Wall` lint | clean |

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

| metric | post-PnR result (v2.1, gds #95) |
|---|---|
| DRC / LVS / antenna violations | **0 / 0 / 0** |
| standard cells + macros | 26,626 cells + 4 SRAM macros (`45.9%` utilization), 1.76 m of wire |
| setup slack @ 25 ns (slow 1.08 V / 125 C) | **+5.63 ns**: the worst path needs 19.37 ns (**51.6 MHz** worst case; typ 1.20 V / 25 C: **+12.93 ns**, about 83 MHz) |
| hold slack (slow / typ / fast) | **+0.38** / **+0.15** / **+0.026 ns** (0 hold violations, 0.25 ns clock uncertainty included) |
| max-cap / max-slew violations (slow) | **0** / **6** |
| total power (typ) | **6.48 mW** |

Clock: **50 MHz** meets setup at the slow corner (worst path 19.37 ns, flow
constraint 25 ns). The example programs quote `clkdiv` values for 60 MHz, a
typical-corner clock; at 50 MHz scale the divider (or use the fractional
divider) for the same bit rates.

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
| `librelane_plugin_polyglot.py`, `flow/`, `src/pdn_cfg.tcl` | SRAM power-stripe and pin-diode flow steps, adapted (Apache-2.0) from kdp1965/ihp-um-janestreet-prism via josusanmartin/wirelingo |
| `tools/polyglot/` | assembler (`asm.py`), static timing checker (`timing.py`, `--check-timing`), cycle-accurate golden model (`sim.py`), simulator CLI (`run.py`), host driver (`host.py`) |
| `programs/` | 16 example protocol programs |
| `test/` | cocotb protocol tests, `proto/` device-model tests, `cosim/` co-simulation and mutation testing |
| `formal/` | SymbiYosys proofs |
| `synth/`, `tools/gl/` | area / netlist / timing estimation, gate-level model helper |
| `firmware/` | RP2350 MicroPython host driver |
| `docs/` | [ISA](docs/isa.md), [registers & SPI](docs/registers.md), [writing a new protocol](docs/programming.md), [verification write-up](docs/verification.md), [datasheet](docs/info.md) |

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
