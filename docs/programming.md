# Teaching Polyglot a new protocol

The protocols in `programs/` are **examples, not features**. Nothing in the
silicon knows what UART, I2C or USB is. This page walks through adding a
protocol after the chip has been made, using only the toolchain.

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

## 3. Simulate without hardware

```sh
python -m polyglot.run ws2812.pga --push 0xFF00,0x0F5A --cycles 2000 --vcd ws.vcd
```

The simulator is the same model the RTL is verified against cycle by cycle,
so what you see in `ws.vcd` is what the chip will do.

`polyglot.bench` runs it with wires, stimuli and sigrok's decoders around it:

```python
from polyglot.bench import Bench
b = Bench(nets=[("uo0", "ui0")])          # a jumper from uo0 to ui0
b.load(0, "programs/uart_tx.pga")
b.load(1, "programs/uart_rx.pga")
b.push(0, 0x48, 0x69)
b.run(12000, record=["uo0"])
b.decode([("RX", "uo0")], "uart:rx=RX:baudrate=115200", "uart=rx-data")   # ['48', '69']
[w & 0xFFFF for w in b.rx[1]]              # words from core 1 (bit 23 = valid): [0x48, 0x69]
```

`stim=f` puts a device on the pins: `f(t)` returns `{pin: level}` for the pins it
drives and can read what the chip drives in `b.m.pout` and `b.m.poe`.
`test/rtl` runs the same benches on the chip's RTL through its 24 pins.

## 4. Run on the chip

```python
chip.load_json("ws2812.json", core=2)
chip.start(0b0100)
chip.push(2, 0xFF00, 0x0F5A)
```

## 5. Count what the host can deliver

The host port is SPI at clk/8 or slower: a frame is a 16-bit header and 24 bits per
word. At 60 MHz a word takes 192 clocks (3.2 us) inside a burst and about
350 clocks (6 us) when the host polls `FIFOSTAT` for every word. Each FIFO is 4
words deep, 8 with `.fifo_join`.

* **The wire is slower than that** (a 16-bit word lasts more than 6 us, up to
  about 2.6 Mbit/s): autopull and autopush, nothing else to do.
* **The wire is faster**: collect the message first. `mov osr, status` gives the
  number of words in the TX FIFO in bits 2:0 (7 means 7 or 8); wait for enough of
  them, then send without a gap (`usb_fs_tx`, `eth_10baset_tx`). Pack 16 bits in
  every word, and let the program make what it can compute: preamble, padding, CRC.
* **The protocol wants an answer in microseconds**: a host that sees a word arrive
  needs about 1,000 clocks (17 us) to answer it. Queue the answer beforehand and let
  the program decide when to send it (`mil1553_rt`), or use a second core and a flag.

## 6. Traps

Each of these was a bug in the program library, found on the chip's pins.

* `uo7` is the host's MISO. A window (`.out`, `.set`, `.side`) that covers it is an
  assembler error.
* An input is seen 2 clocks after the pad, and an output changes 1 clock after its
  instruction. A device that answers a clock edge is read safely one whole clock period
  after that edge, as the next one goes out (`qspi_flash_read`).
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
| a message faster than the host port | `mov osr, status` / `out x, 3`: wait until it is in the FIFO |
| exact bit timing | delays on every instruction; make every branch path the same length |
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
