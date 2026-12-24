# Real parts at the other end

On the other benches the chip talks to itself or to a logic analyser. Here it talks to parts that somebody else has made, and all of them are on
the desk already: those that sit on the Basys 3, and the ESP32 that serves as the bridge.

| part | what the chip does with it | program |
|---|---|---|
| ESP32, JTAG port | reads the IDCODE of both processors; no software on the ESP32 takes part | `jtag_master` |
| ESP32, UART | random bytes both ways, 115,200 to 3,000,000 baud, with and without parity | `uart_tx`, `uart_rx`, `uart_tx_parity`, `uart_rx_parity` |
| ESP32, I²C controller | is its master, then its target | `i2c_master`, `i2c_target` |
| ESP32, CAN controller | sends it frames that it acknowledges, and acknowledges its frames | `can_tx`, `can_rx` |
| ESP32, a pin | hears recordings of 17 remote controls, learns each one and says it back; the ESP32 measures every pulse | `run_capture`, and what the learner writes |
| SPI flash (Basys 3) | reads its name, writes a page, reads it over one wire and over four, erases it | `flash.pga`, `qspi_flash_read` |
| FT2232HQ USB serial port (Basys 3) | random bytes both ways, 115,200 to 3,000,000 baud | `uart_tx`, `uart_rx` |
| USB keyboard, through the board's PS/2 lines | reads what is typed, asks it for an echo | `ps2_host` |
| four digits, VGA monitor | shows a number and a word that you read | `digits.pga`, `vga_sync`, [`screen.py`](screen.py) |

Neither has been run on the board yet; both run in CI against models of the parts.

## The ESP32: ten wires

The board has the bitstream of [`fpga/basys3`](../basys3), and the bridge stays where it is (D5, D23, D19, D18 and GND on JA1 to JA5). Flash the sketch
[`esp32_bridge.ino`](../esp32_bridge/esp32_bridge.ino) again: it has learned a few things. Then wire what you want to test:

| test | ESP32 | Basys 3 |
|---|---|---|
| `jtag` | D13, D14, D15 | JB1, JB2, JB4 |
| `serial` | D25, D26 | JA7, JC1 |
| `i2c` | D22, D21 | JB7, JB8 |
| `can` | D4 | JB10 |
| `remotes` | D27, D33 | JA10, JC3 |

```sh
pip install pyserial
python fpga/parts/esp32.py --port COM5            # everything, about three minutes
python fpga/parts/esp32.py --port COM5 jtag can   # some of it
```

No resistors are needed: I²C runs at 50 kHz and CAN at 50 kbit/s on the ESP32's own pull-ups. With 2.2k to 4.7k from JB7, JB8 and JB10 to 3.3 V, add
`--pullups` for 100 kHz and 500 kbit/s. When a test fails the script says which wires it needs.

## The parts on the board: no wires

This needs a bitstream of its own ([`onboard_top.v`](onboard_top.v), which has only wires between the chip and the parts). The ESP32 stays the bridge.

```sh
vivado -mode batch -source fpga/parts/build.tcl -tclargs program
python fpga/parts/onboard.py --port COM5          # everything; it asks you to type and to read
python fpga/parts/onboard.py --port COM5 demo     # type: the text appears on the digits (F1) or the monitor (F2), and on the serial port
```

Plug a USB keyboard into the board's USB socket, and a monitor into VGA if there is one. In the demo F1 and F2 give one core another
program while the keyboard and the serial port go on. The flash test uses the last 64 KB, only if they are empty, and leaves them empty.

## Without a board

```sh
fpga/parts/sim.sh build/parts
python3 fpga/parts/esp32.py --sim build/parts     # the sketch itself, compiled for the PC, wired to the RTL
python3 fpga/parts/onboard.py --sim build/parts   # onboard_top.v with two makes of flash, a keyboard, a monitor
```

CI also compiles the sketch with three versions of the Arduino core, and takes away each of the ten wires in turn: the test that needs it has to fail.
