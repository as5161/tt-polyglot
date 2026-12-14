# Polyglot — Competition Write-Up

**Polyglot** is a general-purpose, cycle-exact protocol emulator ASIC built for the Tiny Tapeout Jane Street Protocol Emulator competition (IHP 130 nm CMOS5L, 8×4 tiles). Rather than hardcoding fixed peripherals, Polyglot provides four programmable I/O cores backed by an IHP `256×32` SRAM instruction memory (1,024 instructions total), hardware CRC-16/32, and a Universal PHY Line Coding Unit—allowing the chip to emulate protocols that did not exist when it was taped out.

## 1. Architecture Highlights

* **4 Cycle-Exact Cores (`AW=8`):** Every instruction executes in exactly `1 + delay` ticks (`delay` 0..31) with a 16.8-bit fractional clock divider and optional edge-sync DPLL on `JMP_PIN`.
* **Protocol-Native Datapath:** Per-core `X`/`Y` registers, 16-bit shift registers with autopush/autopull, joinable 4+4 / 8-deep TX/RX FIFOs, side-set on up to 3 pins in parallel with any instruction, open-drain drive, and 8 inter-core synchronization flags.
* **Hardware Line Coding & Framing:** Built-in NRZ, NRZI, Manchester, and BMC encoding/decoding, programmable bit-stuffing/unstuffing, differential drive, and a programmable 16/32-bit serial CRC engine.
* **Host Debug & Loopback:** SPI Mode 0 host interface (`ID = 0x504702` at `0xA5`) supporting single-step, instruction injection, register/CRC read-back, and internal `uio[7:0]` core-to-core loopback (`LOOP`, `0xA7`).

## 2. Silicon Sign-Off

* **Target Clock:** 60 MHz (all 100 example programs ship with 60 MHz `clkdiv` values).
* **Signed-Off Frequency:** **75.4 MHz** at the slow corner (1.08 V / 125 °C; worst routed path 13.255 ns, leaving **3.41 ns** setup margin at 60 MHz).

## 3. 100-Program Protocol Library

`programs/` contains **100 working protocol programs** spanning serial buses, automotive/industrial fieldbuses, wireless/IR, display/audio, and debug/memory interfaces—including UART (8N1, parity, 9-bit, RS-485, LIN, DMX512, MIDI, SBUS, Modbus RTU), SPI (modes 0–3, 16-bit, QSPI), I2C (master & clock-stretching target), 1-Wire, CAN 2.0A TX/RX, CAN FD (BRS) TX, USB 1.1 Low-Speed & Full-Speed TX/RX, USB-PD BMC, S/PDIF, 10BASE-T Manchester with CRC-32, MIL-STD-1553B, ARM SWD, DShot600, WS2812, NEC/RC5/RC6/SIRC IR, DALI, ARINC 429, AX.25 HDLC, and a live edge-capture logic analyzer.

## 4. Verification Pyramid

Every layer of the stack is independently checked in CI and on physical FPGA hardware:

| Layer | Scope | Result |
| :--- | :--- | :--- |
| **External Decoders & Models** | All 100 programs checked against `sigrok` (`libsigrokdecode`) or independent protocol models | **100 / 100 PASS** |
| **Mutation Testing** | Automated single-instruction mutants across 7 mutation operators (`test/sigrok/runner.py`) | **Verified in CI** |
| **Timing Contracts** | Cycle-accurate timing contracts across the full library | **100 / 100 PASS** |
| **Gate-Level & HardCaml Equiv** | Post-synthesis gate-level lockstep and HardCaml equivalence checks | **PASS** |
| **Basys 3 FPGA Run-All** | Automated hardware-in-the-loop sweep over ESP32 SPI bridge (`fpga/basys3/runall_results.txt`) | **20 / 20 PASS** |
| **Physical Logic Analyzer** | Live `fx2lafw` captures on Basys 3 `JC` Pmod pins decoded by `sigrok-cli` (`ws2812`, `usb_ls_tx` w/ CRC16, `ir_nec_tx`, `ir_rc5_tx`, `ir_rc6_tx`, `dali_tx`) | **6 / 6 Clean Decodes** |

## 5. Reproducing the Hardware Results

1. Program `fpga/basys3/build/polyglot_basys3.bit` onto a Digilent Basys 3 and connect the ESP32 SPI bridge to `JA1–JA5` + `GND`.
2. Run the automated 20-job hardware-in-the-loop suite:
   ```bash
   python tools/polyglot/fpga_runall.py --port COM5