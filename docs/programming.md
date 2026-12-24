# Teaching Polyglot a new protocol

The protocols in `programs/` are **examples, not features**. Nothing in the
silicon knows what UART, I2C or USB is. This page walks through adding a
protocol after the chip has been made, using only the toolchain. Eighteen programs were written from this page and
[isa.md](isa.md) alone, by authors who saw no RTL and no tests ([held-out round 3](../heldout/round3/README.md)).
A program is one file for one core, 128 words at most; the [playground](https://as5161.github.io/tt-polyglot/#bench)
checks and runs one in the browser.

## 1. Draw the waveform and count ticks

Choose a tick (the core clock after `CLKDIV`) so every interesting edge
lands on a whole number of ticks. Every instruction takes exactly
`1 + delay` ticks, so a waveform *is* a list of instructions.

WS2812 bit, 1.2 us = 12 ticks at 10 MHz (`clkdiv 6` at 60 MHz):

```
'1':  ‾‾‾‾‾‾‾‾____      high 8, low 4
'0':  ‾‾‾‾________      high 4, low 8
       |   |   |
tick   0   4   8   12
```

## 2. Write it

```asm
.program ws2812
.clkdiv 6
.side   uo1 1               ; the data pin is driven by side-set
.shift  out left autopull 16
.wrap_target
bit:
    out x, 1        side 0 [3]   ; ticks 8-11 of the previous bit: low
    jmp !x zero     side 1 [3]   ; ticks 0-3: high
    jmp bit         side 1 [3]   ; '1': ticks 4-7 high
zero:
    nop             side 0 [3]   ; '0': ticks 4-7 low
.wrap
```

Four instructions. `.wrap` closes the loop for free, autopull refills the
shift register without losing a tick, and when the host stops sending the
`out` stalls with the line low, which is exactly the WS2812 latch/reset
condition.

## 3. State the timing

Say in the program what the wire must do, in ticks:

```
.timing after bit bit 12 12      ; a bit cell, from the end of `out` to the next one
.timing exact hi zero 4          ; 0 bit: high for 4 ticks
```

`./pg asm ws2812.pga` checks every contract on every path; `./pg prove ws2812.pga` proves it on the
RTL of the whole chip, in all four cores ([timing.md](timing.md)). A slip in a delay is found
here, before any waveform.

## 4. Simulate

```sh
./pg run ws2812.pga --push 0xFF00,0x0F5A --cycles 2000 --vcd ws.vcd
```

The model behind this is the one the RTL is checked against clock by clock. `polyglot.bench` puts wires,
devices and sigrok's decoders around it (run Python with `PYTHONPATH=tools`):

```python
from polyglot.bench import Bench, on_chip
b = Bench(nets=[("uo0", "ui0")])           # a wire from uo0 to ui0
b.load(0, "programs/uart_tx.pga")
b.load(1, "programs/uart_rx.pga")
b.push(0, 0x48, 0x69)
b.run(12000, record=["uo0"])
b.decode([("RX", "uo0")], "uart:rx=RX:baudrate=115200", "uart=rx-data")   # ['48', '69']
[w & 0xFFFF for w in b.rx[1]]              # words from core 1 (bit 23 = valid): [0x48, 0x69]
```

`b.trace` is the recording: one byte per clock, bit `i` for the `i`-th recorded pin.

**A device on the pins** is a function: `Bench(stim=f)`, where `f(t)` returns `{pin: level}` for the pins the device
drives at clock `t`, and may read what the chip drives in `b.m.pout` and `b.m.poe`. Three things to know:

* The keys are pin numbers: `uio0` is 0, `uo0` is 8, `ui0` is 16 (`bench.pin("ui0")`).
* On a pin that both sides drive, put the pin in `nets`, even alone: `nets=[("uio0",)]` makes it a wired-AND with
  a pull-up. Otherwise the device's level simply replaces the chip's.
* To save time the bench asks ahead while the chip is idle, sometimes twice for the same `t`. A device
  that counts its own calls needs `PG_BENCH_SLOW=1` in the environment. For stimuli known in advance use
  `Steps([(clock, {pin: level}), ...])`, which is also much faster.

**The model is kinder than the chip** in two ways. It has no input synchroniser: on the chip an input
is seen 2 clocks later. And its host moves a word in every clock, where a real one needs about 350 (section 6). Both
are right in `on_chip()`, the same class on the chip's RTL, with programs and words going
through the SPI pins:

```python
Bench = on_chip()                          # needs Verilator; builds the RTL the first time
```

Develop on the model, and believe the RTL.

## 5. Run on the chip

```python
chip.load_json("ws2812.json", core=2)      # tools/polyglot/host.py, on the demo board's RP2350
chip.start(0b0100)
chip.push(2, 0xFF00, 0x0F5A)
```

## 6. Count what the host can deliver

The host port is SPI at clk/8 or slower: a frame is a 16-bit header and 24 bits per
word. At 60 MHz a word takes 192 clocks (3.2 us) inside a burst and about
350 clocks (6 us) when the host polls `FIFOSTAT` for every word. Each FIFO is 4
words deep, 8 with `.fifo_join`.

* **The wire is slower than that** (a 16-bit word lasts more than 6 us, up to
  about 2.6 Mbit/s): autopull and autopush. One care: if a transfer opens with a count word, wait for the first data
  word as well before the first edge (`pull ifempty`), or that edge waits for the host.
* **The wire is faster**: collect the message first. `mov osr, status` gives the
  number of words in the TX FIFO in bits 2:0 (7 means 7 or 8); wait for enough of
  them, then send without a gap (`usb_fs_tx`, `eth_10baset_tx`). Pack 16 bits in
  every word, and let the program make what it can compute: preamble, padding, CRC.
* **The protocol wants an answer in microseconds**: a host that sees a word arrive
  needs about 1,000 clocks (17 us) to answer it. Queue the answer beforehand and let
  the program decide when to send it (`mil1553_rt`), or use a second core and a flag.

## 7. Traps

Most of these were a bug in the program library or cost somebody an hour.

* **Outputs are low until the first instruction** (and every `uio` is an input). A chip select or a serial line that rests
  high goes there in the first instruction. Give the other side its idle time before the first `pull`: words may
  already be waiting.
* `uo7` is the host's MISO. A window (`.out`, `.set`, `.side`) that covers it is an
  assembler error.
* An input is seen 2 clocks after the pad, and an output changes 1 clock after its
  instruction: N clocks after an instruction that makes an edge, you see the pad as it was N - 3 clocks after
  that edge. A device that answers a clock edge is read safely one whole clock period
  later, as the next edge goes out (`qspi_flash_read`).
* `in` with autopush waits when the RX FIFO is full, and samples the pin only when the host has made room. If the
  samples have to be on time, collect the message in the ISR and `push` at the end, or `push noblock`.
* A stuffed bit of the line-coding unit does not shift the OSR. If it falls between two
  words the OSR is still empty after it, so a loop that counts words with `jmp x--`
  counts one too many. Load the next word with `pull` before the `out`
  (`ax25_hdlc_tx`), or test `txne` (`usb_fs_tx`). A frame can also end in one.
* `mov isr, ...` re-arms the line decoder from the level of pin `IN_BASE`, and the encoder
  shares that state. Arm the encoder with `set pins` just before the first coded bit.
* A line that is already active when the core starts is not a start bit: wait for idle
  first (`uart_rx`).
* `wait match` and `mov x, pins` see 16 pins from `IN_BASE`, the other cores' too: mask them.

## Idioms

| need | idiom |
|---|---|
| a message faster than the host port | `mov osr, status` / `out x, 3`: wait until it is in the FIFO (shifting left, `out null, 13` comes first) |
| exact bit timing | delays on every instruction; make every branch path the same length |
| a byte loop without a counter | `.shift out right 8` and `jmp !osre bit` |
| wait, but not for ever | `poll: jmp !pin got` / `jmp x-- poll` |
| XOR of all bytes sent | `.crc 0x0100 out`, MSB first: the top byte of the CRC |
| clock + data in one instruction | `out pins, 1 side 0 [1]` |
| sample in the middle of a bit | `wait 0 pin 0` on the start edge, then `set x, 7 [10]` |
| open-drain bus (I2C, 1-Wire, SMBus) | `.opendrain`: `set pins, 0` pulls low, `1` releases |
| clock stretching / handshakes | `wait 1 gpio SCL` |
| NRZI / toggle coding | `.in` = `.out` pins, then `mov pins, !pins` |
| bit stuffing | count ones in `y` with `jmp y--` |
| differential pairs | 2 side-set pins, write `0b01` / `0b10` |
| multi-pin pattern (SE0, bus idle) | `wait 1 match` with mask in `Y`, value in `X` |
| CRC / FCS | `.crc POLY reflect in`: free on every 1-bit shift |
| measure a pulse | count with `add x, 1` + `jmp pin`, or read `time` |
| byte framing to the host | `.shift in right autopush 8`: bytes arrive right-justified |
| coordinate cores | `flag set n` / `wait 1 flag n` (auto-clears) |
| several lanes in phase | start them with one `CTRL` write (EN + DIVSYNC) |
| exact non-integer baud rate | `.clkdiv 4.5` (8-bit fractional divider in `CLKDIV[23:16]`) |
| lock divider to incoming edges | `.dpll fall` / `rise` / `both` (resets `divcnt` on `JMP_PIN` edges) |
| burst 8 words in one direction | `.fifo_join tx` or `.fifo_join rx` (reconfigures 4+4 into 8-deep FIFO) |
| core-to-core loopback without jumpers | write pin mask to `LOOP` (`0xA7`) to loop `uio[7:0]` internally |

## Bigger examples in the repo

* `usb_ls_tx.pga`: USB low speed, written entirely in software: NRZI via
  `mov pins, !pins`, bit-stuffing via a `y` counter, and every branch
  balanced to exactly 40 ticks per bit. EOP generation and a completion flag.
* `manchester_tx.pga`: 10BASE-T style differential Manchester at 6 clocks
  per bit (10 Mbit/s needs a 60 MHz clock; transmit only).
* `swd.pga`: ARM Serial Wire Debug in 14 words: host-driven request and
  data phases, SWDIO released for turnaround, ACK and parity sampled with a
  cycle of setup. `test/proto/test_swd.py` runs it against an ADIv5 SW-DP model.
* `dshot600.pga`: a complete drone-ESC protocol in 4 words. `.clkdiv 12.5`
  uses the fractional divider so every bit is exactly 100 clocks (1.667 us at
  60 MHz); T1H and T0H come from the delay fields.
* `ir_nec_tx.pga`: an NEC IR remote with the 38 kHz carrier made in
  software (one carrier period = 3 ticks, 1 high + 2 low). With X and Y busy
  counting carrier periods and space ticks, the 32-bit counter lives in ISR
  (`mov x, isr` / `jmp x-- more` / `mov isr, x`) and `pull ifempty` refills
  OSR at the same cost in every bit, so every bit is exact.
* `dmx512_tx.pga` and `lin_tx.pga`: one FIFO word per byte, with bit 8
  requesting a BREAK (plus MAB, or delimiter and SYNC 0x55 for LIN) before
  the byte; the fetch of the next word is counted as the stop bits.
* `i2c_master.pga`: START, repeated START, STOP, ACK/NACK and clock
  stretching in 19 instructions, with a host-friendly 1-word-per-byte command format.
* The test suite writes a pulse-width meter *inline in a test* and runs it
  next to three other protocols.
