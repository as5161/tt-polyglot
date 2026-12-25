# Polyglot: the write-up

Most of a wire protocol is a promise about time. A 1 is high for 800 ns, the clock rises 100 ns after the data, the answer
comes within 12 µs. A chip that is to speak protocols nobody has thought of yet has to keep promises that nobody
can test in advance. So the question behind Polyglot is not how many protocols fit in it, but this one: **can you know,
before you connect the wire, that a new program will be on time?**

The answer is a chain of proofs from a line in the program to the layout. Two things grew out of it: the chip can be
handed a program that a computer wrote a moment ago, for a protocol it has only just heard, and it can be programmed by
people who have never seen its RTL.

[Try it while you read](https://as5161.github.io/tt-polyglot/): the page runs the chip's Verilog.

## 1. A clock you can reason about

A program is a list of steps, and a step takes `1 + delay` clock ticks. This is all of WS2812, the protocol of LED strips:

```asm
.timing after bit bit 12 12      ; a bit is 12 ticks
.timing exact hi zero 4          ; a 0 is high for 4 of them
.timing exact hi one 4           ; a 1 is high for 4 ...
.timing exact one bit 4          ; ... and 4 more
bit:
    out x, 1        side 0 [3]   ; take the next bit, wire low
hi:
    jmp !x zero     side 1 [3]   ; wire high
one:
    jmp bit         side 1 [3]   ; a 1: still high
zero:
    nop             side 0 [3]   ; a 0: low again
```

The four `.timing` lines are **contracts**. They say what the wire needs, and the assembler checks them on every path through
the program. Change one `[3]` to `[4]` and three of them break before anything has been simulated:

```
FAIL .timing exact hi zero 4: path takes 5 ticks, contract 4..4
```

That check is about the program. It takes something for granted about the chip: that the step really takes that
time, that the jump goes only where it says, that nothing else can hold it up. For this **we ask the chip itself**.

![From a line in a program to the layout](figures/chain.svg)

The RTL of the whole chip, 2,410 registers and 68,216 gates, is given to a SAT solver with one program loaded in one
core. Everything else is left open: the pins, the host, the FIFOs, what the other three cores are doing and what they did
before. The solver has to find any state in which some instruction of this program does something other than
the contract check assumed. If it finds none, the contract holds on the chip, for as long as it runs. All 436 contracts of the 126
programs go through this in each of the four cores in 42 seconds on one CPU. The rest of the chain is
more usual: the tapeout netlist is proved equal to that RTL (7,627 of 7,627 points), and static timing says that the
layout runs at 76.6 MHz in the worst corner where 60 is needed.

One of the lemmas is worth more than the others. **Nothing that the host does to one core moves a register of another**:
461 register bits, shown for every state. Four programs that work alone work together, and one of them can be replaced
while the other three run.

What the proof found: the S.BUS receiver ran off the end of its program after a framing error. Every simulation had
passed, because empty memory in a simulator is full of zeros and a zero is the instruction `jmp 0`. The SRAM of a real chip
wakes up with anything in it.

For six programs we went a step further and proved the whole waveform, for every data word at once
([`wave.py`](../tools/prove/wave.py)): not "this UART byte was right" but "there is no byte for which it is wrong".

## 2. It learns

If a program can be trusted without a test bench, a computer may write it. So we let one.

![An invented protocol, learned](figures/learned.svg)

Core 3 records an unknown line: one word for every edge, half a microsecond fine. From a few frames the host works out
how bits are coded ([`learn.py`](../tools/polyglot/learn.py)). It has six ways to describe a signal: a pulse and a space for each bit, pulses
of up to eight kinds, a space that grows with a number, an edge in the middle of each bit, one run for each bit, plain levels;
each with and without a header. It counts how many bits every description takes, for the times, for the data, and for how far the measured
times scatter around the ideal ones, and **the shortest description wins**. Then it writes a program with its contracts,
has them proved, and loads it into core 3, which takes a tenth of a millisecond through the SPI port.

Is this luck? We asked twice.

**Protocols that do not exist.** A random line code, random times, header, length and idle level,
with a transmitter and a receiver of their own. 200 of 200 draws were learned, proved and spoken with data that was in none of the
frames, and read back by the inventor's receiver, while cores 0 to 2 went on with I²C and a UART. Those three cores' pins were
compared, clock for clock, with a run in which core 3 did nothing: no difference in 52 million clocks. The tapeout netlist does the same. CI
draws new ones every time.

**Remote controls that do.** People with a Flipper Zero have recorded what an infrared receiver shows when they press the buttons of their
remotes: televisions, air conditioners, a Furby, the tower of a LEGO robot. The public collection has 8,106 raw signals from 739
remotes, with all that comes through the air: times that wobble by a tenth, glitches, repeat codes, pauses inside a message. We played every one
to a pin of the RTL, once.

![Twelve remote controls: what the receiver showed, and what the chip says](figures/remotes.svg)

| | |
|---|---|
| said back by the chip | **8,106 of 8,106** |
| with a program for the protocol, learned and proved on the RTL | **8,052** (99.3 %) |
| repeated time by time, because there is no code to find | 54, no time more than 5 us off |
| times on the pin, compared with the recording | 1.04 million, 97.3 % of them within 10 % |
| messages that IRremoteESP8266 knows by name | 5,033, in 72 protocols, from NEC to the 35 bytes of a Daikin air conditioner |
| read by it from the chip as from the recording | **4,959**, and 53 more where it gets further with the chip's cleaner copy |
| other buttons that the program for one button can say | 93 % after one press, 97 % after two |

The last row is the difference between a protocol and a recording. Of the 54 without one, 46 are
a few single pulses with long rests between them, and eight are too damaged. For those the learner writes another program, one that sends whatever
times the host gives it, with contracts of its own. In 261 of the learned ones a frame was damaged as well; the chip says the others, and then
the whole recording as it was heard.

It did not start that way. The first 260 invented protocols turned up three real mistakes: the learner took the busier level for
the idle one; the program it wrote raised the line before the first data word had come from the host, so the first pulse
was stretched; and some of its contracts could not see through a counted loop. The remotes turned up more. The first version
read 85 % of them; from the rest it learned pauses inside a message, frames without their header, repeat codes, and to measure its descriptions
instead of trying them in a fixed order. So this collection taught the learner; the invented protocols, and the next section, did not.

Limits: it learns how to say something, not what it means. A protocol with
an answer, an address or bit stuffing still needs a person.

## 3. Somebody else teaches it

A library written by the people who made the chip proves little about a protocol that comes later. So we
let chance choose, and strangers write.

A pool of 36 protocols was published first. A public random beacon (drand), at a time fixed in advance, drew 18 of them:
FlexRay, a smart-card reader, a BiSS-C encoder, bidirectional DShot, Apple's desktop bus, an RFID writer, model trains.
Judges were written before any program and sealed with a published hash. Six authors, language models with an empty memory, got the
documentation and a one-page sheet for each protocol. They did not get the RTL, the tests or the judges. **All 18 programs passed on
their first run on the RTL** ([the round](../heldout/round3/README.md)). Two earlier rounds of four, written by us, passed as well.

Their complaints were as useful as their programs. All six stumbled over the same thing: our simulator showed inputs two clocks earlier than the chip
does, and no page said so. The documentation you are reading has their points in it.

## 4. The hardware

![The chip](figures/chip.svg)

The design follows from section 1: whatever would make time depend on somebody else was left out.

| decision | instead of | because |
|---|---|---|
| four cores, each with its own 256-word SRAM | one shared memory | no arbitration, so the time of a program is its own |
| a delay in every instruction | wait loops and timers | the waveform is the program text |
| exactly five things can stall a core | interrupts, bus waits | each of them is the program's own meeting point with the outside |
| line coding, stuffing and CRC on the path of each bit | doing it in instructions | USB at 12 Mbit/s leaves 5 clocks for a bit |
| a 16.8 fractional divider that can restart on an edge | an integer divider | odd rates, and receivers that follow the sender |
| `wait` for a pattern on 16 pins | a loop | the end of a USB packet is two pins low at once |
| a decode of each instruction in the 8 spare bits of its SRAM word | decoding after the SRAM | the SRAM is slow; 51.6 MHz became 70.4 |
| pin writes registered beside each core | one register at the pins | the SRAMs sit 1.3 mm apart; 70.4 MHz became 73.4 |

Against the RP2040's PIO, which inspired it: PIO's four machines share 32 instructions and have no CRC, line coding or
pattern wait, so USB, CAN or Ethernet need a processor beside them. Here each fits in one core. 34,417 cells and 4
SRAMs on 8x4 tiles, 19.7 mW, DRC, LVS and antenna clean ([how it closed](physical.md)).

## 5. What went wrong

**Ten of our hundred programs were broken, and all their tests were green.** The library had been tested on the
golden model, by decoders we did not write. Then we ran it through the 24 pins of the RTL, loaded and fed over SPI at the speed of a real
host. Ten programs failed or turned out to be able to:

* Two drove `uo7`, which is the host's data output.
* Four could not be fed or emptied in time. A word takes the host 350 clocks; full-speed USB needs one every 80. The bench had moved one in
  every clock. Ethernet now makes its own preamble, padding and CRC; a MIL-STD-1553 terminal answers by itself in 5.5 µs.
* One read a flash chip a clock too early, because the model has no input synchroniser. One left gaps between words.
* One lost every byte that ends in five ones, where a stuffed bit follows. One ran off its end.

The model was right every time. What was wrong was the world around it: a host without delay, inputs without
synchronisers, memory full of zeros. Now the tests run at the pins, and the model is for a quick look.

**Two more passed every test and broke the standard.** We changed every instruction of every program, one at a time, and read the list
of changes that no test had noticed. It showed that nobody looked at how fast our I²C was around START, STOP and the
acknowledge: the master held SCL low for 2.9 µs where the standard wants 4.7, and the target put a bit on SDA 17 ns before it let SCL go, where
the standard wants 250. sigrok had no objection. Both keep the standard now, their contracts say so, and the tests measure the limits of the standards.

Earlier, a bug that lost a byte on every SPI read survived 1.5 million clocks of random co-simulation: the
bench entered the chip behind the SPI port, and saw only what it had come to see.

## 6. How it was checked

Each layer is there because the one before it cannot see something. The bugs are real ones.

| layer | sees | found |
|---|---|---|
| golden model against RTL, random programs, clock by clock | one design, two readings of the manual | 2 blind spots in its own checks, by mutation |
| k-induction on the core, instruction memory left open | every program that could be written | an SPI bug that no simulation had hit |
| contracts, on paths and then on the RTL | every path, every state | S.BUS running off its end |
| programs at the pins, read by sigrok and device models | the world outside | the ten above |
| the netlist against the RTL, proved and run | what the tools did to the design | nothing |
| every operator, constant and assignment of the RTL changed in turn | whether all this would notice | 12 gaps, most of them in the test of the host port |
| a Basys 3 at 60 MHz with a logic analyser | real wires | a UART receiver that took the line, low at power-up, for a start bit |

`./pg check` runs a good part of it in under two minutes. Everything runs in CI.

## 7. What we do not claim

Nothing has been fabricated, so nothing here was measured on silicon. The device models are ours or sigrok's; of the 126
programs, 42 have been on a board and its wires. The learner knows six codings. The authors of round 3 were language models that have read
about most protocols, as an engineer with a datasheet would have. [How AI was used](ai.md) is a page of its own.
