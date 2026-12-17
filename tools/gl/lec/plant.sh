#!/bin/bash
# Planted-bug check of the equivalence proof: plant one bug per copy of the
# netlist (plant.py) and run the proof on it; every functional bug must give
# a counterexample.
#   tools/gl/lec/plant.sh NETLIST.v LIBERTY.lib [WORKDIR]
set -uo pipefail
NET=$1; LIB=$2; WD=${3:-lec_plant}
mkdir -p "$WD"
i=0
for spec in nand_to_nor:1 a21oi_to_o21ai:2 buf_to_inv:3 mux_swap:4 tie_flip:5 xor_to_xnor:6 ff_d_swap:7 \
            ff_reset_open:8 sram_din_swap:9 nand_to_nor:10 mux_swap:11 buf_to_inv:12 \
            ff_reset_open_real:13 ff_reset_open_real:14; do
  i=$((i + 1)); k=${spec%:*}; s=${spec#*:}
  d=$(python3 tools/gl/lec/plant.py "$NET" "$WD/net.v" "$k" "$s")
  out=$(tools/gl/lec/run.sh "$WD/net.v" "$LIB" "$WD/run" 2>&1)
  if grep -q "^UNSATISFIABLE" "$WD/run/abc.log" 2>/dev/null && echo "$out" | grep -q EQUIVALENT; then
    res="proved equal (the change is not functional)"
  elif grep -q "^SATISFIABLE" "$WD/run/abc.log" 2>/dev/null; then
    res="caught (counterexample)"
  elif echo "$out" | grep -q "unpaired flops"; then
    res="caught (flop pairing fails)"
  else
    res="undecided"
  fi
  rm -f "$WD/run/abc.log"
  echo "$i | $k | $d | $res" | tee -a "$WD/results.txt"
done
