# Every test on a Basys 3, over its USB cable

The other bench ([`fpga/basys3`](../basys3)) shows programs on real wires. This one shows **all** of them on real
hardware at 60 MHz: the library, the three blind rounds and a hundred invented protocols, with no wire to connect.

`make.py` runs each test on the RTL in simulation and writes down what goes into the chip: the host's SPI frames and the levels of the other 13 input
pins, clock for clock. The board holds the whole chip and a player ([`replay_core.v`](replay_core.v)). The PC sends the recording, the player
drives the chip with it at 60 MHz and digests all 24 output pins on every clock, and the digest has to be the simulation's. If the PC is slower than
the chip, the chip's clock stands still for a moment; the chip cannot tell.

```sh
vivado -mode batch -source fpga/replay/build.tcl -tclargs program     # build and program, about 10 minutes
pip install pyserial
python fpga/replay/replay.py replay.bin --port COM5 --log fpga/replay/results.txt
```

`replay.bin` is attached to the [release](https://github.com/as5161/tt-polyglot/releases/latest) and to every `chip_bench` run in CI; or make it: `./pg test uart_tx && python3
fpga/replay/make.py build/replay.bin`. In Vivado's Tcl console: `source fpga/replay/build.tcl` from the root of the repository, then program
`build/replay_fpga/replay.bit`.

The player itself is tested the same way without a board: `fpga/replay/sim.sh build/board`, then
`python3 fpga/replay/replay.py build/replay.bin --sim build/board` (in CI).

What this shows and what not: the logic of the chip, built by other tools into other hardware, does at full speed what the simulation did, on every pin and every
clock. The devices at the other end were simulated; their side of the conversation is in the recording.
