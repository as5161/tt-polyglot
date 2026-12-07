`default_nettype none

module basys3_top (
    input  wire        clk100,
    input  wire        btnC,
    // Pmod JA: [0]=CS_n, [1]=MOSI, [2]=MISO, [3]=SCK, [7:4]=ui[3:0]
    input  wire        ja_cs_n,
    input  wire        ja_mosi,
    output wire        ja_miso,
    input  wire        ja_sck,
    input  wire [3:0]  ja_ui,
    // Pmod JB: bidirectional uio[7:0]
    inout  wire [7:0]  jb_uio,
    // Pmod JC: [6:0]=uo[6:0], [7]=ui[4]
    output wire [6:0]  jc_uo,
    input  wire        jc_ui4,
    // On-board LEDs for quick bring-up visibility
    output wire [15:0] led
);
  // 100 MHz -> 60 MHz exact (VCO = 900 MHz, /15 = 60 MHz)
  wire clk_fb, clk60_unbuf, clk60, mmcm_locked;

  MMCME2_BASE #(
      .BANDWIDTH("OPTIMIZED"),
      .CLKFBOUT_MULT_F(9.0),
      .CLKIN1_PERIOD(10.0),
      .CLKOUT0_DIVIDE_F(15.0),
      .DIVCLK_DIVIDE(1)
  ) u_mmcm (
      .CLKIN1   (clk100),
      .CLKFBIN  (clk_fb),
      .CLKFBOUT (clk_fb),
      .CLKOUT0  (clk60_unbuf),
      .LOCKED   (mmcm_locked),
      .PWRDWN   (1'b0),
      .RST      (1'b0)
  );

  BUFG u_bufg (.I(clk60_unbuf), .O(clk60));

  // Synchronous reset release once MMCM locks and btnC is released
  reg [2:0] rst_sync = 3'b000;
  wire rst_async_n = mmcm_locked & ~btnC;
  always @(posedge clk60 or negedge rst_async_n) begin
    if (!rst_async_n) rst_sync <= 3'b000;
    else              rst_sync <= {rst_sync[1:0], 1'b1};
  end
  wire rst_n = rst_sync[2];

  // Bidirectional IOBUFs for uio[7:0]
  wire [7:0] uio_in, uio_out, uio_oe;
  genvar k;
  generate
    for (k = 0; k < 8; k = k + 1) begin : g_uio
      IOBUF u_iobuf (
          .I  (uio_out[k]),
          .O  (uio_in[k]),
          .T  (~uio_oe[k]),
          .IO (jb_uio[k])
      );
    end
  endgenerate

  wire [7:0] ui_in  = {ja_cs_n, ja_sck, ja_mosi, jc_ui4, ja_ui};
  wire [7:0] uo_out;

  tt_um_polyglot u_dut (
      .ui_in   (ui_in),
      .uo_out  (uo_out),
      .uio_in  (uio_in),
      .uio_out (uio_out),
      .uio_oe  (uio_oe),
      .ena     (1'b1),
      .clk     (clk60),
      .rst_n   (rst_n)
  );

  assign ja_miso = uo_out[7];
  assign jc_uo   = uo_out[6:0];
  assign led     = {uio_oe, mmcm_locked, uo_out[6:0]};
endmodule
`default_nettype wire
