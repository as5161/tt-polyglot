// Polyglot on a Digilent Basys 3, connected to the parts that sit on the board:
// the USB keyboard (its controller speaks PS/2), the USB serial port (an
// FT2232HQ), the SPI flash, the four digits and the VGA socket.  Nothing but
// wires between the chip and them, and no jumpers:
//
//   uio0 uio1        PS/2 clock and data
//   uio2 .. uio5     flash SCK, CS#, DQ0, DQ1; and the anodes AN0 .. AN3
//   uio6             serial port, to the PC; and flash DQ2
//   uio7             flash DQ3
//   uo0 .. uo6       segments A .. G; and VGA: HS, VS, the background, the letters
//   ui0              serial port, from the PC
//
// The host port is the ESP32 bridge on JA1..JA4, and ui1..ui3 and uo0..uo6 are
// on JA and JC as well, all as in basys3_top.v.
// SPDX-License-Identifier: Apache-2.0
`default_nettype none
module onboard_top (
    input  wire        clk100,
    input  wire        btnC,             // reset
    input  wire        ja_cs_n,
    input  wire        ja_mosi,
    output wire        ja_miso,
    input  wire        ja_sck,
    input  wire [3:1]  ja_ui,
    output wire [6:0]  jc_uo,
    inout  wire        ps2_clk,
    inout  wire        ps2_data,
    input  wire        uart_rxd,         // from the PC
    output wire        uart_txd,         // to the PC
    output wire        flash_cs_n,       // SCK goes through the configuration clock pin
    inout  wire [3:0]  flash_dq,
    output wire [6:0]  seg,
    output wire        dp,
    output wire [3:0]  an,
    output wire        vga_hs,
    output wire        vga_vs,
    output wire [3:0]  vga_r,
    output wire [3:0]  vga_g,
    output wire [3:0]  vga_b,
    output wire [15:0] led
);
  // 100 MHz to 60 MHz, and a reset that ends with the clock running
  wire fb, clk_raw, clk, locked;
  MMCME2_BASE #(.BANDWIDTH("OPTIMIZED"), .CLKFBOUT_MULT_F(9.0), .CLKIN1_PERIOD(10.0), .CLKOUT0_DIVIDE_F(15.0), .DIVCLK_DIVIDE(1)) u_mmcm (
      .CLKIN1(clk100), .CLKFBIN(fb), .CLKFBOUT(fb), .CLKOUT0(clk_raw), .LOCKED(locked), .PWRDWN(1'b0), .RST(1'b0));
  BUFG u_bufg (.I(clk_raw), .O(clk));
  reg [2:0] rst_sync = 3'b000;
  wire go = locked & ~btnC;
  always @(posedge clk or negedge go)
    if (!go) rst_sync <= 3'b000;
    else     rst_sync <= {rst_sync[1:0], 1'b1};

  wire [7:0] uio_in, uio_out, uio_oe, uo;
  tt_um_polyglot u_chip (
      .ui_in({ja_cs_n, ja_sck, ja_mosi, 1'b0, ja_ui, uart_rxd}), .uo_out(uo),
      .uio_in(uio_in), .uio_out(uio_out), .uio_oe(uio_oe), .ena(1'b1), .clk(clk), .rst_n(rst_sync[2]));
  wire [7:0] level = uio_out | ~uio_oe;                      // a pin that the chip lets go of is high

  assign ja_miso = uo[7];
  assign jc_uo   = uo[6:0];

  IOBUF u_ps2c (.I(uio_out[0]), .O(uio_in[0]), .T(~uio_oe[0]), .IO(ps2_clk));
  IOBUF u_ps2d (.I(uio_out[1]), .O(uio_in[1]), .T(~uio_oe[1]), .IO(ps2_data));

  assign uio_in[3:2] = level[3:2];
  assign flash_cs_n  = level[3];
  genvar k;
  generate
    for (k = 0; k < 4; k = k + 1) begin : g_dq
      IOBUF u_dq (.I(uio_out[4 + k]), .O(uio_in[4 + k]), .T(~uio_oe[4 + k]), .IO(flash_dq[k]));
    end
  endgenerate
  STARTUPE2 u_startup (.USRCCLKO(uio_out[2] & uio_oe[2]), .USRCCLKTS(1'b0), .USRDONEO(1'b1), .USRDONETS(1'b1),
      .CLK(1'b0), .GSR(1'b0), .GTS(1'b0), .KEYCLEARB(1'b1), .PACK(1'b0),
      .CFGCLK(), .CFGMCLK(), .EOS(), .PREQ());

  assign uart_txd = level[6];
  assign an       = level[5:2];
  assign seg      = uo[6:0];                                 // 0 lights a segment
  assign dp       = 1'b1;
  assign vga_hs   = uo[0];
  assign vga_vs   = uo[1];
  assign vga_r    = {uo[3], uo[3], uo[3], 1'b0};            // yellow on dark blue
  assign vga_g    = {uo[3], uo[3], uo[2], 1'b0};
  assign vga_b    = {1'b0,  uo[2], 1'b0,  1'b0};
  assign led      = {uio_oe, locked, uo[6:0]};
endmodule
`default_nettype wire
