#!/bin/sh
# The chip's RTL (src/, top tt_um_polyglot) as an and-inverter graph for prove.py.
#   tools/prove/chip_aig.sh OUT.aag
# The four SRAM banks are cut: their read data become inputs, their address,
# write enable and write data outputs.  Reset is released (rst_n = 1).  Needs Yosys.
# RESETS=FILE also writes the registers with their reset values (RTLIL).
# SPDX-License-Identifier: Apache-2.0
set -e
here=$(cd "$(dirname "$0")" && pwd)
src=${SRC:-$here/../../src}
out=${1:?usage: chip_aig.sh OUT.aag}
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cat > "$tmp/bank.v" <<'V'
(* blackbox *)
module pg_bank (input clk, input we, input [7:0] addr, input [31:0] wdata, output [31:0] rdata);
endmodule
V
cat > "$tmp/top.v" <<'V'
module top (input clk, input [7:0] ui_in, uio_in, output [7:0] uo_out, uio_out, uio_oe);
  tt_um_polyglot chip (.ui_in(ui_in), .uo_out(uo_out), .uio_in(uio_in), .uio_out(uio_out),
                       .uio_oe(uio_oe), .ena(1'b1), .clk(clk), .rst_n(1'b1));
endmodule
V
${YOSYS:-yosys} -q -p "
read_verilog -sv $src/project.v $src/pg_host_spi.v $src/pg_cluster.v $src/pg_core.v $src/pg_fifo.v
read_verilog -sv $tmp/top.v
read_verilog -sv -lib $tmp/bank.v
hierarchy -check -top top
proc
flatten
${RESETS:+dump -o $RESETS t:*dff*}
opt -full
async2sync
expose -evert
opt -full
techmap
opt -fast
dffunmap
setundef -undriven -anyseq
aigmap
opt_clean
write_aiger -ascii -symbols $tmp/chip.aag" > "$tmp/log" 2>&1 || { cat "$tmp/log"; exit 1; }
# names of generated function wires carry the source path: drop them
grep -v '\$func\$' "$tmp/chip.aag" > "$out"
head -1 "$out"
