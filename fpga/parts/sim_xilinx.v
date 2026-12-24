// The four Xilinx primitives of the Basys 3 designs, reduced to what they do there.
// SPDX-License-Identifier: Apache-2.0
module MMCME2_BASE #(parameter BANDWIDTH = "", CLKFBOUT_MULT_F = 1.0, CLKIN1_PERIOD = 1.0, CLKOUT0_DIVIDE_F = 1.0, DIVCLK_DIVIDE = 1)
    (input CLKIN1, CLKFBIN, PWRDWN, RST, output CLKFBOUT, CLKOUT0, LOCKED);
  assign CLKOUT0 = CLKIN1;                                // every clock of the simulation is one of 60 MHz
  assign CLKFBOUT = CLKIN1;
  reg [3:0] n = 0;
  always @(posedge CLKIN1) if (!LOCKED) n <= n + 1'b1;
  assign LOCKED = &n;
endmodule
module BUFG (input I, output O);
  assign O = I;
endmodule
module IOBUF (input I, T, output O, inout IO);
  assign IO = T ? 1'bz : I;
  assign O = IO;
endmodule
module STARTUPE2 (input USRCCLKO, USRCCLKTS, USRDONEO, USRDONETS, CLK, GSR, GTS, KEYCLEARB, PACK, output CFGCLK, CFGMCLK, EOS, PREQ);
  reg [1:0] n = 0;                                        // the first three clocks after configuration do not come out (UG470)
  always @(negedge USRCCLKO) if (n != 3) n <= n + 1'b1;
  wire pin = USRCCLKO & (n == 3) & ~USRCCLKTS;
endmodule
