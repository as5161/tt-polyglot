// The player on a Digilent Basys 3: 100 MHz in, 60 MHz for everything, the USB
// serial port, and LEDs (LED15 lit: playing; LED0..11: the clocks go by).
// SPDX-License-Identifier: Apache-2.0
`default_nettype none
module replay_top (
    input  wire        clk100,
    input  wire        uart_rxd,        // from the PC
    output wire        uart_txd,        // to the PC
    output wire [15:0] led
);
  wire fb, clk_raw, clk, locked;
  MMCME2_BASE #(.BANDWIDTH("OPTIMIZED"), .CLKFBOUT_MULT_F(9.0), .CLKIN1_PERIOD(10.0), .CLKOUT0_DIVIDE_F(15.0), .DIVCLK_DIVIDE(1)) u_mmcm (
      .CLKIN1(clk100), .CLKFBIN(fb), .CLKFBOUT(fb), .CLKOUT0(clk_raw), .LOCKED(locked), .PWRDWN(1'b0), .RST(1'b0));
  BUFGCE u_bufg (.I(clk_raw), .CE(locked), .O(clk));    // the same kind of buffer as the chip's, so the two clocks arrive together
  replay_core u_core (.clk(clk), .rx(uart_rxd), .tx(uart_txd), .led(led));
endmodule
`default_nettype wire
