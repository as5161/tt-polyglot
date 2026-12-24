# Polyglot on a Basys 3 (Artix-7 xc7a35t)

The whole `tt_um_polyglot` design (same RTL as the ASIC, behavioral SRAM bank)
on a Digilent Basys 3, clocked at exactly 60 MHz by an MMCM. Use it to run real
protocol programs against real devices before the chip exists.

## Build

```sh
vivado -mode batch -source fpga/basys3/build.tcl     # from the repo root
```

Writes `fpga/basys3/build/polyglot_basys3.bit` plus timing and utilisation
reports (not committed). Last build: timing met (WNS +0.387 ns), 38 % LUTs.

## Pins

| Pmod | signals |
|---|---|
| JA | host SPI: JA1 CS_n, JA2 MOSI, JA3 MISO, JA4 SCK; JA7..JA10 = `ui[3:0]` |
| JB | `uio[7:0]`: JB1..JB4 = uio0..3, **JB7 = uio4, JB8 = uio5, JB9 = uio6, JB10 = uio7** |
| JC | `uo[6:0]`, JC `ui[4]` |

The host SPI port is driven by an ESP32 bridge on JA (3.3 V logic). The bridge
protocol is: 2-byte big-endian length, then that many bytes to clock out on
SPI; it answers with the same number of bytes clocked in. The sketch is
`fpga/esp32_bridge/esp32_bridge.ino` (bit-banged mode-0 SPI; CS = GPIO5,
MOSI = GPIO23, MISO = GPIO19, SCK = GPIO18; 115200 baud; verified on the board
9 Dec 2026). With the FPGA attached, every byte through the bridge is a host
SPI command: don't send test patterns through it.

## Running programs

```sh
pip install pyserial
python tools/polyglot/fpga_run.py programs/uart_tx.pga --port COM5 --push "0:0x48,0x69"
```

`--port` defaults to `$POLYGLOT_PORT`, then `COM5`. One program per core,
in order. `--push "core:w,w"` fills a TX FIFO before the cores start (repeatable),
`--loop 0xFF` turns on the internal `R_LOOP` pin loopback, `--wait` is the run
time in seconds. The script clears every FIFO before loading (so words left in a
FIFO by a run that hung cannot leak into the next run) and prints each core's
RX FIFO afterwards.

Benches with real parts at the other end (flash, keyboard, monitor, CAN, I²C, JTAG): [`fpga/parts`](../parts).

## Teach it a remote control

Press one button of any infrared remote; the chip works out how it talks and presses the button itself.

| part | leg | Basys 3 |
|---|---|---|
| TSOP38238 (or TSOP4838, VS1838B) | 1 OUT | JA10 (`ui3`) |
| | 2 GND | JA11 |
| | 3 VS | JA12 (3.3 V) |
| infrared LED, 940 nm | long leg | JC4 (`uo3`), through 150 ohms |
| | short leg | JC5 (GND) |

The bridge needs the sketch in [`fpga/esp32_bridge`](../esp32_bridge) as it is since 24 Dec 2026: it collects the edges by
itself, because a PC answers too slowly.

```sh
python fpga/basys3/remote.py --port COM5 --log remote.json
> (Enter)     listen: press a button.  It prints the protocol it found and the data
> 1           say button 1
> q
```

Core 1 records the edges (`run_capture.pga`). The PC finds the coding from them alone
([`learn.py`](../../tools/polyglot/learn.py)), writes a program and checks its timing contracts. Core 3 says the message and core 2
([`ir_carrier.pga`](ir_carrier.pga)) puts it on 38 kHz. Turn the LED towards the receiver and core 1 hears what the chip
says: the script compares it with what it was asked to say. The LED on the board (LD3) lights up with it.

`python3 fpga/basys3/remote.py --sim build/rtl` runs the same script against the chip's RTL with recordings of 17 remotes, from
a LEGO Mindstorms tower to an air conditioner.

## I2C on the bench (master and target on the same chip)

Both cores sit in one cluster and the cluster's pin merge is last-writer-wins,
not a wired-AND. Two cores can therefore not share an open-drain line inside the
chip; the wired-AND has to happen on an external wire. So the target lives on
different pins (`i2c_target_uio67.pga`: SCL uio6, SDA uio7) and the Pmod is
jumpered:

```
JB7 (uio4, master SCL) ---- JB9  (uio6, target SCL)
JB8 (uio5, master SDA) ---- JB10 (uio7, target SDA)
```

plus a pull-up on each of the two nets (4.7k-10k to 3.3 V, Pmod pin 6 or 12).
**The pull-ups are required**: the chip only ever pulls a line low or lets go of
it, and the XDC enables no FPGA pull-up. Without them the master hangs waiting
for SCL to rise (both cores' RX stay empty) and the bus probes read `0x0000`.

Write 0xDE to address 0x42:

```sh
python tools/polyglot/fpga_run.py programs/i2c_master.pga fpga/basys3/i2c_target_uio67.pga \
    --loop 0 --push "0:0xA120,0x77A0" --wait 0.1
# Core 0 RX: ['0x108', '0x1bc']   (address ACK, data ACK)
# Core 1 RX: ['0xde']
```

Write, then read 0x5A back with a repeated START (the read ends with a NACK):

```sh
python tools/polyglot/fpga_run.py programs/i2c_master.pga fpga/basys3/i2c_target_uio67.pga \
    --loop 0 --push "1:0x5A" --push "0:0xA120,0x77A0,0xA160,0x7FE0" --wait 0.1
# Core 0 RX: ['0x108', '0x1bc', '0x10a', '0xb5']
```

Clock stretching: the same read with nothing pushed to the target. The target
holds SCL low while it waits for a reply byte, so the master stops after the read
address:

```sh
python tools/polyglot/fpga_run.py programs/i2c_master.pga fpga/basys3/i2c_target_uio67.pga \
    --loop 0 --push "0:0xA120,0x77A0,0xA160,0x7FE0" --wait 0.1
# Core 0 RX: ['0x108', '0x1bc', '0x10a']   PINS: ...af  (uio4 and uio6, SCL, low)
```

All three outputs are reproduced by `test/proto/test_fpga_i2c_bench.py` on the
golden model (CI runs it), so a mismatch on the board is wiring or setup.

### Checking the wiring without a multimeter

`bus_probe.pga` (uio4/uio5) and `bus_probe_67.pga` (uio6/uio7) sample both lines
with the chip's pins released and print 16-bit words:

| word | meaning |
|---|---|
| `0xffff` | both lines pulled up (good) |
| `0x5555` | SCL pulled up, SDA not (missing SDA wire or pull-up) |
| `0xaaaa` | SDA pulled up, SCL not |
| `0x0000` | neither |

```sh
python tools/polyglot/fpga_run.py fpga/basys3/bus_probe.pga --push "0:1" --wait 0.1
python tools/polyglot/fpga_run.py fpga/basys3/bus_probe_67.pga --push "0:1" --wait 0.1
```

The pushed word fires one shot; without it the probe returns nothing.

An I2C result with `Core 0 RX ['0x109', '0x1bd']` means the master got a NACK
(nothing answered); with `R_LOOP` set it is the master hearing itself, not a pass.

## UART on the bench

One jumper, **JC1 (`uo0`, TX) -> JA7 (`ui0`, RX)**:

```sh
python tools/polyglot/fpga_run.py programs/uart_tx.pga programs/uart_rx.pga \
    --push "0:0x48,0x69" --wait 0.1
# Core 1 RX: ['0x48', '0x69']  'Hi'     FLAGS: 0x00
```

At most 4 bytes per run (TX FIFO depth). `uart_rx` waits for an idle (high)
line before it looks for a start bit, because `uo0` comes out of reset low;
without that wait the first byte of the first run arrives shifted (`0x90`) with
flag 0 set. `test/proto/test_fpga_uart_bench.py` reproduces both on the model.

## Four cores at once

With both the I2C jumpers (and pull-ups) and the UART jumper in place, the
write + read and a UART transfer run together on all four cores:

```sh
python tools/polyglot/fpga_run.py programs/i2c_master.pga fpga/basys3/i2c_target_uio67.pga \
    programs/uart_tx.pga programs/uart_rx.pga --loop 0 --push "1:0x5A" \
    --push "0:0xA120,0x77A0,0xA160,0x7FE0" --push "2:0x48,0x69" --wait 0.1
# Core 0 RX: ['0x108', '0x1bc', '0x10a', '0xb5']
# Core 1 RX: ['0xde']
# Core 3 RX: ['0x48', '0x69']  'Hi'      FLAGS: 0x00
```

## SPI on the bench (master and target on the same chip)

`spi_master` uses uio0-3, so the target is moved to uio4-7
(`spi_target_uio47.pga`). Remove the I2C jumpers and fit four:

```
JB1 (uio0, SCK)  ---- JB8  (uio5)
JB2 (uio1, CS_n) ---- JB9  (uio6)
JB3 (uio2, MOSI) ---- JB7  (uio4)
JB4 (uio3, MISO) ---- JB10 (uio7)
```

```sh
python tools/polyglot/fpga_run.py fpga/basys3/spi_master_div8.pga fpga/basys3/spi_target_uio47.pga \
    --push "1:0x5A,0x3C" --push "0:0xA5,0x0F" --wait 0.1
# Core 0 RX: ['0x5a', '0x3c']   (the target's bytes)
# Core 1 RX: ['0xa5', '0xf']    (the master's bytes)
```

The bench master runs at `clkdiv 8` (1.875 MHz). With `programs/spi_master.pga`
(`clkdiv 4`) the master reads the target one bit late (`0x6d, 0x1e`): each
direction passes the 2-flop input synchronisers plus up to a clock of
asynchronous sampling, and a target on the same chip uses up all of the 8-clock
SCK-low phase. A real SPI device answers in tens of ns and is not affected.
`test/proto/test_fpga_spi_bench.py` models the synchroniser delay: `clkdiv 8`
gives the exact bytes, `clkdiv 4` puts the master's bytes one bit late.

Bench results above: Basys 3 with the ESP32 bridge, 9 Dec 2026.

## Run every board job: `fpga_runall.py`

`fpga/basys3/make_runall.py` turns the protocol cases of `test/sigrok` that
need only jumpers and pull-ups into board jobs (`runall.json`, 20 jobs, with
the golden model's expected RX words and FLAGS). Then, with the bridge on JA:

```sh
pip install pyserial
python tools/polyglot/fpga_runall.py --list                 # the wiring groups
python tools/polyglot/fpga_runall.py --port <serial port>   # everything; asks for each group's jumpers
```

The script compares every core's RX words and FLAGS with the model and writes
`runall_results.txt`. The committed file is the 14 Dec 2026 run (20/20 match),
cleaned up from the console output (the script's own summary line ends with
"(N selected)", and it marks with "(cut)" every job whose payload was cut to
what the TX FIFOs hold; the comparison with the model is still exact).

## Logic-analyser sweep: `la_sweep.py`

With an `fx2lafw` logic analyser (sigrok) on Pmod JC (or JB), `la_sweep.py`
runs the single-core transmit cases of `test/sigrok` on the board, captures
the pins and hands the capture to the same sigrok decoder the model case uses:

```sh
python fpga/basys3/la_sweep.py --port <serial port> --bank JC [--only ws2812 ir_nec_tx]
```

How a case runs on the board: the case's `run()` calls are recorded, then the
whole case runs in one capture (reset and load once; the words of each `run()`
pushed when that run starts, as on the model, where the chip keeps running
between runs). The capture is resampled to the rate the case asked the model
for (60 MHz / `every`), so the case's own checkers read it. Where a checker
needs model-exact timing, the bench's limits are added explicitly and printed:

- `uart_strict` tolerance + one analyzer sample;
- `ax25_hdlc_tx`, `morse_tx`, `servo_pwm` (intervals checked as exact multiples
  of the bit/unit time): an interval within one analyzer sample + 300 ppm of
  the grid is rounded to it; anything further off is left and fails (a morse
  unit 0.2% slow fails).

Not measurable on this bench, reported as `SKIP` with the reason and not
counted: `usb_fs_tx`, `manchester_tx` (edge rate past the analyzer),
`usb_pd_bmc_tx` (the 115200-baud bridge cannot refill the FIFO in time),
`seven_seg_mux` (11 pins, the analyzer has 8), `vga_sync` (exact 15 MHz tick
counts), `pwm_out` (one analyzer sample is 2.5-5% of its period; the check
needs ±1.5%), `rs485_tx` and `modbus_tx` (their second burst is pushed while
the chip runs, and the bridge streams words to the FPGA ~110 µs apart, slower
than one 87 µs byte at 115200 baud, so the line goes idle mid-burst). These are covered by the model and gate-level runs. `spdif_tx`
needs `--rate 24000000` (6 MHz BMC cells: 2 samples per cell at 12 MHz).

JB (`--bank JB`): analyzer CH1-CH4 on JB1-JB4 (uio0-3), CH5-CH8 on JB7-JB10
(uio4-7), GND on JB5/JB11; 4.7k-10k pull-ups to 3.3 V on JB1, JB2 (`ps2_device`). The SPI-master cases need MOSI looped to MISO, a jumper
JB3-JB4, which must come off for `tlc5620` (it drives both), so JB is two runs:
`--only spi_master` with the jumper, `--only tlc5620 ps2_device` without
(the analyzer clips only watch; the loopback needs its own wire, checked by the
chip reading JB4 back). `can_fd_tx` is SKIP: its 12-word frame is more than the
8-deep FIFO, and the bridge cannot stream the rest at the 2 Mbit/s data phase. `cec_tx`, `am2302_rx`, `onewire_od` and `hc595` check against a
device the model plays (follower, sensor, 1-Wire slave, '595 chain): SKIP.
What the cores received (`b.rx`) is read back from the RX FIFOs after each
capture.

Bench facts the harness handles, measured on the 16 Dec captures: fx2lafw
returns ~22 junk samples past the count asked for (dropped); until enable the
pins hold the previous case's levels (the trace starts where the program takes
the line); one bridge round trip is ~3.5 ms (words are pushed as many per frame
as the FIFO takes); the uart-stacked `dmx512` decoder's annotations are mapped
to the older decoder's words.

`--dry-run` runs the same harness without a board: the model plays the board,
with a 1-3 ms bridge delay between runs and an analyzer at `--rate` with a
random phase, a clock up to 100 ppm off and the pins holding a random level
before enable (`--seed` to repeat one).

Results (16-17 Dec 2026, bitstream SHA-256 `2cdcad71…cc67106`), each with its
raw console log and its captures + `MANIFEST.txt`:

| Bank | Result | Log | Captures |
|---|---|---|---|
| JC, 24 MHz | 13/13 | `la_sweep_raw.txt` | `captures/` |
| JB, JB3-JB4 loopback | 5/5 (SPI master modes 1-3, 16-bit, LSB-first) | `la_sweep_jb_spi_raw.txt` | `captures_jb_spi/` |
| JB | 2/2 (`tlc5620`, `ps2_device`) | `la_sweep_jb_raw.txt` | `captures_jb/` |

Every capture is kept as a sigrok session file in `fpga/basys3/captures/`
(`<case>.sr`, all 8 pins of the bank, untrimmed), with `MANIFEST.txt` giving
each file's case, result, sample rate, channel map (`chN` = bank pin N) and
SHA-256, and the SHA-256 of `build/polyglot_basys3.bit` (`--bitstream` to point
elsewhere, `--no-save` to skip). Re-decode one without the board:

```sh
sigrok-cli -i fpga/basys3/captures/<case>.sr -P <decoder>:<channel>=<N>   # N: the chN in MANIFEST.txt
```

Bitstream on the board for the 15 Dec 2026 re-runs: `polyglot_basys3.bit`,
SHA-256 `2cdcad716dd05a9587cc13fcbc9bf97cbe9b15f94d92d2cac0a9c108fcc67106`.
