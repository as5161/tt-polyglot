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

  wire [2:0] tx_raddr = join_tx ? tx_rp : {1'b0, tx_rp[1:0]};
  wire [2:0] rx_raddr = join_rx ? rx_rp : {1'b1, rx_rp[1:0]};

  assign tx_rdata = (tx_raddr == 3'd0) ? mem0 : (tx_raddr == 3'd1) ? mem1 :
                    (tx_raddr == 3'd2) ? mem2 : (tx_raddr == 3'd3) ? mem3 :
                    (tx_raddr == 3'd4) ? mem4 : (tx_raddr == 3'd5) ? mem5 :
                    (tx_raddr == 3'd6) ? mem6 : mem7;
  assign rx_rdata = (rx_raddr == 3'd0) ? mem0 : (rx_raddr == 3'd1) ? mem1 :
                    (rx_raddr == 3'd2) ? mem2 : (rx_raddr == 3'd3) ? mem3 :
                    (rx_raddr == 3'd4) ? mem4 : (rx_raddr == 3'd5) ? mem5 :
                    (rx_raddr == 3'd6) ? mem6 : mem7;

  wire do_tx_push = tx_push & ~tx_full;
  wire do_tx_pop  = tx_pop  & ~tx_empty;
  wire do_rx_push = rx_push & ~rx_full;
  wire do_rx_pop  = rx_pop  & ~rx_empty;

  wire [2:0] tx_waddr = join_tx ? tx_wp : {1'b0, tx_wp[1:0]};
  wire [2:0] rx_waddr = join_rx ? rx_wp : {1'b1, rx_wp[1:0]};

  always @(posedge clk) begin
    if (do_tx_push) begin
      case (tx_waddr)
        3'd0: mem0 <= tx_wdata;
        3'd1: mem1 <= tx_wdata;
        3'd2: mem2 <= tx_wdata;
        3'd3: mem3 <= tx_wdata;
        3'd4: mem4 <= tx_wdata;
        3'd5: mem5 <= tx_wdata;
        3'd6: mem6 <= tx_wdata;
        default: mem7 <= tx_wdata;
      endcase
    end
    if (do_rx_push) begin
      case (rx_waddr)
        3'd0: mem0 <= rx_wdata;
        3'd1: mem1 <= rx_wdata;
        3'd2: mem2 <= rx_wdata;
        3'd3: mem3 <= rx_wdata;
        3'd4: mem4 <= rx_wdata;
        3'd5: mem5 <= rx_wdata;
        3'd6: mem6 <= rx_wdata;
        default: mem7 <= rx_wdata;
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
endmodule