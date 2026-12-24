// IHP RM_IHPSG13_1P_256x32_c2_bm_bist as the chip uses it: one port, write
// with an all-ones byte mask or read, output held during writes, BIST off.
// Same behaviour as the flop model in src/pg_bank.v, which test/bank checks
// against the foundry's own model.  Starts from zeros like that model.
// SPDX-License-Identifier: Apache-2.0
module RM_IHPSG13_1P_256x32_c2_bm_bist (
    input  wire        A_CLK, A_MEN, A_WEN, A_REN,
    input  wire [7:0]  A_ADDR,
    input  wire [31:0] A_DIN,
    input  wire        A_DLY,
    output reg  [31:0] A_DOUT,
    input  wire [31:0] A_BM,
    input  wire        A_BIST_CLK, A_BIST_EN, A_BIST_MEN, A_BIST_WEN, A_BIST_REN,
    input  wire [7:0]  A_BIST_ADDR,
    input  wire [31:0] A_BIST_DIN, A_BIST_BM
);
  reg [31:0] mem [0:255];
  integer i;
  initial begin
    for (i = 0; i < 256; i = i + 1) mem[i] = 32'h0;
    A_DOUT = 32'h0;
  end
  always @(posedge A_CLK)
    if (A_MEN) begin
      if (A_WEN) mem[A_ADDR] <= (A_DIN & A_BM) | (mem[A_ADDR] & ~A_BM);
      if (A_REN && !A_WEN) A_DOUT <= mem[A_ADDR];
    end
endmodule
