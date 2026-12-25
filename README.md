![](../../workflows/gds/badge.svg) ![](../../workflows/test/badge.svg) ![](../../workflows/verify/badge.svg) ![](../../actions/workflows/chip_bench.yaml/badge.svg) ![](../../actions/workflows/proofs.yaml/badge.svg) ![](../../actions/workflows/netlist_lec.yaml/badge.svg) ![](../../actions/workflows/playground.yaml/badge.svg) ![](../../workflows/docs/badge.svg)

# Polyglot

**A chip that is taught protocols after it is made, and can prove that it keeps their time.**

Polyglot is a protocol emulator ASIC for the [Jane Street competition](https://tinytapeout.com/competitions/jane-street-tt-protocol-emulator/)
on Tiny Tapeout (IHP 130 nm, 8x4 tiles). There is no UART in it, no SPI and no I²C. It has four small
processors that move bits between pins and FIFOs, one step per clock tick, and every protocol is a program of a few
dozen instructions.

### [Run the chip in your browser](https://as5161.github.io/tt-polyglot/)

The page holds the chip's Verilog, compiled to WebAssembly, with its assembler, its timing prover and all 126 tests.
Let it learn a protocol that you invent there, or your own remote control. Or watch the [two-minute film](https://as5161.github.io/tt-polyglot/polyglot.mp4); everything in it is a recording ([how it is made](video)).

![An invented protocol, learned by one core while three others work](docs/figures/learned.svg)

*A recording of the RTL. Something outside sends four frames in a line code that was drawn at random a moment ago. Core 3
records the edges, the host works out the coding, writes a program, proves its timing and loads it, and core 3 sends new
data the same way. Cores 0 to 2 are talking I²C and UART all along, and their pins do not move by a single clock. The text
under the waves is sigrok's.*

## What is new here

**1. The clock of every program is proved, down to the silicon.** A program says what the wire must do:
`.timing exact hi one 4`. The assembler checks that on every path as you type. A SAT solver then shows, on the RTL of the
whole chip, that each instruction of this program takes the time and the way the check assumed, in any of the four cores,
whatever the pins, the host and the other cores do. The tapeout netlist is proved equal to that RTL, and static timing
covers the layout. All **436 contracts of 126 programs** go through this in about a minute.

![From a line in a program to the layout](docs/figures/chain.svg)

**2. It learns a protocol by listening.** The figure above is one of **200 of 200** line codes drawn at random:
heard, learned, proved, spoken and read back by their inventor's receiver, with the other three cores undisturbed on all
52 million clocks. Then we gave it the real world. A public collection holds **8,106 recordings of 739 remote controls**, with
rough times, glitches and repeat codes. The chip's RTL heard each of them once and said **all 8,106** back:
**8,052 (99.3 %)** with a program for the protocol, written and proved a moment before, and the 54 that have no code in them, such as three single
pulses, time by time as it heard them. An infrared library that knows 72 of these protocols by name reads the same
message from the chip in **4,959 of 5,033**. After one button of a remote, the program can say 93 % of its other buttons; after two,
97 % ([how](docs/verification.md#remote-controls)).

![Twelve remote controls: what the receiver showed, and what the chip says](docs/figures/remotes.svg)

**3. Somebody else can teach it.** A public random beacon drew **18 protocols** from a published pool of 36. Six authors, AI
agents that had the documentation but not the RTL, the tests or the judges, wrote the programs. **All 18 passed on their first
run on the RTL** ([round 3](heldout/round3/README.md)). With the two earlier rounds that is 26 of 26 protocols that nobody prepared for.

## What it speaks

126 programs, 4 to 122 words long ([the full list](docs/programs.md)):

| | |
|---|---|
| serial | UART in every flavour, RS-485, Modbus, LIN, DMX512, MIDI, S.BUS, IrDA, smart card (ISO 7816) |
| synchronous | SPI modes 0 to 3, QSPI flash, SD card, I²C master and target, MDIO, Microwire, JTAG, SWD, BiSS-C, SSI |
| one wire, pulses | 1-Wire, WS2812, HDMI-CEC, DALI, PS/2, Wiegand, DShot600 both ways, HDQ, Apple Desktop Bus |
| cars, aircraft, trains | CAN and CAN FD, FlexRay, J1850 VPW and PWM, PSI5, ARINC 429, MIL-STD-1553B, DCC |
| computers | USB 1.1 low and full speed, USB-PD, 10BASE-T, S/PDIF, AX.25, Centronics, GPIB, MCS-48 bus, Maple Bus |
| sound, pictures, radio | I2S, TDM, PDM microphone, VGA, LCDs, infrared remotes, 433 MHz sensors, RFID, time codes |

## The evidence

| claim | shown by |
|---|---|
| An instruction takes `1 + delay` ticks, for every program that can be written | k-induction with the memory left free ([`formal/`](formal)) |
| 436 timing contracts hold on the RTL in all four cores; a core cannot disturb another one | SAT on the whole chip, 15 of 15 planted bugs caught ([`tools/prove`](tools/prove)) |
| The tapeout netlist is that RTL | 7,627 of 7,627 points proved equal ([`tools/gl/lec`](tools/gl/lec)) |
| 126 programs talk to sigrok's decoders and to device models | on the RTL and on the tapeout netlist, through the chip's 24 pins ([`test/rtl`](test/rtl)) |
| The tests would notice a bug | every operator, constant and assignment of the RTL changed in turn: 1,093 of 1,093 bugs noticed ([`test/cosim`](test/cosim/campaign.py)) |
| It runs on hardware | Basys 3 at 60 MHz: 20 of 20 jobs (14 Dec 2026), logic analyser 20 of 20 captures (16 and 17 Dec 2026) ([`fpga/basys3`](fpga/basys3)) |
| It can be made | DRC, LVS and antenna clean; 76.6 MHz at the slow corner, 60 MHz needed; 34,417 cells and 4 SRAMs; 19.7 mW |

Nothing has been fabricated yet, so nothing here is a silicon measurement. Benches where the chip talks to real parts (flash, keyboard, monitor, CAN, I²C, JTAG)
are ready in [`fpga/parts`](fpga/parts); so far they have run in simulation. [How each of these was done, and what it
found](docs/verification.md).

## The chip

![Four cores between the host port and the pins](docs/figures/chip.svg)

![The layout: four SRAMs in the corners and at the bottom, 34,417 cells between them](docs/figures/layout.jpg)

*The layout that goes to the fab, 1.72 x 0.71 mm, drawn from the GDS.*

Each core has its own 256-word SRAM, so no program waits for another. What a program cannot do in time is hardware, in
every core: line coding with bit stuffing, a CRC with any polynomial, a fractional clock divider that can lock to incoming
edges, a wait for a pattern on 16 pins at once. That is why USB, CAN, Ethernet or HDLC each fit in one core.
[The instruction set](docs/isa.md) is two pages.

## Try it

```sh
sudo apt install verilator yosys sigrok-cli && pip install python-sat
./pg check                          # contracts, proofs, the RTL and invented protocols: under two minutes
./pg asm programs/ws2812.pga        # listing and contracts of one program
./pg prove programs/ws2812.pga      # the same contracts on the chip's RTL
./pg invent 20                      # twenty protocols that did not exist a second ago
./pg hear remote.ir                 # your own remote control, recorded by a Flipper Zero
```

Then [teach it one](docs/programming.md).

## Where things are

| | |
|---|---|
| [docs/writeup.md](docs/writeup.md) | the story: ideas, decisions, what went wrong |
| [docs/programming.md](docs/programming.md), [isa.md](docs/isa.md), [timing.md](docs/timing.md), [registers.md](docs/registers.md) | teaching it, the instruction set, contracts, the host port |
| [docs/verification.md](docs/verification.md), [physical.md](docs/physical.md) | how it was checked; how it reached 76.6 MHz |
| [`src/`](src), [`programs/`](programs), [`tools/`](tools), [`playground/`](playground), [`video/`](video) | the RTL, the programs, assembler and prover, the web page, the film |
| [`test/`](test), [`formal/`](formal), [`heldout/`](heldout), [`fpga/`](fpga), [`hardcaml/`](hardcaml) | tests, proofs, blind rounds, the board, a second implementation in Hardcaml |

Written by Aamir Sohail with Claude (Anthropic) as pair programmer: [how AI was used](docs/ai.md). Apache-2.0.
