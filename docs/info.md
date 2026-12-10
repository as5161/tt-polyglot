## How it works

Polyglot is a **programmable protocol emulator**: four tiny cycle-exact
processors ("cores") whose instructions are all about pins, shift registers
and time. A protocol is a program, not a circuit, so the chip can learn
protocols that did not exist when it was made.

- 4 cores (`AW=8`), each with its own 256-word instruction bank in an IHP
  `256x32` SRAM macro (loaded over SPI, 1,024 instructions total)
- every instruction takes exactly `1 + delay` ticks (delay 0..31), and each
  core has a 16.8-bit fractional clock divider with optional edge-sync DPLL on `JMP_PIN`
- per core: X/Y registers, 16-bit in/out shift registers with autopush/autopull,
  joinable 4+4 / 8-deep TX or RX FIFOs, a 16/32-bit serial CRC engine with
  programmable polynomial, and a Universal PHY Line Coding Unit (NRZ, NRZI,
  Manchester, BMC, programmable bit-stuffing/unstuffing, differential drive)
- side-set on up to 3 pins in parallel with any instruction, open-drain mode,
  multi-pin pattern `wait`, NRZI-friendly `mov pins, !pins`, a free-running
  timer, 8 inter-core flags, and `LOOP` (`0xA7`) internal `uio[7:0]` core-to-core loopback
- host debug: single-step, instruction injection, register and CRC read-back

The repository has 100 programs (`programs/`, listed in `docs/programs.md`), each
checked against sigrok-cli protocol decoders, an independent decoder or a device
model. Among them: UART TX/RX, Modbus RX with hardware
CRC-16, SPI master and reactive target, I2C master and reactive target
(repeated START, hardware clock stretching), 1-Wire master, WS2812,
10BASE-T-style differential Manchester TX (6 clocks/bit: 10 Mbit/s at 60 MHz,
transmit-only line-code demo), USB 1.1 low-speed TX and RX (NRZI, bit stuffing,
EOP), CAN 2.0A TX (open-drain bitwise arbitration, 5-bit stuffing, hardware
CRC-15, ACK/NACK) and CAN 2.0A RX (all base frames incl. remote frames; DPLL clock
recovery, de-stuffing, hardware CRC-15 check, ACK), ARM SWD host (Serial Wire Debug PHY), DShot600 for drone
ESCs (exact bit time from the fractional divider), a DMX512-A transmitter,
a LIN 2.x commander transmitter, an NEC IR transmitter with a software 38 kHz
carrier, a MIDI IN (31250 baud) receiver, an edge-capture logic analyser
(pin state + timestamp per edge) that lets a core record an unknown protocol,
and the v3.0 line-coding programs: USB 1.1 full-speed TX/RX, CAN FD (BRS) TX,
MIL-STD-1553B remote terminal, 10BASE-T TX with hardware CRC-32, USB-PD BMC TX
and S/PDIF BMC TX.

Full documentation: `docs/isa.md`, `docs/registers.md`, `docs/programming.md`,
`docs/programs.md`, `docs/timing.md`, `docs/verification.md` in the repository.

## How to test

1. Clock the project at 60 MHz (the v3.2 design is signed off at 75.4 MHz at the slow corner, 1.08 V / 125 C: the worst routed path needs 13.255 ns, leaving 3.41 ns margin at 60 MHz). The example programs give `clkdiv` for 60 MHz; scale it for another clock.
2. Pulse reset, then talk SPI mode 0 on `ui[7]`=CS_n, `ui[6]`=SCK (<= clk/8),
   `ui[5]`=MOSI, `uo[7]`=MISO. Reading address `0xA5` returns `0x504702`.
3. Assemble a program on a PC (`python -m polyglot.asm programs/uart_tx.pga -o uart_tx.json`),
   load it with `firmware/polyglot_mp.py` on the demo board's RP2350, start the
   core, and push bytes. The UART output appears on `uo[0]`.

The program must be reloaded after the project is deselected (SRAM state is
lost when power or selection is removed).

## External hardware

Depends on the protocol: none for UART/SPI/WS2812 logic-level use. I2C,
1-Wire, and CAN need pull-ups on the open-drain pins (e.g., `uio[4]`/`uio[5]`
for I2C, `uio[7]` for CAN TX and `uio[6]` for CAN RX on one logic-level
wired-AND bus; for a CAN transceiver point each program's `TXD`/`RXD` `.define`
at the pins wired to the transceiver's TXD input and RXD output). USB
needs a USB Pmod (level-shifting and series resistors). SWD connects to a
target's SWCLK/SWDIO (`uio[2]`/`uio[3]`) at logic level, and DShot600 drives an
ESC signal input directly. DMX512 (`uo[0]`) needs an RS-485 transceiver,
LIN (`uo[1]`) a LIN transceiver's TXD input, the NEC IR transmitter (`uo[2]`)
a transistor driving an IR LED, and MIDI IN (`ui[1]`) the standard
opto-isolator front end. The Manchester TX demo is logic-level; a real
10BASE-T link would also need magnetics and link pulses, which are not
implemented.
