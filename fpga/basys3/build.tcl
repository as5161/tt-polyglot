# One-command Vivado batch build for Basys 3
# Usage: vivado -mode batch -source fpga/basys3/build.tcl
set part xc7a35tcpg236-1
set out_dir fpga/basys3/build
file mkdir $out_dir

read_verilog [glob src/*.v]
read_verilog fpga/basys3/basys3_top.v
read_xdc     fpga/basys3/basys3.xdc

synth_design -top basys3_top -part $part
opt_design
place_design
route_design

report_timing_summary -file $out_dir/timing.rpt
report_utilization    -file $out_dir/utilization.rpt
write_bitstream -force $out_dir/polyglot_basys3.bit
puts "DONE: Bitstream written to $out_dir/polyglot_basys3.bit"
