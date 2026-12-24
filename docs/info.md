## How it works

Polyglot is a **programmable protocol emulator**: four tiny cycle-exact
processors ("cores") whose instructions are all about pins, shift registers
and time. A protocol is a program, not a circuit, so the chip can learn
protocols that did not exist when it was made.

- 4 cores, each with its own 256-word instruction bank in an IHP `256x32` SRAM macro, loaded over SPI, one core at a time while the others run
- every instruction takes exactly `1 + delay` ticks (delay 0..31), and each
  core has a 16.8-bit fractional clock divider that can restart on the edges of an input
- per core: X/Y registers, 16-bit in/out shift registers with autopush/autopull,
  joinable 4+4 or 8-deep FIFOs, a 16/32-bit serial CRC engine with
  programmable polynomial, and a line-coding unit (NRZ, NRZI,
  Manchester, BMC, bit stuffing and unstuffing, differential drive)
- side-set on up to 3 pins in parallel with any instruction, open-drain mode,
  `wait` for a pattern on 16 pins, a free-running timer, 8 flags between the cores
- host debug: single-step, instruction injection, register and CRC read-back

The repository has 126 programs, from UART, SPI, I2C, 1-Wire and WS2812 to CAN FD, USB 1.1 full speed, 10BASE-T, FlexRay,
MIL-STD-1553B and smart cards, each read by sigrok's decoders or a device model, on the RTL and on the tapeout netlist. Each states its
timing in contracts that are proved on the RTL of the whole chip. The chip can also record an unknown signal, from which the host
writes a program that speaks the same protocol.

Try it in a browser: https://as5161.github.io/tt-polyglot/

Documentation: `docs/writeup.md`, `docs/programming.md`, `docs/isa.md`, `docs/registers.md`,
`docs/programs.md`, `docs/timing.md`, `docs/verification.md` in the repository.

## How to test

1. Clock the project at 60 MHz (the tapeout netlist closes at 76.6 MHz at the slow corner, 1.08 V / 125 C: the worst routed path needs 13.063 ns, leaving 3.60 ns margin at 60 MHz). The example programs give `clkdiv` for 60 MHz; scale it for another clock.
2. Pulse reset, then talk SPI mode 0 on `ui[7]`=CS_n, `ui[6]`=SCK (<= clk/8),
   `ui[5]`=MOSI, `uo[7]`=MISO. Reading address `0xA5` returns `0x504702`.
3. Assemble a program on a PC (`PYTHONPATH=tools python3 -m polyglot.asm programs/uart_tx.pga -o uart_tx.json`),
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
