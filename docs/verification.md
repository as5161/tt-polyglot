# How Polyglot was checked

Three rules shaped this, each learned the hard way:

1. **Check at the pins.** A test that enters the chip anywhere else tests the door it came through as well as nothing behind it.
2. **Let somebody else judge.** sigrok's decoders, a decoder written from the standard, a model of the device at the other end; never the chip's own idea
   of itself.
3. **Test the tests.** Every layer below has had bugs planted in front of it by machine.

| what is claimed | how it is shown | run it | in CI |
|---|---|---|---|
| Every program that could be written keeps the timing rules | k-induction on the core with the instruction memory left free | `cd formal && sby -f pg_core.sby` | `verify` |
| The contracts of these 126 programs hold on the chip | path check, then SAT on the RTL of the whole chip | `./pg prove` | `proofs` |
| The programs speak their protocols | 126 programs through the 24 pins, read from outside | `./pg test` | `chip_bench` |
| The chip learns what it has never heard | protocols drawn at random | `./pg invent 100` | `proofs` |
| The RTL does what the manual says | clock by clock against the golden model | `python3 test/cosim/run_cosim.py --seeds 200` | `test` |
| The tapeout netlist is that RTL | equivalence proof, and both run side by side | `tools/gl/lec/run.sh NETLIST LIBERTY` | `netlist_lec`, `chip_bench`, `gl_lockstep` |
| All this would notice a bug | changes made by machine to programs, RTL and netlist | [below](#would-anybody-notice) | `mutation`, `protocols` |
| It works on a board | Basys 3 at 60 MHz, logic analyser | [fpga/basys3](../fpga/basys3/README.md) | |

The long version, with every number and its history, is [verification-log.md](verification-log.md).

## Programs on the RTL

`./pg prove` ([`tools/prove`](../tools/prove)) closes the gap between a program's timing contracts and the silicon. Yosys turns
`src/` into an and-inverter graph of 68,216 gates and 2,410 registers; only the four SRAMs are cut out, and what a core reads from its
own is the program. Then, for one core at a time and with **everything else left free**:

* **config**: its 31 configuration registers change only when the host writes them.
* **fetch**: while it runs, its memory cannot be written and always gives the word at `PC`.
* **hold**: between ticks, and while a delay counts down, nothing moves. **divider**: ticks are `CLKDIV` clocks apart.
* **isolation**: host traffic for the other cores, their memories and their run bits leaves every register of this core as no
  traffic would.
* **coupling**: the only registers outside the core that reach it at all are the pins, the flags, the clock counter, its run bit and the
  host bus. The list comes out of the graph; it is not an assumption.

These hold for any program. For a given program the solver then takes each instruction in turn: in any state in which the
chip can be about to execute it, it gets through in its tick unless it is one that may wait, stays for its delay, and is followed by
one of the successors that the path check assumed. Each of these is one clock of induction, so together they hold for ever.

126 programs, 2,957 instructions, 432 contracts, four cores: 42 seconds. For six programs [`wave.py`](../tools/prove/wave.py)
goes on to the whole transfer: UART out and in, SPI, WS2812, DShot600 and Manchester are right **for every data word**, not only for those that a
test sends. To see that the prover is awake, [`plant.py`](../tools/prove/plant.py) puts 15 bugs into the RTL, such as a
delay that is one tick long, a wrap one word early, or two cores sharing a register write: 15 of 15 are refused.

It takes for granted that the memory holds the program (the loader writes it, and it can be read back), and it says nothing about how long the outside
world lets a `wait` wait.

## Programs at the pins

[`test/rtl`](../test/rtl) puts the chip on a bench: Verilator runs `tt_um_polyglot`, and all that the bench touches are the 24 pins. A host
loads programs and serves the FIFOs over SPI at clk/8, polling as firmware would. The SRAMs start with random words. Wires, pull-ups and devices sit
outside. The recorded pins go to sigrok, to a decoder written from the standard, or to a device model that answers and complains.

All 126 programs pass; again with random levels on every pin that a program does not use; and 300 random frames each through the protocols with bit
stuffing. The same runs are repeated with the **tapeout netlist** beside the RTL, and every output pin is compared on every clock.

Moving from the golden model to the pins is what found most of the late bugs: [ten programs](writeup.md#5-what-went-wrong).

## Protocols that do not exist

[`invent.py`](../test/learn/invent.py) draws a line code, sends four frames of it to the chip from outside, and lets the chip learn, prove and speak it
while the other three cores work. The inventor's own receiver reads the answer, every time within 10 %, and the other cores' pins are compared with a run in
which core 3 sleeps. Seeds 201 to 400: 200 of 200, no difference on 132,206,207 clocks. CI draws 300 new ones on each run, and 24 on the
netlist. [`run.py`](../test/learn/run.py) does the same with eleven protocols that do exist, judged by sigrok.

## The netlist is the RTL

[`tools/gl/lec`](../tools/gl/lec) pairs all 2,329 flip-flops of the tapeout netlist with their registers in the RTL and proves the next state of each, its
clock and reset, all pins and all SRAM inputs equal: 7,627 of 7,627 points, for every state and every SRAM content. Of 13
functional bugs planted in the netlist it refuses 13. Independently, both ran side by side for 6.4 million clocks of random traffic.

## The RTL against the manual

The golden model ([`sim.py`](../tools/polyglot/sim.py)) was written from the instruction set, separately from the RTL. Random programs, configurations, host
traffic and pins run on both, and about 55 fields are compared on every clock: 2.5 million clocks, no difference. A second implementation of
the core in Hardcaml is proved equivalent to the Verilog.

## Would anybody notice?

EVIDENCE_MUTATION

## What the checks found

| | found by |
|---|---|
| A word lost on every SPI read | protocol tests at the pins, after 1.5 million clocks behind the port had passed |
| Reading an empty FIFO returned whatever the memory held | the same |
| Words of the old mode left in a FIFO after its depth was switched | review, then a formal property and a planted bug |
| A read frame cut short could upset the next one | the formal proof of the SPI port |
| Ten programs that worked on the model and not at the pins | `test/rtl`, its random frames, and the prover |
| An I²C master too quick around START and STOP: SCL low for 2.9 µs where the standard wants 4.7 | changing the programs and reading what nobody had noticed |
| Two crashes in sigrok's `avr_pdi` decoder | the first blind round |

## What is still open

No silicon. The board has seen 42 of the 126 programs. The Basys 3 results are for the program versions of 17 December 2026; ten programs have been corrected since.
The device models for protocols that sigrok does not know are ours, written from the public descriptions of the protocols.
