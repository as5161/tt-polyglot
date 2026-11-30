/*
 * Polyglot - small synchronous FIFO (depth 4)
 * SPDX-License-Identifier: Apache-2.0
 */
`default_nettype none

module pg_fifo #(
    parameter W = 16
) (
    input  wire         clk,
    input  wire         rst_n,
    input  wire         clr,
    input  wire         push,
    input  wire [W-1:0] wdata,
    input  wire         pop,
    output wire [W-1:0] rdata,
    output wire         empty,
    output wire         full,
    output wire [2:0]   level
);
  reg [W-1:0] mem0, mem1, mem2, mem3;
  reg [1:0]   rp, wp;
  reg [2:0]   cnt;

  assign empty = (cnt == 3'd0);
  assign full  = (cnt == 3'd4);
  assign level = cnt;
  assign rdata = (rp == 2'd0) ? mem0 : (rp == 2'd1) ? mem1 : (rp == 2'd2) ? mem2 : mem3;

  wire do_push = push & ~full;
  wire do_pop  = pop & ~empty;

  always @(posedge clk) begin
    if (do_push) begin
      case (wp)
        2'd0: mem0 <= wdata;
        2'd1: mem1 <= wdata;
        2'd2: mem2 <= wdata;
        default: mem3 <= wdata;
      endcase
    end
  end

  always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      rp  <= 2'd0;
      wp  <= 2'd0;
      cnt <= 3'd0;
    end else if (clr) begin
      rp  <= 2'd0;
      wp  <= 2'd0;
      cnt <= 3'd0;
    end else begin
      if (do_push) wp <= wp + 2'd1;
      if (do_pop)  rp <= rp + 2'd1;
      cnt <= cnt + {2'b0, do_push} - {2'b0, do_pop};
    end
  end
`ifdef FORMAL
  reg f_init = 1'b1;
  always @(posedge clk) f_init <= 1'b0;
  always @* if (f_init) assume (!rst_n);   // start in reset
  always @* if (rst_n) begin
    assert (cnt <= 3'd4);
    assert (cnt[1:0] == wp - rp);
  end
`endif
endmodule

/*
 * Polyglot - joinable 4+4 / 8-deep TX / 8-deep RX synchronous FIFO pair
 * Uses the same 8 x W-bit storage flops as two 4-deep FIFOs.
 */
module pg_fifo_pair #(
    parameter W = 16
) (
    input  wire         clk,
    input  wire         rst_n,
    input  wire         clr,
    input  wire [1:0]   join_mode,  // 00: 4+4 split, 01: 8 TX, 10: 8 RX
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
  wire join_tx = (join_mode == 2'b01);
  wire join_rx = (join_mode == 2'b10);

  reg [W-1:0] mem0, mem1, mem2, mem3, mem4, mem5, mem6, mem7;
  reg [2:0]   tx_rp, tx_wp, rx_rp, rx_wp;
  reg [3:0]   tx_cnt, rx_cnt;

  assign tx_empty = join_rx ? 1'b1 : (tx_cnt == 4'd0);
  assign tx_full  = join_rx ? 1'b1 : (join_tx ? (tx_cnt == 4'd8) : (tx_cnt == 4'd4));
  assign tx_level = join_rx ? 3'd0 : (tx_cnt[3] ? 3'd7 : tx_cnt[2:0]);

  assign rx_empty = join_tx ? 1'b1 : (rx_cnt == 4'd0);
  assign rx_full  = join_tx ? 1'b1 : (join_rx ? (rx_cnt == 4'd8) : (rx_cnt == 4'd4));
  assign rx_level = join_tx ? 3'd0 : (rx_cnt[3] ? 3'd7 : rx_cnt[2:0]);

  wire do_tx_push = tx_push & ~tx_full;
  wire do_tx_pop  = tx_pop  & ~tx_empty;
  wire do_rx_push = rx_push & ~rx_full;
  wire do_rx_pop  = rx_pop  & ~rx_empty;

  // Bank A (mem0..3): owned by RX in join_rx, otherwise TX
  wire [1:0]   ba_raddr = join_rx ? rx_rp[1:0] : tx_rp[1:0];
  wire [1:0]   ba_waddr = join_rx ? rx_wp[1:0] : tx_wp[1:0];
  wire [W-1:0] ba_wdata = join_rx ? rx_wdata   : tx_wdata;
  wire         ba_we    = join_rx ? (do_rx_push & ~rx_wp[2])
                                  : (do_tx_push & (~join_tx | ~tx_wp[2]));

  // Bank B (mem4..7): owned by TX in join_tx, otherwise RX
  wire [1:0]   bb_raddr = join_tx ? tx_rp[1:0] : rx_rp[1:0];
  wire [1:0]   bb_waddr = join_tx ? tx_wp[1:0] : rx_wp[1:0];
  wire [W-1:0] bb_wdata = join_tx ? tx_wdata   : rx_wdata;
  wire         bb_we    = join_tx ? (do_tx_push &  tx_wp[2])
                                  : (do_rx_push & (~join_rx |  rx_wp[2]));

  wire [W-1:0] ba_rdata = (ba_raddr == 2'd0) ? mem0 : (ba_raddr == 2'd1) ? mem1 :
                          (ba_raddr == 2'd2) ? mem2 : mem3;
  wire [W-1:0] bb_rdata = (bb_raddr == 2'd0) ? mem4 : (bb_raddr == 2'd1) ? mem5 :
                          (bb_raddr == 2'd2) ? mem6 : mem7;

  assign tx_rdata = (join_tx &  tx_rp[2]) ? bb_rdata : ba_rdata;
  assign rx_rdata = (join_rx & ~rx_rp[2]) ? ba_rdata : bb_rdata;

  always @(posedge clk) begin
    if (ba_we) begin
      case (ba_waddr)
        2'd0: mem0 <= ba_wdata;
        2'd1: mem1 <= ba_wdata;
        2'd2: mem2 <= ba_wdata;
        default: mem3 <= ba_wdata;
      endcase
    end
    if (bb_we) begin
      case (bb_waddr)
        2'd0: mem4 <= bb_wdata;
        2'd1: mem5 <= bb_wdata;
        2'd2: mem6 <= bb_wdata;
        default: mem7 <= bb_wdata;
      endcase
    end
  end

  always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      tx_rp <= 3'd0; tx_wp <= 3'd0; tx_cnt <= 4'd0;
      rx_rp <= 3'd0; rx_wp <= 3'd0; rx_cnt <= 4'd0;
    end else if (clr) begin
      tx_rp <= 3'd0; tx_wp <= 3'd0; tx_cnt <= 4'd0;
      rx_rp <= 3'd0; rx_wp <= 3'd0; rx_cnt <= 4'd0;
    end else begin
      if (do_tx_push) tx_wp <= join_tx ? (tx_wp + 3'd1) : {1'b0, tx_wp[1:0] + 2'd1};
      if (do_tx_pop)  tx_rp <= join_tx ? (tx_rp + 3'd1) : {1'b0, tx_rp[1:0] + 2'd1};
      tx_cnt <= tx_cnt + {3'b0, do_tx_push} - {3'b0, do_tx_pop};

      if (do_rx_push) rx_wp <= join_rx ? (rx_wp + 3'd1) : {1'b0, rx_wp[1:0] + 2'd1};
      if (do_rx_pop)  rx_rp <= join_rx ? (rx_rp + 3'd1) : {1'b0, rx_rp[1:0] + 2'd1};
      rx_cnt <= rx_cnt + {3'b0, do_rx_push} - {3'b0, do_rx_pop};
    end
  end
`ifdef FORMAL
  reg       f_init = 1'b1;
  reg [1:0] f_join_prev;
  reg       f_clr_prev;
  always @(posedge clk) begin
    f_init      <= 1'b0;
    f_join_prev <= join_mode;
    f_clr_prev  <= clr | !rst_n;
  end
  always @* if (f_init) assume (!rst_n);
  // Contract with pg_cluster: join_mode only changes on the edge after a
  // clear (a FIFO_JOIN write asserts clr in the same cycle) or a reset.
  always @* if (!f_init && !f_clr_prev) assume (join_mode == f_join_prev);
  always @* if (rst_n && !clr) begin
    if (join_tx) begin
      assert (tx_cnt <= 4'd8);
      assert (tx_cnt[2:0] == (tx_wp - tx_rp));
      assert (rx_cnt == 4'd0 && rx_wp == 3'd0 && rx_rp == 3'd0);
      assert (!(ba_we && bb_we));
    end else if (join_rx) begin
      assert (rx_cnt <= 4'd8);
      assert (rx_cnt[2:0] == (rx_wp - rx_rp));
      assert (tx_cnt == 4'd0 && tx_wp == 3'd0 && tx_rp == 3'd0);
      assert (!(ba_we && bb_we));
    end else begin
      assert (tx_cnt <= 4'd4 && tx_wp[2] == 1'b0 && tx_rp[2] == 1'b0);
      assert (tx_cnt[1:0] == (tx_wp[1:0] - tx_rp[1:0]));
      assert (rx_cnt <= 4'd4 && rx_wp[2] == 1'b0 && rx_rp[2] == 1'b0);
      assert (rx_cnt[1:0] == (rx_wp[1:0] - rx_rp[1:0]));
    end
  end
`endif
endmodule
