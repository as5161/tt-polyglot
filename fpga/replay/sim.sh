#!/bin/sh
# Build the simulated board for replay.py --sim.   fpga/replay/sim.sh OUTDIR
# SPDX-License-Identifier: Apache-2.0
set -e
here=$(cd "$(dirname "$0")" && pwd)
src=$here/../../src
out=${1:?usage: sim.sh OUTDIR}
mkdir -p "$out"
out=$(cd "$out" && pwd)
VROOT=${VERILATOR_ROOT:-$(verilator --getenv VERILATOR_ROOT)}
cat > "$out/bufgce.v" <<'V'
module BUFGCE (input I, input CE, output O);
  reg en;
  always @(I or CE) if (!I) en = CE;
  assign O = I & en;
endmodule
V
verilator --cc -O3 --x-assign fast --x-initial fast --no-timing -Wno-fatal -Wno-lint -Wno-style -Wno-MULTITOP -GDIV=4 -GAW=11 \
  --top-module replay_core --prefix Vreplay_core --Mdir "$out/v" "$here/replay_core.v" "$out/bufgce.v" "$src/project.v" "$src/pg_host_spi.v" \
  "$src/pg_cluster.v" "$src/pg_core.v" "$src/pg_fifo.v" "$src/pg_bank.v" > "$out/log" 2>&1 || { cat "$out/log"; exit 1; }
g++ -std=c++17 -O2 -fPIC -shared -I"$out/v" -I"$VROOT/include" -I"$VROOT/include/vltstd" -o "$out/libboard.so" "$here/sim.cpp" "$out"/v/*.cpp \
  "$VROOT/include/verilated.cpp" "$VROOT/include/verilated_threads.cpp" -lpthread
echo "built $out/libboard.so"
