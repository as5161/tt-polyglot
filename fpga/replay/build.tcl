# Build the player for the Basys 3, from the root of the repository:
#   vivado -mode batch -source fpga/replay/build.tcl
# and, with the board on USB, program it as well:
#   vivado -mode batch -source fpga/replay/build.tcl -tclargs program
set part xc7a35tcpg236-1
set out build/replay_fpga
file mkdir $out
if {[lsearch $argv only] < 0} {
  read_verilog [glob src/*.v]
  read_verilog {fpga/replay/replay_core.v fpga/replay/replay_top.v}
  read_xdc fpga/replay/replay.xdc
  synth_design -top replay_top -part $part
  opt_design
  place_design
  phys_opt_design
  route_design
  report_timing_summary -file $out/timing.rpt
  report_utilization -file $out/utilization.rpt
  set wns [get_property SLACK [get_timing_paths -setup]]
  set whs [get_property SLACK [get_timing_paths -hold]]
  puts "TIMING: setup slack $wns ns, hold slack $whs ns at 60 MHz"
  if {$wns < 0 || $whs < 0} { puts "TIMING NOT MET: do not use this bitstream"; exit 1 }
  write_bitstream -force $out/replay.bit
  puts "DONE: $out/replay.bit"
}
if {[lsearch $argv program] >= 0 || [lsearch $argv only] >= 0} {
  open_hw_manager
  connect_hw_server
  open_hw_target
  set dev [lindex [get_hw_devices xc7a35t*] 0]
  current_hw_device $dev
  set_property PROGRAM.FILE $out/replay.bit $dev
  program_hw_devices $dev
  puts "PROGRAMMED: $dev"
}
