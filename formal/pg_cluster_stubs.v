// Lightweight deterministic stubs for pg_cluster compositional equivalence.
`default_nettype none

module pg_bank (
    input  wire        clk,
    input  wire        we,
    input  wire [7:0]  addr,
    input  wire [31:0] wdata,
    output wire [31:0] rdata
);
  assign rdata = wdata ^ {4{addr}} ^ {32{we}};
endmodule

module pg_fifo_pair #(
    parameter W = 16
) (
    input  wire         clk,
    input  wire         rst_n,
    input  wire         clr,
    input  wire [1:0]   join_mode,
    input  wire         tx_push,
    input  wire [W-1:0] tx_wdata,
    input  wire         tx_pop,
    output wire [W-1:0] tx_rdata,
    output wire         tx_empty,
    output wire         tx_full,
    output wire [2:0]   tx_level,
    input  wire         rx_push,
    input  wire [W-1:0] rx_wdata,
    input  wire         rx_pop,
    output wire [W-1:0] rx_rdata,
    output wire         rx_empty,
    output wire         rx_full,
    output wire [2:0]   rx_level
);
  assign tx_rdata = tx_wdata ^ {W{tx_push ^ tx_pop ^ clr}};
  assign tx_empty = join_mode[0] ^ tx_push;
  assign tx_full  = join_mode[1] ^ tx_pop;
  assign tx_level = {clr, join_mode};
  assign rx_rdata = rx_wdata ^ {W{rx_push ^ rx_pop ^ clr}};
  assign rx_empty = join_mode[0] ^ rx_push;
  assign rx_full  = join_mode[1] ^ rx_pop;
  assign rx_level = {rx_pop, join_mode};
endmodule

module pg_core #(
    parameter AW = 8,
    parameter EXT_IR = 1
) (
    input  wire          clk,
    input  wire          rst_n,
    input  wire          tick,
    input  wire          exec_valid,
    input  wire [23:0]   exec_instr,
    output wire          exec_done,
    input  wire [23:0]   imem_next,
    input  wire [7:0]    imem_pd,
    output wire [AW-1:0] pc_o,
    output wire [AW-1:0] pc_next,
    input  wire          pc_we,
    input  wire [AW-1:0] pc_wdata,
    input  wire          restart,
    input  wire [AW-1:0] wrap_bot,
    input  wire [AW-1:0] wrap_top,
    input  wire [4:0]    jmp_pin,
    input  wire          side_pindir,
    input  wire          od,
    input  wire          out_dir,
    input  wire          in_dir,
    input  wire          autopull,
    input  wire          autopush,
    input  wire [4:0]    pull_th_f,
    input  wire [4:0]    push_th_f,
    input  wire [1:0]    crc_src,
    input  wire          crc_reflect,
    input  wire          crc_wide,
    input  wire [15:0]   crc_poly,
    input  wire [15:0]   crc_poly_hi,
    input  wire [1:0]    lc_mode,
    input  wire          lc_pol,
    input  wire          lc_diff,
    input  wire [2:0]    lc_stuff,
    input  wire [4:0]    out_base,
    input  wire [4:0]    out_cnt,
    input  wire [4:0]    set_base,
    input  wire [3:0]    set_cnt,
    input  wire [4:0]    in_base,
    input  wire [4:0]    side_base,
    input  wire [1:0]    side_cnt,
    input  wire [31:0]   pins,
    input  wire [7:0]    flags,
    input  wire [15:0]   time_i,
    input  wire          tx_empty,
    input  wire [15:0]   tx_data,
    input  wire [2:0]    tx_level,
    output wire          tx_pop,
    input  wire          rx_full,
    input  wire [2:0]    rx_level,
    output wire          rx_push,
    output wire [15:0]   rx_data,
    output wire [31:0]   pv_mask,
    output wire [31:0]   pv_val,
    output wire [31:0]   pd_mask,
    output wire [31:0]   pd_val,
    output wire [7:0]    flag_set,
    output wire [7:0]    flag_clr,
    output wire [15:0]   x_o,
    output wire [15:0]   y_o,
    output wire [15:0]   crc_o,
    output wire [15:0]   crc_hi_o,
    output wire          lc_err_o
);
  wire [15:0] mix16 =
      exec_instr[15:0] ^ imem_next[15:0] ^ {imem_pd, imem_next[23:16]} ^
      {exec_instr[23:16], flags} ^ time_i ^ tx_data ^ crc_poly ^ crc_poly_hi ^
      pins[15:0] ^ pins[31:16] ^
      {out_base, out_cnt, set_base, side_pindir} ^
      {set_cnt, in_base, side_base, side_cnt} ^
      {pull_th_f, push_th_f, jmp_pin, od} ^
      {out_dir, in_dir, autopull, autopush, crc_src, crc_reflect, crc_wide,
       lc_mode, lc_pol, lc_diff, lc_stuff, tx_empty};

  assign exec_done = exec_valid ^ tick ^ restart ^ pc_we ^ rx_full;
  assign pc_o      = pc_wdata ^ wrap_bot ^ wrap_top;
  assign pc_next   = pc_wdata ^ wrap_top ^ wrap_bot ^ {AW{tick ^ pc_we ^ restart}};
  assign tx_pop    = tick ^ tx_empty ^ (^tx_level);
  assign rx_push   = tick ^ rx_full ^ (^rx_level);
  assign rx_data   = mix16;
  assign pv_mask   = {mix16, mix16 ^ {16{tick}}};
  assign pv_val    = {mix16 ^ 16'h55AA, mix16};
  assign pd_mask   = {mix16, mix16 ^ {16{restart}}};
  assign pd_val    = {mix16 ^ 16'hAA55, mix16};
  assign flag_set  = flags ^ mix16[7:0];
  assign flag_clr  = flags ^ mix16[15:8];
  assign x_o       = mix16;
  assign y_o       = mix16 ^ {tx_level, rx_level, 10'd0};
  assign crc_o     = crc_poly ^ mix16;
  assign crc_hi_o  = crc_poly_hi ^ mix16;
  assign lc_err_o  = ^mix16;
endmodule
