#!/bin/sh
# Build the simulated benches: libparts.so for onboard.py --sim, libesp32.so for esp32.py --sim.
#   fpga/parts/sim.sh OUTDIR
# SPDX-License-Identifier: Apache-2.0
set -e
here=$(cd "$(dirname "$0")" && pwd)
src=$here/../../src
out=${1:?usage: sim.sh OUTDIR}
mkdir -p "$out"
out=$(cd "$out" && pwd)
VROOT=${VERILATOR_ROOT:-$(verilator --getenv VERILATOR_ROOT)}
# the headers that the sketch includes: what they declare is in sim_esp32.cpp
mkdir -p "$out/inc/driver" "$out/inc/soc"
for h in Arduino.h Wire.h driver/gpio.h driver/twai.h esp_rom_gpio.h esp_timer.h soc/gpio_sig_map.h; do
  echo "// see sim_esp32.cpp" > "$out/inc/$h"
done
build() {                                       # library, C++ file, Verilog top, its files
  lib=$1; cpp=$2; top=$3; shift 3
  verilator --cc --build -j 0 -O3 --x-assign fast --x-initial fast --no-timing -Wno-fatal -Wno-lint -Wno-style -Wno-MULTITOP \
    -CFLAGS "-fPIC -O2" --top-module "$top" --prefix "V$top" --Mdir "$out/$top" "$@" "$here/sim_xilinx.v" "$src/project.v" \
    "$src/pg_host_spi.v" "$src/pg_cluster.v" "$src/pg_core.v" "$src/pg_fifo.v" "$src/pg_bank.v" > "$out/log" 2>&1 || { cat "$out/log"; exit 1; }
  ${CXX:-g++} -std=c++17 -O2 -fPIC -shared -I"$out/inc" -I"$out/$top" -I"$VROOT/include" -I"$VROOT/include/vltstd" -o "$out/$lib" \
    "$here/$cpp" "$out/$top/V${top}__ALL.a" "$VROOT/include/verilated.cpp" "$VROOT/include/verilated_threads.cpp" -lpthread
  echo "built $out/$lib"
}
build libparts.so sim_board.cpp sim_board "$here/sim_board.v" "$here/onboard_top.v"
build libesp32.so sim_esp32.cpp sim_bench "$here/sim_bench.v" "$here/../basys3/basys3_top.v"
