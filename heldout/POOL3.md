# Held-out round 3: 18 protocols, authors who see only the documentation

Rounds [1](POOL.md) and [2](POOL2.md) asked whether the frozen chip can do a
protocol nobody prepared. This one also asks whether somebody else can teach it
one from the documentation alone. This file is public before the draw.

**Frozen:** the RTL and the assembler. Nothing in the pool is in `programs/` or was
drawn before, and none of it was written or prototyped before the draw.

**The draw:** 18 of the 36 entries, from the drand mainnet beacon (`default`
chain): the first round at least 15 minutes after the GitHub commit that adds
this file, `python3 heldout/draw.py <round> <randomness> --pool 36 --draw 18`.

**The judges come first.** For each drawn entry a task sheet (pins, what the
host pushes and what it must get back) and a judge are written before any
program. A judge is a sigrok decoder, an independent decoder, a device model that
answers on the pins, or several of these. Each must accept a reference waveform
and reject a broken one. The task sheets and the SHA-256 of the judges are
committed before the authors start; the judges are published with the results.

**The authors** are AI agents (Claude), each with three entries. They get `docs/`,
`tools/`, `programs/` and the task sheets. They do not get `src/`, `test/`,
`heldout/`, the judges or each other's work.

**Scoring:** a submission is run once by its judge on the chip's RTL, programs
loaded and FIFOs served through the SPI port, as in `test/rtl`. That first result
is the score. A program that fails may be corrected with the judge's message in
hand; it is then listed as corrected, with what was wrong.

| # | protocol | role on the chip |
|---|---|---|
| 0 | EM4100 125 kHz RFID tag, 64-bit Manchester frame with row and column parity | tag |
| 1 | Miller (delay) encoding | transmitter |
| 2 | SSI absolute encoder, clock burst and Gray-coded position | master |
| 3 | Oregon Scientific v2.1 433 MHz weather sensor packet | sensor |
| 4 | AC'97 link, codec register write in a 256-bit frame | controller |
| 5 | Xicor X2444 serial NOVRAM, write and read | master |
| 6 | NMRA DCC model railway, speed packet | command station |
| 7 | Nintendo 64 / GameCube Joybus, poll command and reply | console |
| 8 | TI HDQ battery gauge, register read | host |
| 9 | Intel LPC bus, I/O write cycle | host |
| 10 | FlexRay static frame, header CRC-11 and frame CRC-24 | node transmitter |
| 11 | ATA5577 / T55xx 125 kHz RFID, write command with gap coding | reader |
| 12 | Avago ADNS-5020 3-wire serial, register write and read on one data line | host |
| 13 | AVR in-system programming, programming enable and signature read | programmer |
| 14 | KNX TP1, one telegram, active-0 pulses | device |
| 15 | BiSS-C absolute encoder read with CRC-6 | master |
| 16 | PSI5 sensor frame, Manchester 125 kbit/s with parity | sensor |
| 17 | Microchip PIC ICSP, load data and read data | programmer |
| 18 | IEEE 1284 compatibility mode (Centronics), nStrobe / Busy / nAck | host |
| 19 | Titan Micro TM1638, display write and key scan read on one data line | master |
| 20 | Zilog Z80 bus, opcode fetch, memory read and memory write cycles | CPU |
| 21 | Intel MCS-48 bus, external program memory fetch with ALE and PSEN | CPU |
| 22 | EM4305 125 kHz RFID, write word command | reader |
| 23 | Sitronix ST7735 display serial interface, commands and pixel data with D/C | host |
| 24 | Siemens SDA2506 EEPROM, 3-wire read | master |
| 25 | SuperH AUD branch trace | target |
| 26 | Microchip UNI/O single-wire EEPROM, Manchester with SAK, read | master |
| 27 | Atmel SWI single-wire (ATSHA204A), wake, command and response | host |
| 28 | Microchip UPDI, break, synch, LDCS and STCS on one wire | programmer |
| 29 | Silicon Labs C2 debug, device ID read | programmer |
| 30 | ISO 7816-3 smart card, T = 0 character with parity error signal and repeat | reader |
| 31 | MIPI RFFE, register write and read with parity | master |
| 32 | SMPTE 12M linear time code, 80-bit biphase mark frame | generator |
| 33 | SAE J1850 PWM 41.6 kbit/s, differential frame with CRC | node transmitter |
| 34 | Apple Desktop Bus, Talk command and device reply | host |
| 35 | Bidirectional DShot, inverted frame and GCR telemetry reply | flight controller |
