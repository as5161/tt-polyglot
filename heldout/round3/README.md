# Held-out round 3

The pool and the rules: [POOL3.md](../POOL3.md). The task sheets: [TASKS.md](TASKS.md).

**The draw.** `POOL3.md` was committed on branch `v3.5` as `36064a7` at 2026-12-24 01:25:31 UTC.
The first drand mainnet round at least 15 minutes later is **6754848** (01:41:00 UTC):

```
randomness b00ce75fcbb17d261efc5909a32b0e05b082a06659d0bcb7b6a898ec66a0a1fa
signature  b0df4b54dff26fea1e885d36256704f2f9ea11ddf50ff790754052f2f3c9b158af06034cc80e94a899cc0a308f0b67cd044593788f89d320691bc6b9a14af042cbd948d28e1e466dde103dfb26e592dfb18681bc1bbc045f54b7ac9f0bf70ec8
```

(`sha256(signature) == randomness`.) `python3 heldout/draw.py 6754848 b00ce7...a1fa --pool 36 --draw 18` prints
**[2, 30, 18, 8, 16, 3, 21, 23, 32, 22, 15, 33, 12, 6, 34, 10, 35, 5]**.

## Result: 18 of 18 on the first run

Every program passed its judge the first time it was run on the chip's RTL, through the pins and the SPI
port. None was changed afterwards: these are the files as they were scored.

| # | protocol | program | words | contracts | read by | first run |
|---|---|---|---|---|---|---|
| 2 | SSI absolute encoder | [`ssi_master`](ssi_master.pga) | 11 | 7 | encoder model: latches on the first falling edge, 300 ns data delay; every clock half timed | **PASS** |
| 30 | ISO 7816-3 smart card | [`iso7816_reader`](iso7816_reader.pga) | 55 | 14 | card model: refuses a character twice, answers with good and bad parity; every edge within 0.2 etu | **PASS** |
| 18 | IEEE 1284 Centronics | [`centronics_host`](centronics_host.pga) | 15 | 4 | printer model with Busy and nAck; setup, strobe and hold times | **PASS** |
| 8 | TI HDQ battery gauge | [`hdq_host`](hdq_host.pga) | 56 | 9 | gauge model that answers from its registers; break, slot and sampling times | **PASS** |
| 16 | PSI5 sensor | [`psi5_sensor`](psi5_sensor.pga) | 14 | 6 | Manchester decoder with parity, bit grid and gap | **PASS** |
| 3 | Oregon Scientific v2.1 | [`oregon_v21`](oregon_v21.pga) | 36 | 14 | sigrok `ook_oregon` (sensor, temperature, checksum); edge grid | **PASS** |
| 21 | Intel MCS-48 bus | [`mcs48_bus`](mcs48_bus.pga) | 15 | 10 | ROM model with float times, bus contention check; sigrok `mcs48` | **PASS** |
| 23 | Sitronix ST7735 | [`st7735_host`](st7735_host.pga) | 17 | 11 | sigrok `st7735`; setup and hold of data, D/C and CS | **PASS** |
| 32 | SMPTE 12M time code | [`ltc_generator`](ltc_generator.pga) | 20 | 4 | biphase-mark decoder, three frames without a seam | **PASS** |
| 22 | EM4305 RFID | [`em4305_writer`](em4305_writer.pga) | 15 | 7 | sigrok `em4305`; field gaps and bit times | **PASS** |
| 15 | BiSS-C encoder | [`biss_master`](biss_master.pga) | 49 | 16 | encoder model with acknowledge delay, CRC-6 and an error frame | **PASS** |
| 33 | SAE J1850 PWM | [`j1850_pwm_tx`](j1850_pwm_tx.pga) | 23 | 9 | decoder on both bus wires, CRC-8, symbol limits | **PASS** |
| 12 | Avago ADNS-5020 | [`adns5020_host`](adns5020_host.pga) | 22 | 11 | sensor model that drives SDIO, contention check; sigrok `adns5020` | **PASS** |
| 6 | NMRA DCC | [`dcc_station`](dcc_station.pga) | 27 | 9 | half-bit decoder with the limits of S-9.1, preamble, XOR byte, complement | **PASS** |
| 34 | Apple Desktop Bus | [`adb_host`](adb_host.pga) | 34 | 9 | device model: answers, stays silent, asks for service; cell times | **PASS** |
| 10 | FlexRay static frame | [`flexray_tx`](flexray_tx.pga) | 31 | 10 | sigrok `flexray` (header CRC-11 and frame CRC-24); TxEN# framing, bit grid | **PASS** |
| 35 | Bidirectional DShot600 | [`bidir_dshot`](bidir_dshot.pga) | 52 | 9 | ESC model: decodes the frame, replies in GCR at 5/4 of the rate, slow, fast and not at all | **PASS** |
| 5 | Xicor X2444 NOVRAM | [`x2444_master`](x2444_master.pga) | 28 | 6 | memory model with write enable; sigrok `x2444m` | **PASS** |

Together 520 words and 165 timing contracts, all of them also proved on the RTL in all four cores
(`tools/prove/prove.py`). The programs run on the tapeout netlist in CI with the rest of the library.

```sh
test/rtl/build.sh build/rtl
python3 heldout/round3/run.py build/rtl             # the judges on the RTL
```

or open one in the [playground](https://as5161.github.io/tt-polyglot/#p/flexray_tx).

**How it was run.** Six authors (Claude agents started for this, each with an empty memory) got three task sheets each, and a copy of
`docs/`, `tools/` and `programs/`. They had the assembler, the timing checker and the Python model, and wrote
their own device models from the sheets. They did not have the RTL, the test suite, this folder, the judges or each other's
work. Each handed in once, in 23 to 42 minutes.

**What it found.** No fault in the chip, the assembler, the model or the prover. The authors were also asked
where the documentation had been wrong, unclear or silent, and it was: the bench feeds inputs without the chip's two
synchroniser clocks and nobody had said so; outputs are low until the first instruction, which starts an active-low
strobe; five assembler directives were missing from the ISA page. Every one of the points is worked
into [`docs/programming.md`](../../docs/programming.md), [`docs/isa.md`](../../docs/isa.md) and
[`docs/timing.md`](../../docs/timing.md).

**Limits.** The judges are ours, or sigrok's; no device of these protocols has been connected. The authors are
language models that know most of these protocols from their training, as a human engineer would from a datasheet.

## The seal

**The judges**, written before any program and sealed here before the authors started:

```
bf860f91bdd14a1b859173ec28db7b8f5826165f3ab6537afb14a161dcff4899  judges.py
33090a4d458179650332d176da69e9d49b4dc6b293c5a508fd5332b6013ac52f  devices.py
```

Each accepts a reference implementation written in Python and rejects three to five broken copies of
it (`reference.py`), 70 in all.
