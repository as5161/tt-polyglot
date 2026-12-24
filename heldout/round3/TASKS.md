# Round 3 task sheets

One program per protocol, `<name>.pga`, loaded into core 0 of the chip at 60 MHz.
A host word is 16 bits, given in the order pushed. Pins not named are not yours.
Times are at the pins. Nominal values are what to aim for; the ranges are what
the other side accepts. Words may already be queued when the program starts, and
the next transfer may be queued while one is running.

Every program states its timing in `.timing` contracts that pass
`pgasm --check-timing --require-pass --require-contract`.

## ssi_master: SSI absolute encoder
`uo0` CLK (idle high), `ui0` DATA. Any host word starts one read of a 13-bit position.
* CLK: 14 low pulses at 500 kHz, each half 1 us (0.9 to 1.1).
* The encoder latches its position on the first falling edge. After each rising
  edge it puts out the next bit, most significant first, within 300 ns. Sample a bit before
  the next rising edge. The 14th rising edge ends the transfer.
* CLK then stays high for at least 25 us before the next read.
* RX: one word, the 13 bits right-justified (Gray code, as received).

## iso7816_reader: smart card, T = 0 characters
`uio0` I/O, open drain with a pull-up. 1 etu = 99.2 us (5952 clocks); the card clock is
not part of the task. A character: start bit (low), 8 data bits least significant first, even parity
(high = 1), then the line is released. Every edge within 0.2 etu of its place, counted from the start edge.
* Host word with bit 8 = 0: send bits 7:0. Look at I/O at 11 etu (10.8 to 11.2) after the
  start edge. If it is low the card has refused the character: send it again, starting 2 to 6 etu
  after that moment, as often as needed. Otherwise RX gets the number of
  times the character was sent. The next character starts at least 12 etu after the last one started.
* Host word with bit 8 = 1: receive one character from the card (it starts when it likes). If the parity is
  wrong, pull I/O low from 10.5 etu (10.3 to 10.7) after its start edge for 1 to 2 etu, and wait
  for the repeat. RX gets the first good byte.

## centronics_host: IEEE 1284 compatibility mode
`uio0` to `uio7` D0 to D7, `uo0` nStrobe (idle high), `ui0` Busy, `ui1` nAck. Host word: one byte.
* Data valid at least 1 us before nStrobe falls and until at least 1 us after it rises;
  nStrobe low for 1 to 5 us.
* The printer raises Busy up to 400 ns after nStrobe falls, keeps it high for as long as it needs, and
  pulses nAck low for about 5 us around the end of Busy. Start a byte only while Busy is
  low and nAck is high, and not before the byte in progress has been acknowledged.

## hdq_host: TI HDQ battery gauge, read
`uio0`, open drain with a pull-up. Host word: a register address (7 bits).
* Break: low for 190 us or more (up to 400), then high for at least 40 us (up to 100).
* Command: address bits 0 to 6, least significant first, then a 0 (read). A bit starts with a falling
  edge every 190 us or more (up to 300): low for 32 to 50 us is a 1, for 86 to 145 us a 0.
* The gauge starts its answer 190 to 950 us after the falling edge of the last command bit: 8 bits, least
  significant first, 190 to 250 us apart, low for 32 to 50 us for a 1 and 80 to 145 us for a 0.
* RX: the byte. Leave at least 200 us before the next break.

## psi5_sensor: PSI5 sensor frame
`uo0`, idle low. Host word: 10 data bits. 125 kbit/s, 8 us a bit (1 %), Manchester: a 0 rises in the
middle of the bit, a 1 falls.
* Frame: two start bits 0 0, the 10 data bits least significant first, one parity bit that makes the
  number of ones in data and parity even. The line returns to low for at least 8.4 us between frames.

## oregon_v21: Oregon Scientific v2.1 sensor
`uo0` = carrier on. Raw bits last 976.6 us (1 %), Manchester: a raw 1 is on then off, a raw 0 off then on.
Every data bit is sent as two raw bits: first its inverse, then the bit itself.
* Host: number of nibbles - 1, then the nibbles, four in a word, the first in bits 3:0; nibbles
  go out least significant bit first.
* The program adds the preamble, 16 data bits of 1, and the sync nibble 0xA in front. After the last
  nibble the carrier stays off for at least 10 ms.

## mcs48_bus: Intel MCS-48 external program memory fetch
`uio0` to `uio7` DB0 to DB7, `uo0` ALE (idle low), `uo1` nPSEN (idle high), `uo2` to `uo5` A8 to A11.
Host word: a 12-bit address. RX: the byte read.
* Address bits 7:0 on DB and 11:8 on A8 to A11, valid at least 150 ns before ALE falls and 100 ns after it;
  ALE high for at least 400 ns. A8 to A11 stay valid until nPSEN rises.
* Then release DB, and only then take nPSEN low, for 700 ns to 5 us. The memory drives DB
  within 500 ns of the falling edge and lets go within 200 ns of the rising edge. Do not
  drive DB while the memory may.

## st7735_host: display serial interface
`uo0` SCK (idle low), `uo1` SDA, `uo2` D/C, `uo3` CS# (idle high).
Host word: bits 7:0 the byte, bit 8 D/C (0 command, 1 data), bit 9 = 1 for the last byte of a transaction.
* Most significant bit first, sampled on the rising edge of SCK; 5 to 15 MHz while a byte is
  being sent. SDA and D/C are stable for 15 ns before to 15 ns after every rising edge, and D/C
  for the whole byte.
* CS# falls at least 30 ns before the first rising edge, stays low between the bytes of a
  transaction, rises at least 15 ns after the last falling edge of SCK, and is high for at
  least 60 ns between transactions.

## ltc_generator: SMPTE 12M linear time code, 25 frames/s
`uo0`. 80 bits a frame, 500 us a bit (1 %), biphase mark: the level changes at the start of
every bit and again in the middle of a 1.
* Host: bits 0 to 63 of a frame as four words, first bit in bit 0. The program adds bits 64 to 79, the sync
  word 0011 1111 1111 1101 in the order sent.
* Frames follow each other without a gap while words are queued.

## em4305_writer: 125 kHz RFID reader, forward link
`uo0` = field on (idle on). Tc = 8 us. Host: number of bits - 1, then the bits, 16 in a word, first bit in bit 0.
* A command starts with the field off for 55 Tc, then on for 18 Tc.
* A 1: the field stays on for 32 Tc. A 0: off for 23 Tc, then on for 18 Tc. Then
  the next bit. After the last bit the field stays on for at least 400 Tc.
* All times within 1 Tc.

## biss_master: BiSS-C encoder read
`uo0` MA (idle high), `ui0` SLO. Any host word starts one read. MA runs at 1 MHz (0.9 to 1.1), both halves 400 ns or more.
* The encoder changes SLO up to 300 ns after a rising edge of MA. SLO is high when idle, goes low a few clocks
  after MA starts, and stays low for as long as the encoder needs (up to 30 clocks). Then come
  the start bit 1, a 0, and 26 bits: 18 bits position most significant first, two flags, and a
  6-bit CRC over position and flags, polynomial x^6 + x + 1, start value 0, most significant bit first, sent
  inverted.
* After the last bit MA stays high for at least 20 us.
* RX: three words: the first 16 of the 26 bits, the other 10 right-justified, and 1 if
  the CRC is right, else 0.

## j1850_pwm_tx: SAE J1850 PWM, 41.6 kbit/s
`uo0` BUS+ (1 = active), `uo1` BUS- (0 = active, always the inverse).
Host: number of bytes - 1 (up to 11 bytes), then one byte a word.
* Start of frame: active 32 us, passive 16 us. A bit is 24 us, most significant bit of a byte first: a 1 is active for
  8 us, a 0 for 16 us, then passive. All times within 1 us.
* The program adds the CRC byte: polynomial 0x1D, start value 0xFF, over all bytes, sent inverted.
* Then passive for at least 96 us.

## adns5020_host: 3-wire optical sensor port
`uo0` SCLK (idle high), `uio0` SDIO, `uo1` NCS (idle high). SCLK 400 kHz to 1 MHz, both halves 400 ns or more.
* Host word: bit 15 = 1 write, 0 read; bits 14:8 register; bits 7:0 data for a write. The first byte
  on the wire is bits 15:8, most significant first; SDIO changes after a falling edge and is sampled on the
  rising edge.
* Write: the data byte follows. Read: release SDIO after the 8th rising edge (hold the bit for 200 ns, be off
  the line within 2 us), keep SCLK high for at least 4 us, then clock 8 bits in; the sensor
  puts a bit out within 200 ns after each falling edge. RX: the byte.
* NCS falls at least 200 ns before the first falling edge, rises at least 200 ns after the last
  rising edge, and stays high for at least 1 us.

## dcc_station: NMRA DCC
`uo0` and `uo1` = its inverse. A bit is two equal halves, high then low on `uo0`: 58 us each for a 1 (55 to 61), 100 us each
for a 0 (95 to 116).
* Host word: address << 8 | instruction. Packet: at least 14 ones, 0, address, 0, instruction, 0, error byte, 1.
  Bytes most significant bit first; the error byte is address XOR instruction, computed on the chip.
* Between packets the line carries ones, without a break or a shortened bit.

## adb_host: Apple Desktop Bus, Talk
`uio0`, open drain with a pull-up. Host word: the command byte.
* Attention: low 800 us (776 to 824). Sync: high 70 us (60 to 75). Then the command, most significant bit
  first, and a stop bit 0. A bit starts with a falling edge every 100 us: low 35 us for a 1, 65 us for a 0 (all within 5 us).
* The device may answer: it starts 140 to 260 us after the stop bit has been released, sends a start
  bit 1, 16 data bits most significant first and a stop bit 0, in the same coding with cells of 90 to 110 us.
* RX: the 16 bits, then the word 1; or only the word 0 if no device has answered 300 to 1000 us after the stop bit.
* Leave the bus high for at least 200 us before the next attention.

## flexray_tx: FlexRay static frame, 2.5 Mbit/s
`uo0` TxD (idle high), `uo1` TxEN# (low while sending, idle high). 400 ns a bit (24 clocks, exact).
Host: number of bytes - 1, then the bytes, two in a word, the first in the high half. The host computes both CRCs.
* TxEN# falls, then TxD: 5 bits low, 1 bit high, then for every byte a 1, a 0 and the 8 bits most significant first, then
  0, 1. TxEN# rises at the end of that last bit (within one bit). TxD stays high.
* TxEN# is high for at least 11 bits between frames.

## bidir_dshot: DShot600 with telemetry on the same wire
`uio0`, idle high (pull-up). Host word: the 16-bit frame, most significant bit first.
* A bit is 100 clocks (1.667 us): low for 75 clocks for a 1 and 37 or 38 for a 0 (all within 3), then high. Drive the
  line high from the program's start.
* Release the line 0 to 2 us after the end of the last bit. The ESC answers 25 to 35 us after the last bit: 21 bits
  of 80 clocks (1.5 %), the first one low.
* RX: the 21 levels in the middle of each bit, the first 16 in one word (first level in
  bit 15), the other 5 right-justified in the next. If the line has not fallen after 60 to 120 us,
  RX gets the single word 0xFFFF.
* Take the line back only when it has been high for at least 5 us.

## x2444_master: Xicor X2444 NOVRAM
`uo0` CE (active high, idle low), `uo1` SK (idle low), `uo2` DI, `ui0` DO. SK at 1 MHz or slower (at least 100 kHz), both halves 400 ns or more.
* Host word: bits 7:0 the instruction, sent most significant bit first; bit 8 = 1: the next host word is
  data and follows it, most significant bit first; bit 9 = 1: 16 data bits are read back after it.
* DI is sampled on the rising edge of SK, stable 400 ns before and after. In a read the first data bit appears on DO within 375 ns
  after the falling edge of the 8th clock and the others within 375 ns after the rising edges
  that follow (the 9th rising edge brings the second bit). Every bit must be sampled before or at the rising edge that replaces it. RX: the 16 bits.
* One clock per bit and no more: 8 or 24. CE is high from at least 400 ns before the first rising edge until at least 400 ns after the last
  falling edge, and low for at least 1 us between instructions.
