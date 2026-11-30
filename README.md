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
           │ div  CRC │ │ div  CRC │ │ div  CRC │ │ div  CRC │  16-bit divider,
           │ TX⇅RX    │ │ TX⇅RX    │ │ TX⇅RX    │ │ TX⇅RX    │  CRC-16, side-set,
           └─────┬────┘ └─────┬────┘ └─────┬────┘ └─────┬────┘  open-drain
                 └──────── 8 flags ── timer ── pin arbitration
                       ui[4:0]  uo[6:0]  uio[7:0] (bidirectional)
```

## What it speaks today (13 programs in `programs/`, all tested)

| protocol | words | notes |
|---|---|---|
| UART TX / RX | 4 / 8 | 8N1, any baud via divider, framing-error flag |
| Modbus RX | 9 | **hardware CRC-16/MODBUS** at line rate (one `.crc` line) |
| SPI master / target | 11 / 25 | mode 0, full duplex, auto CS_n, reactive target with MISO tri-state |
| I2C master / target | 19 / 79 | open-drain, **repeated START, hardware clock stretching**, ACK/NACK |
| 1-Wire master | 22 | open-drain, reset/presence pulse, bit slots |
| WS2812 / NeoPixel | 4 | *never planned*: exact 400/800 ns pulses |
| 10BASE-T Manchester | 6 | *never planned*: differential, **10 Mbit/s at 60 MHz** |
| USB 1.1 low-speed TX / RX | 30 / 49 | *never planned*: NRZI, **bit stuffing/unstuffing**, SE0 EOP, on-chip TX-to-RX loopback |
| CAN 2.0A TX | 122 | *never planned*: open-drain **bitwise arbitration**, 5-bit stuffing, **hardware CRC-15**, ACK/NACK (500 kbit/s at 60 MHz) |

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
| mutation testing of the checker | **21/21** injected bugs caught |
| formal (SymbiYosys + Z3, unbounded) | timing contract, FIFO and SPI invariants **proven** (and found a latent SPI bug) |
| protocol tests through the real SPI port (cocotb, RTL) | **18/18** (includes USB-LS TX->RX loopback, 4-core + 256w page crossing, fractional `clkdiv`, DPLL, FIFO join, and `R_LOOP` UART showcase) |
| protocol device-model suite (golden model) | **6/6** (1-Wire, SPI target, I2C target, USB-LS RX, CAN 2.0A TX, 4-core simultaneous) |
| same cocotb suite on the IHP gate-level netlist | passing on CI (`gl_test`) |
| Verilator `-Wall` lint | clean |

## Physical (closed GDS, LibreLane + IHP SG13CMOS5L, 8x4 tiles)

Moving from a shared flop-based IMEM (v1) to four dedicated IHP `256x32` SRAM
macros (v2) eliminated 768 instruction flops and their shared read muxes,
allowing 4 cores with 1,024 total instruction words to close cleanly on an 8x4
tile.

| metric | post-PnR result (`v4-both`) |
|---|---|
| DRC / LVS / antenna violations | **0 / 0 / 0** |
| standard cells + macros | 34,183 cells + 4 SRAM macros (`52.5%` utilization) |
| setup slack (slow 1.08 V / 125 C) | **+5.06 ns** (typ 1.20 V / 25 C: **+12.69 ns**) |
| hold slack (slow / fast) | **+0.55 ns** / **+0.055 ns** (0 hold violations) |
| max-cap / max-slew violations (slow) | **0** / **21** |
| total power (typ) | **6.37 mW** |

See [docs/verification.md](docs/verification.md) for the full routing and
signal-integrity closure history.

## Quick start

```sh
pip install cocotb pytest                          # + iverilog
cd tools
python -m polyglot.asm ../programs/uart_tx.pga     # listing
python -m polyglot.run ../programs/uart_tx.pga --push 0x48,0x69 --vcd uart.vcd   # simulate, no hardware
cd ../test && make                                 # 18 cocotb protocol tests on the RTL
python3 cosim/run_cosim.py --seeds 50 --cov        # co-simulation
```

On the demo board: `firmware/polyglot_mp.py` (MicroPython, RP2350).

## Repository

| path | contents |
|---|---|
| `src/` | RTL: `pg_core.v` (core), `pg_cluster.v` (banks, FIFOs, pins, registers), `pg_bank.v` (SRAM bank), `pg_host_spi.v`, `pg_fifo.v`, `project.v` (top) |
| `librelane_plugin_polyglot.py`, `flow/`, `src/pdn_cfg.tcl` | SRAM power-stripe and pin-diode flow steps, adapted (Apache-2.0) from kdp1965/ihp-um-janestreet-prism via josusanmartin/wirelingo |
| `tools/polyglot/` | assembler (`asm.py`), cycle-accurate golden model (`sim.py`), simulator CLI (`run.py`), host driver (`host.py`) |
| `programs/` | 12 example protocol programs |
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