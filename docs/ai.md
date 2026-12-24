# How AI was used

Polyglot was designed and built by Aamir Sohail working with Claude (Anthropic), from the first sketch of the instruction set to this
page. Claude wrote most of the text in this repository: RTL, model, assembler, programs, provers, tests,
documentation. Aamir set the goals, chose between designs, ran the hardware (Vivado, the Basys 3, the ESP32 bridge, the logic analyser), decided
what was worth testing and what was good enough, and owns the result.

Code that is written quickly by a machine, together with its tests, has a particular weakness: the tests may
share the mistake. So the rule was that **nothing is checked by something that could be wrong in the same way.**

* The protocols are read by sigrok's decoders, which other people wrote, or by models written from the protocol's own
  specification, not from our instruction set.
* The chip's timing is not tested but proved, on the RTL and on the netlist, by solvers.
* The tests are tested: bugs are planted in the programs, in the RTL, in the netlist and in the judges' inputs, by machine, and each has to be noticed.
* What to test was not always ours to choose. For the blind rounds a public random beacon drew the protocols from a published pool, and the judges
  were sealed with a hash before a program existed.
* In round 3 the authors were six new Claude agents that had the documentation and nothing else. That measures the documentation and
  the instruction set, not somebody's memory of the code.

## Where it went wrong

Claude's mistakes were seldom in the logic it was asked for and often in the assumptions around it:

* A bench that entered the chip behind its SPI port, so that losing a byte on every read went unseen through 1.5 million random clocks.
* A simulated host without delay and inputs without synchronisers: ten programs that were green for weeks and wrong at the pins.
* Its own first verification checks had two blind spots, which planted bugs showed.
* On the bench, a hang that was blamed on wiring came from a pin that the previous program had left driven.

Each of these was found by moving the boundary of the test outwards, to the pins, to the netlist, to the board, not by more tests of the same
kind. That is the main thing we would tell the next team.
