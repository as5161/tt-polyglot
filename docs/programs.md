# The 126 programs

Every program here is run on the chip's RTL, and on its tapeout netlist, through the 24 pins ([`test/rtl`](../test/rtl)), and read by something that does not
share code with it: a **sigrok** decoder, a decoder written from the protocol's specification, or a **device model** (an EEPROM, a PHY,
an SD card, a JTAG TAP...) that answers on the pins and checks the timing.

```sh
./pg test                      # all of them, about five minutes
./pg test dali cec             # some
```

or open one in the [playground](https://as5161.github.io/tt-polyglot/#bench). "words" is the size of the program; a core holds 256, a program at most 128.

## Serial / UART family (20)

| program | words | what | checked by |
|---|---|---|---|
| [`uart_tx`](../programs/uart_tx.pga) | 4 | 8N1 115200 transmit | sigrok:uart |
| [`uart_rx`](../programs/uart_rx.pga) | 9 | 8N1 115200 receive | sigrok:uart + FIFO |
| [`uart_tx_parity`](../programs/uart_tx_parity.pga) | 6 | 8E1, parity from the CRC engine | sigrok:uart (parity=even) |
| [`uart_rx_parity`](../programs/uart_rx_parity.pga) | 17 | 8E1 receive, parity check in hardware | sigrok:uart + FIFO/flags |
| [`uart_tx_9bit`](../programs/uart_tx_9bit.pga) | 4 | 9-bit multidrop / address bit | sigrok:uart (data_bits=9) |
| [`uart_rx_9bit`](../programs/uart_rx_9bit.pga) | 34 | 9-bit UART with multidrop address filtering | uart_tx_9bit loopback |
| [`uart_tx_cts`](../programs/uart_tx_cts.pga) | 5 | UART TX with hardware flow control | sigrok:uart + CTS model |
| [`uart_rx_autobaud`](../programs/uart_rx_autobaud.pga) | 47 | auto-baud receiver: learns the bit time from 0x55 | sigrok:uart + FIFO |
| [`rs485_tx`](../programs/rs485_tx.pga) | 9 | RS-485 TX with driver enable timing | sigrok:uart + DE check |
| [`modbus_tx`](../programs/modbus_tx.pga) | 17 | Modbus RTU TX, CRC-16 appended in hardware, 3.5-char gap | sigrok:uart,modbus |
| [`modbus_rx`](../programs/modbus_rx.pga) | 10 | Modbus RTU receive, hardware CRC-16 | sigrok:uart,modbus + CRC |
| [`midi_rx`](../programs/midi_rx.pga) | 9 | MIDI IN 31250 baud | sigrok:midi + FIFO |
| [`sbus_tx`](../programs/sbus_tx.pga) | 7 | Futaba S.BUS 100 kbit/s inverted 8E2 | sigrok:uart (8E2 inverted) |
| [`sbus_rx`](../programs/sbus_rx.pga) | 22 | S.BUS receiver, inverted line, parity in the CRC unit | sbus_tx loopback + independent 8E2 stimulus |
| [`dmx512_tx`](../programs/dmx512_tx.pga) | 11 | DMX512-A 250 kbit/s, BREAK + MAB | sigrok:dmx512 |
| [`dmx512_rx`](../programs/dmx512_rx.pga) | 16 | DMX512-A receive: BREAK/MAB detection, start code | sigrok:dmx512 + FIFO |
| [`lin_tx`](../programs/lin_tx.pga) | 13 | LIN 2.x 19.2 kbit/s frame | sigrok:uart,lin |
| [`lin_rx`](../programs/lin_rx.pga) | 17 | LIN responder: break detection, sync, PID, data | sigrok:lin on the line + model |
| [`irda_sir_tx`](../programs/irda_sir_tx.pga) | 14 | IrDA SIR 115200 encoder | irda_sir_rx loopback + pulse-width check |
| [`irda_sir_rx`](../programs/irda_sir_rx.pga) | 15 | IrDA SIR decoder with per-pulse retiming | model (independent SIR stimulus, -2% / +2% baud) |

## Synchronous serial (22)

| program | words | what | checked by |
|---|---|---|---|
| [`spi_master`](../programs/spi_master.pga) | 11 | mode 0 master, full duplex | sigrok:spi |
| [`spi_master_mode1`](../programs/spi_master_mode1.pga) | 11 | SPI mode 1, 8-bit, MSB first | sigrok:spi |
| [`spi_master_mode2`](../programs/spi_master_mode2.pga) | 11 | SPI mode 2, 8-bit, MSB first | sigrok:spi |
| [`spi_master_mode3`](../programs/spi_master_mode3.pga) | 11 | SPI mode 3, 8-bit, MSB first | sigrok:spi |
| [`spi_master_16`](../programs/spi_master_16.pga) | 11 | SPI mode 0, 16-bit, MSB first | sigrok:spi |
| [`spi_master_lsb`](../programs/spi_master_lsb.pga) | 11 | SPI mode 0, 8-bit, LSB first | sigrok:spi |
| [`spi_target`](../programs/spi_target.pga) | 25 | mode 0 target, MISO tri-state | sigrok:spi |
| [`i2c_master`](../programs/i2c_master.pga) | 19 | 100 kHz master, repeated START, clock stretching | sigrok:i2c |
| [`i2c_target`](../programs/i2c_target.pga) | 79 | target at 0x42, hardware clock stretching | sigrok:i2c |
| [`microwire_master`](../programs/microwire_master.pga) | 26 | Microwire 93C46: EWEN, WRITE with ready polling, READ | sigrok:microwire,eeprom93xx + 93C46 model |
| [`mdio_master`](../programs/mdio_master.pga) | 29 | Clause 22 MDIO read/write | sigrok:mdio + PHY model |
| [`jtag_master`](../programs/jtag_master.pga) | 34 | JTAG: reset, IR/DR scans, IDCODE, BYPASS | sigrok:jtag + TAP model |
| [`swd`](../programs/swd.pga) | 14 | ARM SWD host vs an ADIv5 SW-DP model | model (ADIv5 SW-DP) |
| [`qspi_flash_read`](../programs/qspi_flash_read.pga) | 22 | Quad-SPI flash Fast Read Quad Output | model (QSPI flash, 0x6B) |
| [`sdcard_spi_cmd`](../programs/sdcard_spi_cmd.pga) | 56 | SD card SPI-mode command engine, CRC7 in the CRC unit | sigrok:spi,sdcard_spi + card model (checks CRC7) |
| [`sdcard_sd_cmd`](../programs/sdcard_sd_cmd.pga) | 40 | SD native-bus commands and R1/R2/R3/R7 responses | sigrok:sdcard_sd + card model (CRC7 both ways) |
| [`tm1637`](../programs/tm1637.pga) | 21 | TM1637 4-digit display driver | model (TM1637 with ACKs) |
| [`hx711`](../programs/hx711.pga) | 11 | HX711 24-bit load-cell ADC | model (HX711) |
| [`hc595`](../programs/hc595.pga) | 7 | 74HC595 chain (16 outputs) | sigrok:spi + 2 x '595 model |
| [`max7219`](../programs/max7219.pga) | 6 | MAX7219 LED driver register writes | sigrok:spi,max7219 |
| [`tlc5620`](../programs/tlc5620.pga) | 9 | TLC5620 quad DAC | sigrok:tlc5620 |
| [`nes_gamepad`](../programs/nes_gamepad.pga) | 6 | NES/SNES controller reader (CD4021) | sigrok:spi,nes_gamepad |

## Single-wire / pulse-coded (14)

| program | words | what | checked by |
|---|---|---|---|
| [`onewire`](../programs/onewire.pga) | 22 | 1-Wire master: reset/presence, bytes | sigrok:onewire_link |
| [`onewire_od`](../programs/onewire_od.pga) | 21 | 1-Wire overdrive master | sigrok:onewire_link (overdrive) + device model |
| [`am2302_rx`](../programs/am2302_rx.pga) | 15 | AM2302/DHT22 reader | sigrok:am230x + sensor model |
| [`ws2812`](../programs/ws2812.pga) | 4 | WS2812 800 kHz GRB stream | sigrok:rgb_led_ws281x |
| [`ws2812_rx`](../programs/ws2812_rx.pga) | 4 | WS2812 stream receiver | sigrok:rgb_led_ws281x + ws2812 loopback |
| [`apa102`](../programs/apa102.pga) | 18 | APA102/SK9822 LED strip, 15 MHz | model (APA102 strip) |
| [`dshot600`](../programs/dshot600.pga) | 4 | DShot600, fractional divider | model (DShot600 decoder) |
| [`wiegand_tx`](../programs/wiegand_tx.pga) | 10 | Wiegand 26-bit card format | sigrok:wiegand |
| [`wiegand_rx`](../programs/wiegand_rx.pga) | 5 | Wiegand receiver (wait match on two lines) | sigrok:wiegand + wiegand_tx loopback |
| [`ps2_device`](../programs/ps2_device.pga) | 12 | PS/2 keyboard to host, odd parity from the CRC engine | sigrok:ps2 |
| [`ps2_host`](../programs/ps2_host.pga) | 49 | PS/2 host: receive and send with ACK | sigrok:ps2 + ps2_device loopback + device model |
| [`cec_tx`](../programs/cec_tx.pga) | 20 | HDMI-CEC initiator with ACK sampling | sigrok:cec + follower model |
| [`dali_tx`](../programs/dali_tx.pga) | 10 | DALI forward frame, Manchester from the line-coding unit | sigrok:dali |
| [`dali_rx`](../programs/dali_rx.pga) | 8 | DALI receiver, LCU Manchester decode | sigrok:dali on the stimulus + model |

## Automotive, avionics, industrial (7)

| program | words | what | checked by |
|---|---|---|---|
| [`can_tx`](../programs/can_tx.pga) | 122 | CAN 2.0A 500 kbit/s, stuffing, CRC-15, ACK | sigrok:can |
| [`can_rx`](../programs/can_rx.pga) | 121 | CAN 2.0A receive, DPLL, ACK slot | sigrok:can + FIFO |
| [`can_fd_tx`](../programs/can_fd_tx.pga) | 21 | CAN FD 500 k / 2 Mbit/s BRS, CRC-17 | sigrok:can (FD) |
| [`j1850_vpw_tx`](../programs/j1850_vpw_tx.pga) | 55 | SAE J1850 VPW, CRC-8 in the CRC unit | model (independent VPW decoder, CRC-8 SAE J1850) |
| [`arinc429_tx`](../programs/arinc429_tx.pga) | 26 | ARINC 429 100 kbit/s, parity in the CRC unit | model (independent bipolar-RZ decoder) |
| [`mil1553_rt`](../programs/mil1553_rt.pga) | 64 | MIL-STD-1553B remote terminal: answers its commands within 4-12 us | model (MIL-STD-1553B encoder and decoder) |
| [`mil1553_bc`](../programs/mil1553_bc.pga) | 52 | MIL-STD-1553B bus controller: messages, parity, response time | model (MIL-STD-1553B decoder) + mil1553_rt loopback |

## USB, Ethernet, line codes (11)

| program | words | what | checked by |
|---|---|---|---|
| [`usb_ls_tx`](../programs/usb_ls_tx.pga) | 30 | USB 1.5 Mbit/s NRZI, stuffing, EOP | sigrok:usb_signalling,usb_packet |
| [`usb_ls_rx`](../programs/usb_ls_rx.pga) | 49 | USB 1.5 Mbit/s receive, unstuffing, EOP | model (USB 1.1 encoder) + usb_ls_tx loopback |
| [`usb_fs_tx`](../programs/usb_fs_tx.pga) | 31 | USB 12 Mbit/s NRZI via LCU | sigrok:usb_signalling,usb_packet |
| [`usb_fs_rx`](../programs/usb_fs_rx.pga) | 16 | USB 12 Mbit/s receive, unstuffing, EOP | model (USB 1.1 encoder) + usb_fs_tx loopback |
| [`usb_pd_bmc_tx`](../programs/usb_pd_bmc_tx.pga) | 10 | USB-PD 300 kbit/s BMC, 4B5B, CRC-32 | sigrok:usb_power_delivery |
| [`eth_10baset_tx`](../programs/eth_10baset_tx.pga) | 51 | 10BASE-T 10 Mbit/s TX: preamble, padding, CRC-32 on chip | model (IEEE 802.3 Manchester decoder, zlib CRC-32) |
| [`manchester_tx`](../programs/manchester_tx.pga) | 6 | 10 Mbit/s Manchester, differential | model (IEEE 802.3 Manchester decoder) |
| [`manchester_rx`](../programs/manchester_rx.pga) | 14 | IEEE Manchester decoder, edge re-timed | model (independent encoder, 0.97-1.03x rate) |
| [`spdif_tx`](../programs/spdif_tx.pga) | 13 | S/PDIF 3 Mbit/s BMC subframe | model (test/proto/test_spdif.py) |
| [`ax25_hdlc_tx`](../programs/ax25_hdlc_tx.pga) | 65 | AX.25 HDLC: NRZI + zero insertion + FCS in hardware | model (independent NRZI/HDLC decoder, CRC-16/X.25) |
| [`qi_tx`](../programs/qi_tx.pga) | 31 | Qi wireless-power packets (BMC, parity in the CRC unit) | sigrok:qi |

## Audio and video (8)

| program | words | what | checked by |
|---|---|---|---|
| [`i2s_tx`](../programs/i2s_tx.pga) | 12 | I2S master 16-bit stereo 48 kHz, exact BCLK | sigrok:i2s |
| [`i2s_rx`](../programs/i2s_rx.pga) | 7 | I2S slave receiver | sigrok:i2s + FIFO |
| [`tdm_tx`](../programs/tdm_tx.pga) | 15 | TDM8 audio, 6.144 MHz BCLK from the fractional divider | sigrok:tdm_audio |
| [`pdm_mic_rx`](../programs/pdm_mic_rx.pga) | 17 | PDM microphone decimator, 2.5 MHz clock | model (sigma-delta PDM mic) |
| [`vga_sync`](../programs/vga_sync.pga) | 51 | VGA 640x480@60 sync generator | model (VESA 640x480 timing checker) |
| [`seven_seg_mux`](../programs/seven_seg_mux.pga) | 23 | 4-digit multiplexed 7-segment display | sigrok:seven_segment + model (ghosting check) |
| [`lcd_8080`](../programs/lcd_8080.pga) | 15 | 8080 parallel display bus, 100 ns/byte | model (8080 bus timing checker) |
| [`hd44780_4bit`](../programs/hd44780_4bit.pga) | 25 | HD44780 LCD, 4-bit, timed waits | model (HD44780 timing checker) |

## Infrared, RF remotes, time codes (10)

| program | words | what | checked by |
|---|---|---|---|
| [`ir_nec_tx`](../programs/ir_nec_tx.pga) | 32 | NEC IR, 38 kHz software carrier | sigrok:ir_nec |
| [`ir_nec_rx`](../programs/ir_nec_rx.pga) | 13 | NEC IR receiver (demodulated input) | model (independent NEC encoder) + sigrok:ir_nec |
| [`ir_rc5_tx`](../programs/ir_rc5_tx.pga) | 7 | Philips RC-5, bi-phase from the line-coding unit | sigrok:ir_rc5 |
| [`ir_rc5_rx`](../programs/ir_rc5_rx.pga) | 8 | RC-5 receiver, Manchester in the line-coding unit | sigrok:ir_rc5 on the stimulus + model |
| [`ir_rc6_tx`](../programs/ir_rc6_tx.pga) | 16 | Philips RC-6 mode 0, double-width trailer bit | sigrok:ir_rc6 |
| [`ir_sirc_tx`](../programs/ir_sirc_tx.pga) | 19 | Sony SIRC 12-bit, 40 kHz software carrier | model (SIRC pulse-width decoder) |
| [`ir_sirc_rx`](../programs/ir_sirc_rx.pga) | 16 | Sony SIRC 12-bit receiver | model (independent SIRC envelope) |
| [`pt2262_tx`](../programs/pt2262_tx.pga) | 23 | PT2262 433 MHz remote encoder | sigrok:rc_encode |
| [`dcf77_tx`](../programs/dcf77_tx.pga) | 16 | DCF77 time-code generator (pulse width = the bit) | sigrok:dcf77 |
| [`morse_tx`](../programs/morse_tx.pga) | 11 | Morse keyer, computed-jump element dispatch | sigrok:morse |

## Motion, PWM, measurement (8)

| program | words | what | checked by |
|---|---|---|---|
| [`pwm_out`](../programs/pwm_out.pga) | 11 | PWM generator, live duty updates | sigrok:pwm |
| [`pwm_capture`](../programs/pwm_capture.pga) | 14 | Pulse/PWM capture, 2-cycle resolution | model (known PWM stimulus) |
| [`servo_pwm`](../programs/servo_pwm.pga) | 11 | Servo PWM, 20.000 ms frame | sigrok:pwm + exact widths |
| [`ppm_tx`](../programs/ppm_tx.pga) | 12 | RC PPM frame generator, 22.5 ms frames | model (exact pulse positions) |
| [`stepper_stepdir`](../programs/stepper_stepdir.pga) | 6 | step/dir pulse train with a host-shaped ramp | sigrok:stepper_motor |
| [`quadrature_tx`](../programs/quadrature_tx.pga) | 40 | Quadrature encoder emulator | sigrok:graycode + quadrature_rx loopback |
| [`quadrature_rx`](../programs/quadrature_rx.pga) | 29 | 4x quadrature decoder (jump table) | model (independent quadrature stimulus) |
| [`edge_capture`](../programs/edge_capture.pga) | 10 | logic analyser: (state, timestamp) per edge | model (random edges) |

## Drawn at random, written blind (26)

None of these was planned for. A public random beacon drew them from published pools: rounds [1 and 2](../heldout/RESULTS.md), four each,
and [round 3](../heldout/round3/README.md), eighteen, whose authors saw the documentation and nothing else. They are shown as they were scored.

| program | words | what | checked by |
|---|---|---|---|
| [`sent_tx`](../heldout/sent_tx.pga) | 6 | SAE J2716 SENT, fast channel | model (J2716 decoder, CRC-4) |
| [`pdi_master`](../heldout/pdi_master.pga) | 38 | Atmel PDI, break, key, status read | sigrok:avr_pdi + target model |
| [`maple_tx`](../heldout/maple_tx.pga) | 77 | Sega Maple Bus | sigrok:maple_bus |
| [`iec_ctrl`](../heldout/iec_ctrl.pga) | 27 | Commodore IEC bus, ATN commands and EOI | sigrok:iec + listener model |
| [`swim_host`](../heldout/swim_host.pga) | 62 | STM8 SWIM | sigrok:swim + target model |
| [`dsi_tx`](../heldout/dsi_tx.pga) | 10 | Tridonic DSI ballast control | sigrok:dsi |
| [`gpib_talker`](../heldout/gpib_talker.pga) | 9 | IEEE-488 GPIB talker and controller | sigrok:ieee488 + listener model |
| [`sdi12_tx`](../heldout/sdi12_tx.pga) | 14 | SDI-12 data recorder | model (SDI-12 decoder) |
| [`ssi_master`](../heldout/round3/ssi_master.pga) | 11 | SSI absolute encoder | encoder model: latches on the first falling edge, 300 ns data delay; every clock half timed |
| [`iso7816_reader`](../heldout/round3/iso7816_reader.pga) | 55 | ISO 7816-3 smart card | card model: refuses a character twice, answers with good and bad parity; every edge within 0.2 etu |
| [`centronics_host`](../heldout/round3/centronics_host.pga) | 15 | IEEE 1284 Centronics | printer model with Busy and nAck; setup, strobe and hold times |
| [`hdq_host`](../heldout/round3/hdq_host.pga) | 56 | TI HDQ battery gauge | gauge model that answers from its registers; break, slot and sampling times |
| [`psi5_sensor`](../heldout/round3/psi5_sensor.pga) | 14 | PSI5 sensor | Manchester decoder with parity, bit grid and gap |
| [`oregon_v21`](../heldout/round3/oregon_v21.pga) | 36 | Oregon Scientific v2.1 | sigrok `ook_oregon` (sensor, temperature, checksum); edge grid |
| [`mcs48_bus`](../heldout/round3/mcs48_bus.pga) | 15 | Intel MCS-48 bus | ROM model with float times, bus contention check; sigrok `mcs48` |
| [`st7735_host`](../heldout/round3/st7735_host.pga) | 17 | Sitronix ST7735 | sigrok `st7735`; setup and hold of data, D/C and CS |
| [`ltc_generator`](../heldout/round3/ltc_generator.pga) | 20 | SMPTE 12M time code | biphase-mark decoder, three frames without a seam |
| [`em4305_writer`](../heldout/round3/em4305_writer.pga) | 15 | EM4305 RFID | sigrok `em4305`; field gaps and bit times |
| [`biss_master`](../heldout/round3/biss_master.pga) | 49 | BiSS-C encoder | encoder model with acknowledge delay, CRC-6 and an error frame |
| [`j1850_pwm_tx`](../heldout/round3/j1850_pwm_tx.pga) | 23 | SAE J1850 PWM | decoder on both bus wires, CRC-8, symbol limits |
| [`adns5020_host`](../heldout/round3/adns5020_host.pga) | 22 | Avago ADNS-5020 | sensor model that drives SDIO, contention check; sigrok `adns5020` |
| [`dcc_station`](../heldout/round3/dcc_station.pga) | 27 | NMRA DCC | half-bit decoder with the limits of S-9.1, preamble, XOR byte, complement |
| [`adb_host`](../heldout/round3/adb_host.pga) | 34 | Apple Desktop Bus | device model: answers, stays silent, asks for service; cell times |
| [`flexray_tx`](../heldout/round3/flexray_tx.pga) | 31 | FlexRay static frame | sigrok `flexray` (header CRC-11 and frame CRC-24); TxEN# framing, bit grid |
| [`bidir_dshot`](../heldout/round3/bidir_dshot.pga) | 52 | Bidirectional DShot600 | ESC model: decodes the frame, replies in GCR at 5/4 of the rate, slow, fast and not at all |
| [`x2444_master`](../heldout/round3/x2444_master.pga) | 28 | Xicor X2444 NOVRAM | memory model with write enable; sigrok `x2444m` |
