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
time in seconds. The script prints each core's RX FIFO afterwards.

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

plus a pull-up on each of the two nets (about 10k to 3.3 V on a breadboard).
The Basys 3 pull-up on the XDC is not enabled.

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

Both outputs are reproduced by `test/proto/test_fpga_i2c_bench.py` on the golden
model (CI runs it), so a mismatch on the board is wiring or setup.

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
python tools/polyglot/fpga_run.py fpga/basys3/bus_probe.pga --wait 0.1
```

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
