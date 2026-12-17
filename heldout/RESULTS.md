# Held-out round: results

**The draw.** The pool and the rule (`POOL.md`, `draw.py`) were committed on
branch `v3.4-verify` as `402375a` at 2026-12-14 19:12:19 UTC. The first drand
mainnet round at least 15 minutes later is **6728181** (19:27:30 UTC):

```
randomness 0b79b8ecd4e59dd357cd0af6565e7811e7709aec9c0cfabc06a26a6918fd00d8
signature  a2920f949264522d2f007a2c6bb1db91f10e898aedf8b5621b24e53497891f758eaf1e3f903a078b094f059daaa082e2012fcdbb6fb3aeb53dd05675c62b4160a957126102a96282df4fe35b95b988c48c55776d32f26769a60d989ee4233ad9
```

(`sha256(signature) == randomness`, as for every chained mainnet round;
`https://api.drand.sh/public/6728181`.) `python3 heldout/draw.py 6728181 0b79b8...00d8`
prints **[12, 1, 2, 7]**:

| # | drawn protocol | program | words | judge | negative control | result |
|---|---|---|---|---|---|---|
| 12 | SAE J2716 SENT transmitter | `sent_tx.pga` | 6 | independent decoder from J2716 (tick grid, sync 56, nibbles 12..27, low time >= 4 ticks, CRC-4 bitwise and by the standard's table) | a frame with a wrong CRC nibble is rejected | **PASS** |
| 1 | Atmel/Microchip PDI master (BREAK, STCS, KEY, LDCS with the reply) | `pdi_master.pga` | 38 | sigrok `avr_pdi` + an XMEGA PDI device model that answers LDCS after its guard time | odd parity: the device model and sigrok both flag it | **PASS** |
| 2 | Sega Maple Bus host transmitter | `maple_tx.pga` | 77 | sigrok `maple_bus` (start/end patterns, size, AP addresses, command, data, checksum) | a wrong checksum is flagged | **PASS** |
| 7 | Commodore IEC bus controller (ATN commands, data with EOI handshake) | `iec_ctrl.pga` | 27 | sigrok `iec` + a 1541-style listener model (ready-for-data, EOI acknowledge, frame handshake) | inverted data bits are caught | **PASS** |

`python3 heldout/run.py` runs all four on the cycle-accurate model with the
same bench as `programs/` (CI: `protocols.yaml`). Every program states its
timing in `.timing` contracts, all PASS under `--require-pass`.

**4 of 4 fit**, on the frozen hardware, with no change to the RTL, the
assembler or the model. What each needed:

* **SENT** is a pulse engine: the host pushes each pulse's length and the chip
  times it to the 3 us tick (low 5 ticks, then high); the value is pulled
  while the pulse is high, so a frame streams from the FIFO with no gap. The
  CRC-4 nibble is computed by the host; the chip's CRC unit could do it (4-bit
  polynomial in the top of the 16-bit register) but that was not needed.
* **PDI** reuses the CRC unit as a parity generator (polynomial 1, as
  `ps2_host` and `mil1553_bc` do), keeps PDI_CLK running in every state, and
  turns the line around for LDCS: release DATA, wait for the start bit on a
  rising edge, sample 9 bits, drive again.
* **Maple Bus** needs no special hardware: each bit is a two-way branch to a
  pair of `set pins` that only ever lets a line fall when it is the clock,
  which is the whole trick of the protocol.
* **IEC** is open collector on three lines (`.opendrain`), with ATN on a
  side-set pin written only by the instructions that change it, and `wait`
  on DATA for every handshake, including the EOI timeout.

**Findings.** The round found no bug in the chip, the assembler or the model.
It found two bugs in sigrok's `avr_pdi` decoder (libsigrokdecode as in
Ubuntu 24.04): it compares a bit with the string `'0'`, so any BREAK longer
than one frame crashes it, and a BREAK outside an instruction annotates a
command with no start sample, which crashes it too. `run.py` judges PDI with a
temporary copy with those two lines fixed (`fixed_avr_pdi()`; the copy is not
committed: GPL). Limits, stated: SENT is the fast channel only (no slow
channel messages, the pause pulse length is the host's choice); the PDI
master only reads one byte per LDCS/LD (REPEAT reads are a loop on the host);
the Maple Bus program transmits only; the IEC program is a controller and
talker, not a listener. All four are simulation results: none has run on the
FPGA or on silicon yet.

# Held-out round 2: results

**The draw.** The 24-protocol pool (`POOL2.md`) and `draw.py --pool` were
committed on main as `755b284` at 2026-12-17 07:26:06 UTC. The first drand
mainnet round at least 15 minutes later is **6735409** (07:41:30 UTC):

```
randomness 3ef2eb553ee33043014099b471d4d535dfe04f3c9fc5181c84af00243fc2cffd
signature  97e23ae72277ff2ad8bfecc1b23ea2c61a1107484a629c8bed76b1955b4d5c887fbe2a6b820abcf47a004ca9f797c07e140df604ea2b3c51de3cd60fd09ba9dfa72e43338fe0e4633f1e2701d7e24a3c92a6e343375542ee5d17e1386781b2c2
```

(`sha256(signature) == randomness`; `https://drand.cloudflare.com/public/6735409`.)
`python3 heldout/draw.py 6735409 3ef2eb...cffd --pool 24` prints **[0, 3, 12, 9]**:

| # | drawn protocol | program | words | judge | negative control | result |
|---|---|---|---|---|---|---|
| 0 | STM8 SWIM host: entry sequence, WOTF, ROTF with the target's data frames | `swim_host.pga` | 62 | sigrok `swim` + an STM8 SWIM target model written from ST UM0470 (sync frame, per-frame ACK/NACK by parity, ROTF/WOTF on a memory) | odd parity: the target NACKs and sigrok shows `nack` | **PASS** |
| 3 | DSI lighting controller transmitter | `dsi_tx.pga` | 10 | sigrok `dsi` + a check written from the Tridonic DSI v2.0 specification (start bit, Manchester pairs, 4 stop bits, pause > 5 ms) | the other Manchester convention: both judges read the wrong levels | **PASS** |
| 12 | IEEE-488 / GPIB talker and controller (UNL, LAD, TAD, data with EOI, UNT) | `gpib_talker.pga` | 9 | sigrok `ieee488` + an IEEE 488.1 acceptor-handshake listener model that logs every source handshake violation | DAV released without waiting for NDAC: the listener flags it | **PASS** |
| 9 | SDI-12 data recorder: break, marking, `?!`, `0I!`, `0M!` | `sdi12_tx.pga` | 14 | independent decoder written from SDI-12 v1.4 (negative logic, 1200 baud 7E1, break >= 12 ms, marking >= 8.33 ms) | odd parity is flagged | **PASS** |

`python3 heldout/run.py` runs all eight held-out protocols (both rounds) on the
cycle-accurate model (CI: `protocols.yaml`); every round-2 program states its
timing in `.timing` contracts, all PASS under `--require-pass`.

**4 of 4 fit** on the frozen hardware, with no change to the RTL, the
assembler or the model. Round 1 and round 2 together: **8 of 8**.

* **SWIM** runs at one SWIM clock per tick (fractional divider 7.5, 125 ns):
  each bit is `set pins, 0` / `out pins, 1` / `set pins, 1` for 2 + 18 + 2
  clocks, the parity bit comes from the CRC unit (polynomial 1), and the host
  turns the line around for the target's ACK and data frames with `wait`.
  The entry sequence (500 us low, 4 cycles at 1 kHz, 4 at 2 kHz) is
  delay loops on the same program.
* **DSI** uses the line-coding unit in Manchester mode: each information bit
  is two transmission bits of 833.3 us, the start bit one uncoded
  transmission bit.
* **GPIB** puts DIO1-8, EOI and ATN on one 10-bit `OUT` (uio0-7, uo0-1, all
  active low through `mov pins, !osr`), DAV on a side-set pin, and the three-wire
  handshake is two `wait`s on NRFD and NDAC.
* **SDI-12** is a 7E1 UART with inverted data (`mov pins, !y` per bit), the
  parity bit from the CRC unit, and the break and marking as delay loops
  selected by a flag in the pushed word.

**Notes.** The pool's "1200 bit/s" for DSI is the transmission-bit rate; the
information rate is 600 bit/s. Two harness changes were needed, both in the
bench (`tools/polyglot/bench.py`), not in the chip, the assembler or the model:
GPIB has 13 signals, so a recording may now hold up to 16 channels; sigrok's
`swim` decoder reads the sample rate when it starts, so `decode(...,
srzip=True)` hands sigrok a session file that carries it (with raw binary
input the decoder fails before decoding). All four are simulation results.
