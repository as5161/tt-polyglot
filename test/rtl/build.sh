#!/bin/sh
# Build the chip as a library for rtl_bench.py.
#   test/rtl/build.sh OUTDIR                       the RTL in src/
#   test/rtl/build.sh OUTDIR NETLIST.v CELLS.lib   RTL and post-layout netlist side by side
# Needs Verilator 5 and a C++17 compiler; the netlist also needs Yosys, which
# turns the liberty file's cell functions into Verilog.
# SPDX-License-Identifier: Apache-2.0
set -e
here=$(cd "$(dirname "$0")" && pwd)
src=${SRC:-$here/../../src}
out=${1:?usage: build.sh OUTDIR [NETLIST.v CELLS.lib]}
mkdir -p "$out"
out=$(cd "$out" && pwd)
VROOT=${VERILATOR_ROOT:-$(verilator --getenv VERILATOR_ROOT)}
V="verilator --cc -O3 --x-assign fast --x-initial fast --no-timing -Wno-fatal -Wno-lint -Wno-style -Wno-MULTITOP --top-module tt_um_polyglot"
CXX="${CXX:-g++} -std=c++17 -O2 -fPIC -I$VROOT/include -I$VROOT/include/vltstd"

rm -rf "$out/rtl"
$V --prefix Vrtl --Mdir "$out/rtl" "$src/project.v" "$src/pg_host_spi.v" "$src/pg_cluster.v" \
   "$src/pg_core.v" "$src/pg_fifo.v" "$src/pg_bank.v" >"$out/rtl.log" 2>&1 || { cat "$out/rtl.log"; exit 1; }
inc="-I$out/rtl"; def=""; objs=""
compile() {  # compile every generated file of $1, two at a time
  ls "$out/$1"/*.cpp | sed 's/\.cpp$//' | xargs -P "$(nproc)" -I{} $CXX -I"$out/$1" -c {}.cpp -o {}.o
  objs="$objs $(ls "$out/$1"/*.o)"
}
compile rtl
if [ -n "$2" ]; then
  rm -rf "$out/gate"
  yosys -q -p "read_liberty -ignore_miss_func $3; write_verilog -noattr $out/cells.v" >"$out/cells.log" 2>&1 || { cat "$out/cells.log"; exit 1; }
  $V --prefix Vgate --Mdir "$out/gate" "$2" "$out/cells.v" "$here/sram_model.v" >"$out/gate.log" 2>&1 || { tail -20 "$out/gate.log"; exit 1; }
  compile gate
  inc="$inc -I$out/gate"; def="-DWITH_GATE"
fi
$CXX $inc $def -shared -o "$out/libchip.so" "$here/chip.cpp" $objs \
  "$VROOT/include/verilated.cpp" "$VROOT/include/verilated_threads.cpp" -lpthread
echo "built $out/libchip.so"
