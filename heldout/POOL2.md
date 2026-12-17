# Held-out round 2: protocol pool (sealed before the draw)

Same rules as [round 1](POOL.md): the RTL is frozen (tapeout netlist main
`147061b`, no RTL change since), four protocols are drawn at random from the
pool below **after** this file is public, and each is then written as a
program, checked and added to `heldout/`. None of the 24 is in `programs/` or
`heldout/` today, none was written or prototyped before the draw, and neither
the hardware nor the assembler changes. Entries 0-11 are the round-1 pool
entries that were not drawn; 12-23 are new.

| # | protocol | role on the chip | judged by |
|---|---|---|---|
| 0 | STM8 SWIM (single-wire debug), entry sequence + ROTF/WOTF frames | master | sigrok `swim` |
| 1 | EM4100 125 kHz RFID tag, 64-bit Manchester frame (header, row/column parity) | tag emulation (modulator output) | sigrok `em4100` |
| 2 | Miller (delay) encoding transmitter | transmitter | sigrok `miller` |
| 3 | DSI lighting (Digital Serial Interface, 1200 bit/s Manchester, 8-bit frames) | controller transmitter | sigrok `dsi` |
| 4 | SSI absolute encoder (clock bursts, Gray-coded position) | master (reads a model encoder) | sigrok `ssi32` + Gray decode |
| 5 | Oregon Scientific v2.1 433 MHz weather sensor packet (doubled Manchester) | transmitter | sigrok `ook_oregon` |
| 6 | AC'97 link, codec register write in one 256-bit frame (SYNC, slot 0/1/2) | controller (BIT_CLK input) | sigrok `ac97` |
| 7 | Xicor X2444 serial NOVRAM, read and write commands | master | sigrok `x2444m` |
| 8 | NMRA DCC (model railway), speed packet with preamble and XOR check | command station | independent decoder from S-9.1 |
| 9 | SDI-12, break + marking + address query at 1200 baud 7E1 (inverted logic) | data recorder | independent decoder from SDI-12 v1.4 |
| 10 | Nintendo 64 / GameCube Joybus, console poll command + controller reply | console | independent decoder (1 us / 3 us bit cells) |
| 11 | TI HDQ (battery fuel gauge single wire), register read | host | independent decoder from the bq27xxx datasheet |
| 12 | IEEE-488 / GPIB, talker sending bytes with the 3-wire DAV/NRFD/NDAC handshake | talker (handshakes with a model listener) | sigrok `ieee488` |
| 13 | Intel LPC bus, I/O write cycle (LFRAME#, LAD[3:0], LCLK driven by the chip) | host | sigrok `lpc` |
| 14 | FlexRay, one static frame at 2.5 Mbit/s (TSS/FSS/BSS, header CRC-11, frame CRC-24) | node transmitter | sigrok `flexray` |
| 15 | ATA5577 / T55xx 125 kHz RFID, a write command from the reader (gap coding) | reader | sigrok `t55xx` |
| 16 | Avago ADNS-5020 3-wire serial (shared SDIO), register read | host | sigrok `adns5020` |
| 17 | AVR ISP (SPI programming), programming enable + signature read | programmer (with a model target) | sigrok `avr_isp` |
| 18 | KNX TP1 (twisted pair), one telegram at 9600 bit/s, 8E1, active-0 pulses | device transmitter | independent decoder from the KNX spec |
| 19 | BiSS-C absolute encoder read (MA/SLO, start/CDS bits, CRC-6) | master (reads a model encoder) | independent decoder + encoder model |
| 20 | PSI5 sensor frame (Manchester, 125 kbit/s, 10-bit data, parity) | sensor transmitter | independent decoder from PSI5 v2.3 |
| 21 | Microchip PIC ICSP, load-data and read-data commands (6-bit command, 14-bit word) | programmer (with a model target) | independent decoder + target model |
| 22 | IEEE 1284 compatibility mode (Centronics), bytes with nStrobe / Busy / nAck | host (handshakes with a model printer) | independent decoder + printer model |
| 23 | Titan Micro TM1638, display write + key scan read on bidirectional DIO | master (with a model chip) | independent decoder + TM1638 model |

## The draw

* **Randomness:** the drand mainnet beacon (`default` chain, chain hash
  `8990e7a9aaed2ffed73dbd7092123d6f289930540d7651336225dc172e51b2ce`, a round
  every 30 s), round **R** = the first round whose time is at least 15 minutes
  after the GitHub commit that adds this file to the repository.
* **Selection:** `seed` = the round's `randomness` (64 hex digits). For
  k = 0, 1, 2, ... compute `int(sha256((seed + str(k)).encode()).hexdigest(), 16) % 24`
  and keep each new index until four distinct protocols are drawn
  (`python3 heldout/draw.py <round> <randomness> --pool 24`, in this commit).
* **Rules after the draw:** as in round 1. Each drawn protocol gets a program
  in `heldout/`, written from its public specification, with no RTL or
  assembler change (a tool bug found is fixed and reported as a finding), run on
  the cycle-accurate model with the same bench as `programs/` and judged as the
  table says, including a negative control the judge must reject. The result,
  good or bad, goes in `heldout/RESULTS.md`.
