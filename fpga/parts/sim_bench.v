// basys3_top with an ESP32 on its Pmods, for sim_esp32.cpp: its bridge on JA,
// and the wires of esp32.py on JA, JB and JC.  The ESP32 pulls a shared line low
// or lets go of it; a pull-up in the ESP32 makes it high again.
// SPDX-License-Identifier: Apache-2.0
module sim_bench (
    input  wire       clk, btn,
    input  wire       cs_n, sck, mosi,
    output wire       miso,
    input  wire [3:0] ui,
    output wire [6:0] uo,
    input  wire [7:0] low,                                // what the ESP32 pulls low on JB
    input  wire [7:0] high,                               // and what it drives high
    output wire [7:0] jb,
    output wire [7:0] fpga_low,                           // what the chip pulls low there
    output wire       clash
);
  tri1 [7:0] b;
  genvar k;
  generate
    for (k = 0; k < 8; k = k + 1) begin : g
      assign b[k] = low[k] ? 1'b0 : high[k] ? 1'b1 : 1'bz;
    end
  endgenerate
  basys3_top u (.clk100(clk), .btnC(btn), .ja_cs_n(cs_n), .ja_mosi(mosi), .ja_miso(miso), .ja_sck(sck), .ja_ui(ui), .jb_uio(b),
      .jc_uo(uo), .jc_ui4(1'b0), .led());
  assign jb = b;
  assign fpga_low = u.uio_oe & ~u.uio_out;
  assign clash = |((low & u.uio_oe & u.uio_out) | (high & u.uio_oe & ~u.uio_out));
endmodule
