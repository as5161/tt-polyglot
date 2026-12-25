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
| ... and real signals, not only clean ones | 8,106 recordings of remote controls | [below](#remote-controls) | `remotes` |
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

126 programs, 2,957 instructions, 436 contracts, four cores: 42 seconds. For six programs [`wave.py`](../tools/prove/wave.py)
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
which core 3 sleeps. Seeds 201 to 400: 200 of 200, no difference on 51,568,980 clocks. CI draws 300 new ones on each run, and 24 on the
netlist. [`run.py`](../test/learn/run.py) does the same with eleven protocols that do exist, judged by sigrok.

## Remote controls

[`remotes.py`](../test/learn/remotes.py) takes every raw signal of the [Flipper-IRDB](https://github.com/Lucaslhm/Flipper-IRDB) (CC0): 8,106 different ones,
from 739 remotes. Each is played to pin `ui3` of the RTL as a receiver module would show it. Core 3 records it, the host learns, the program's contracts are
proved on the RTL, the program goes into core 3 and says the whole message on `uo2`, repeat codes and pauses included. Every time on that pin is compared with
the recording. Then an infrared library written by others, IRremoteESP8266, reads the recording and the pin.

| | |
|---|---|
| said back by the chip | **8,106 of 8,106** |
| with a program for the protocol that it learned | **8,052** (99.3 %); 94 words at most; 33,179 contracts proved |
| repeated as heard | 54 that have no coding, and 261 of the learned ones once more, whole, because a frame in them was damaged; no time more than 5 us off |
| times of the learned programs, against the recording | 1,043,912: 88.3 % within 5 %, 97.3 % within 10 %, 99.6 % within 20 % |
| IRremoteESP8266 knows the message | 5,033 recordings, 72 protocols |
| and reads the same from the chip | 4,959; in 53 more the same and the next frame; in 21 something else |
| and reads something only from the chip | 140 recordings; only from the recording 8 |
| other buttons of the same remote | after one press 6,831 of 7,321 (93.3 %), after two 7,032 of 7,218 (97.4 %) |

Repeating is not learning, so the two are counted apart. A signal is repeated when no coding fits: 46 recordings are single pulses with rests of 5 ms or
more between them, and eight are too damaged. The program for it ([`as_heard`](../tools/polyglot/learn.py)) takes the times from the host; its contracts say that
every mark and every space lasts as many ticks as its word says. Rests are cut to 70 ms and marks to 60 ms. Four recordings begin with a
mark of 18 minutes, where the recorder's counter ran over; it is left out.

The collection was also the learner's school, so these numbers do not show how it does on remotes that nobody has recorded; the invented protocols are the
blind test. `./pg hear FILE.ir` does the same with a file of your own.

## The netlist is the RTL

[`tools/gl/lec`](../tools/gl/lec) pairs all 2,329 flip-flops of the tapeout netlist with their registers in the RTL and proves the next state of each, its
clock and reset, all pins and all SRAM inputs equal: 7,627 of 7,627 points, for every state and every SRAM content. Of 13
functional bugs planted in the netlist it refuses 13. Independently, both ran side by side for 6.4 million clocks of random traffic.

## The RTL against the manual

The golden model ([`sim.py`](../tools/polyglot/sim.py)) was written from the instruction set, separately from the RTL. Random programs, configurations, host
traffic and pins run on both, with a reset in the middle, and 65 fields are compared on every clock: 3.2 million clocks, no difference.
A second implementation of the core in Hardcaml is proved equivalent to the Verilog.

The host port has a test of its own, at the pins ([`host.py`](../test/rtl/host.py)): random SPI frames that start anywhere in the register map, frames cut short, bursts
through a FIFO, resets at any clock of a frame, and a program that reads every index of the pin space. What has to come back is written down from
[registers.md](registers.md) and [isa.md](isa.md).

## Would anybody notice?

A machine changes every operator, constant, condition, choice and assignment of the RTL, one at a time
([`campaign.py`](../test/cosim/campaign.py)): 1,270 changes.

| | |
|---|---|
| do not even elaborate | 19 |
| make no difference at any pin, ever; this is proved, not assumed | 158 |
| noticed by the co-simulation with the golden model | 1,010 |
| noticed only at the pins of the chip | 83 |
| noticed by nobody | **0** |

The second row is a SAT proof: both designs start in the same state after a reset and no input can ever make a pin differ, though a
register may, while nobody reads it. The first run left 75 changes that no test had noticed. 63 of them cannot be noticed, which is now proved. The other 12 were
gaps: the registers that shift a word out to the host, the fraction of a clock divider after a reset, and an index behind the last pin. `host.py` exists because of
them, the co-simulation starts dividers from their reset value and from no division, and every bench complains if MISO is not low while nobody reads.

The programs are changed as well: every instruction of every program, 5,220 changes. 941 break a contract before the program has run, 2,323
are noticed by its test on the chip. The others were read by hand; most add a tick where no contract asks for the exact time, and the list is how the I²C fault below was
found. Planted by hand: 42 of 42 bugs in the RTL noticed, 15 of 15 by the prover, 13 of 13 in the netlist.

## What the checks found

| | found by |
|---|---|
| A word lost on every SPI read | protocol tests at the pins, after 1.5 million clocks behind the port had passed |
| Reading an empty FIFO returned whatever the memory held | the same |
| Words of the old mode left in a FIFO after its depth was switched | review, then a formal property and a planted bug |
| A read frame cut short could upset the next one | the formal proof of the SPI port |
| Ten programs that worked on the model and not at the pins | `test/rtl`, its random frames, and the prover |
| An I²C master and a target quicker than the standard allows | changing the programs and reading what nobody had noticed |
| Two crashes in sigrok's `avr_pdi` decoder | the first blind round |

## What is still open

No silicon. The board has seen 42 of the 126 programs. The Basys 3 results are for the program versions of 17 December 2026; twelve programs have been corrected since.
The device models for protocols that sigrok does not know are ours, written from the public descriptions of the protocols.
