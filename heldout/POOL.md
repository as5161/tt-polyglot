# Held-out protocol pool (sealed before the draw)

Polyglot's RTL is frozen (tapeout netlist main `147061b`). To test the claim
that the chip can speak protocols it was not built around, four protocols are
drawn at random from the pool below **after** this file is public, and each is
then written as a program, checked, and added to `heldout/`. None of the 16 is
in `programs/` today, none was written or prototyped before the draw, and the
hardware does not change.

| # | protocol | role on the chip | judged by |
|---|---|---|---|
| 0 | STM8 SWIM (single-wire debug), entry sequence + ROTF/WOTF frames | master | sigrok `swim` |
| 1 | Atmel/Microchip PDI (XMEGA programming), idle/break + LDCS/STCS | master | sigrok `avr_pdi` |
| 2 | Sega Dreamcast Maple Bus, one frame with checksum | host transmitter | sigrok `maple_bus` |
| 3 | EM4100 125 kHz RFID tag, 64-bit Manchester frame (header, row/column parity) | tag emulation (modulator output) | sigrok `em4100` |
| 4 | Miller (delay) encoding transmitter | transmitter | sigrok `miller` |
| 5 | DSI lighting (Digital Serial Interface, 1200 bit/s Manchester, 8-bit frames) | controller transmitter | sigrok `dsi` |
| 6 | SSI absolute encoder (clock bursts, Gray-coded position) | master (reads a model encoder) | sigrok `ssi32` + Gray decode |
| 7 | Commodore IEC serial bus, ATN + LISTEN + one byte with EOI handshake | controller | sigrok `iec` |
| 8 | Oregon Scientific v2.1 433 MHz weather sensor packet (doubled Manchester) | transmitter | sigrok `ook_oregon` |
| 9 | AC'97 link, codec register write in one 256-bit frame (SYNC, slot 0/1/2) | controller (BIT_CLK input) | sigrok `ac97` |
| 10 | Xicor X2444 serial NOVRAM, read and write commands | master | sigrok `x2444m` |
| 11 | NMRA DCC (model railway), speed packet with preamble and XOR check | command station | independent decoder from S-9.1 |
| 12 | SAE J2716 SENT, fast channel frame with sync, status, 6 nibbles, CRC-4 | transmitter | independent decoder from J2716 |
| 13 | SDI-12, break + marking + address query at 1200 baud 7E1 (inverted logic) | data recorder | independent decoder from SDI-12 v1.4 |
| 14 | Nintendo 64 / GameCube Joybus, console poll command + controller reply | console | independent decoder (1 us / 3 us bit cells) |
| 15 | TI HDQ (battery fuel gauge single wire), register read | host | independent decoder from the bq27xxx datasheet |

## The draw

* **Randomness:** the drand mainnet beacon (`default` chain, chain hash
  `8990e7a9aaed2ffed73dbd7092123d6f289930540d7651336225dc172e51b2ce`, a round
  every 30 s), round **R** = the first round whose time is at least 15 minutes
  after the GitHub commit that adds this file to the repository.
* **Selection:** `seed` = the round's `randomness` (64 hex digits). For
  k = 0, 1, 2, ... compute `int(sha256((seed + str(k)).encode()).hexdigest(), 16) % 16`
  and keep each new index until four distinct protocols are drawn
  (`heldout/draw.py` does exactly this; it is in this commit too).
* **Rules after the draw:** each drawn protocol gets a program in `heldout/`,
  written from its public specification; no RTL or assembler change is allowed
  (a bug found in a tool is fixed and reported, as a finding). Each program is
  run on the cycle-accurate model with the same bench as `programs/` and judged
  as the table says, including a negative control (a corrupted frame the judge
  must reject). The result, good or bad, goes in `heldout/RESULTS.md` with the
  round number, its randomness and the draw output.
