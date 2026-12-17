# Planted netlist bugs (17 Dec 2026)

`plant.sh` plants one bug per copy of the tapeout netlist (`plant.py`, seeded)
and runs the proof on it. Run on the v3.3 tapeout netlist (gds run
49381886374), RTL side on Yosys 0.71, ABC `iprove`.

| # | bug | where | result |
|---|---|---|---|
| 1 | NAND2 -> NOR2 | `_26924_` | caught (counterexample) |
| 2 | A21OI -> O21AI | `_23745_` | caught (counterexample) |
| 3 | buffer -> inverter | `fanout2317` | caught (counterexample) |
| 4 | mux inputs swapped | `_29049_` | caught (counterexample) |
| 5 | tie-high -> tie-low | `u_cluster.g_core[3].u_bank.sram_5754` | caught (counterexample) |
| 6 | XOR2 -> XNOR2 | `_38343_` | caught (counterexample) |
| 7 | two flops' D inputs swapped | `_43816_` / `_44525_` | caught (counterexample) |
| 8 | reset disconnected | `_44127_` (FIFO storage flop, RESET_B tied high: no reset in the RTL) | proved equal: not a functional change |
| 9 | SRAM A_DIN bits 14 / 23 swapped | core bank SRAM | caught (flop pairing fails) |
| 10 | NAND2 -> NOR2 | `_23181_` | caught (counterexample) |
| 11 | mux inputs swapped | `_35560_` | caught (counterexample) |
| 12 | buffer -> inverter | `fanout3664` | caught (counterexample) |
| 13 | reset disconnected (flop with an RTL reset) | `_43857_` | caught (counterexample) |
| 14 | reset disconnected (flop with an RTL reset) | `_43416_` | caught (counterexample) |

13 of 13 functional bugs caught; #8 is correctly proved equal.
