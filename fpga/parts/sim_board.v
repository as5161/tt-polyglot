// onboard_top on a simulated Basys 3: the lines that go both ways, with the
// side of the parts brought out for sim_board.cpp.
// SPDX-License-Identifier: Apache-2.0
module sim_board (
    input  wire       clk, btn,
    input  wire       cs_n, sck, mosi,
    output wire       miso,
    input  wire [3:1] ui,
    input  wire       key_clk_low, key_data_low,          // the keyboard pulls
    output wire       ps2_clk, ps2_data,
    input  wire       rxd,
    output wire       txd,
    output wire       fcs_n, fsck,
    input  wire [3:0] fdq_oe, fdq_o,                      // the flash drives
    output wire [3:0] fdq,
    output wire [6:0] seg, uo,
    output wire [3:0] an, r, g, b,
    output wire       hs, vs,
    output wire       clash                               // the chip and the flash drive one line against each other
);
  tri1 c, d;
  tri1 [3:0] q;
  assign c = key_clk_low ? 1'b0 : 1'bz;
  assign d = key_data_low ? 1'b0 : 1'bz;
  assign q[0] = fdq_oe[0] ? fdq_o[0] : 1'bz;
  assign q[1] = fdq_oe[1] ? fdq_o[1] : 1'bz;
  assign q[2] = fdq_oe[2] ? fdq_o[2] : 1'bz;
  assign q[3] = fdq_oe[3] ? fdq_o[3] : 1'bz;
  onboard_top u (.clk100(clk), .btnC(btn), .ja_cs_n(cs_n), .ja_mosi(mosi), .ja_miso(miso), .ja_sck(sck), .ja_ui(ui), .jc_uo(uo),
      .ps2_clk(c), .ps2_data(d), .uart_rxd(rxd), .uart_txd(txd), .flash_cs_n(fcs_n), .flash_dq(q), .seg(seg), .dp(), .an(an),
      .vga_hs(hs), .vga_vs(vs), .vga_r(r), .vga_g(g), .vga_b(b), .led());
  assign ps2_clk = c;
  assign ps2_data = d;
  assign fdq = q;
  assign fsck = u.u_startup.pin;
  assign clash = |(fdq_oe & u.uio_oe[7:4] & (fdq_o ^ u.uio_out[7:4]));
endmodule
