// Formal check of the pin-state retiming in pg_cluster.v (v2.2).
//
// Old: one shared register,  pout <= merge(pout, writes)   (writes from 4 cores)
// New: per-core write registers wq <= writes, pin state pst <= pout,
//      pout = merge(pst, wq)  (combinational)
// merge(p, w) applies the cores' (mask, value) writes in index order, so the
// highest core index wins.  The core guarantees value & ~mask == 0.
//
// Claim: the two pout/poe outputs are equal on every cycle, for any write
// sequence and any reset.  k-induction proves it for all time (1-inductive).
//
// SPDX-License-Identifier: Apache-2.0
`default_nettype none
module pg_pinmerge_retime #(parameter NC = 4) (
    input wire              clk,
    input wire              rst_n,
    input wire [16*NC-1:0]  pvm, pvv, pdm, pdv
);
  integer i;

  // ---------------------------------------------------------------- old
  reg [15:0] o_pout, o_poe;
  reg [15:0] o_npout, o_npoe;
  always @* begin
    o_npout = o_pout;
    o_npoe  = o_poe;
    for (i = 0; i < NC; i = i + 1) begin
      o_npout = (o_npout & ~pvm[16*i +: 16]) | (pvv[16*i +: 16] & pvm[16*i +: 16]);
      o_npoe  = (o_npoe  & ~pdm[16*i +: 16]) | (pdv[16*i +: 16] & pdm[16*i +: 16]);
    end
  end
  always @(posedge clk or negedge rst_n)
    if (!rst_n) begin o_pout <= 16'h0; o_poe <= 16'h0; end
    else begin o_pout <= o_npout; o_poe <= o_npoe; end

  // ---------------------------------------------------------------- new
  reg [15:0] pst, dst;
  reg [15:0] wq_pvm [0:NC-1];
  reg [15:0] wq_pvv [0:NC-1];
  reg [15:0] wq_pdm [0:NC-1];
  reg [15:0] wq_pdv [0:NC-1];
  reg [15:0] pout, poe;
  genvar w;
  generate
    for (w = 0; w < NC; w = w + 1) begin : g_wq
      always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
          wq_pvm[w] <= 16'h0; wq_pvv[w] <= 16'h0; wq_pdm[w] <= 16'h0; wq_pdv[w] <= 16'h0;
        end else begin
          wq_pvm[w] <= pvm[16*w +: 16];
          wq_pvv[w] <= pvv[16*w +: 16];
          wq_pdm[w] <= pdm[16*w +: 16];
          wq_pdv[w] <= pdv[16*w +: 16];
        end
      end
    end
  endgenerate
  always @* begin
    pout = pst;
    poe  = dst;
`ifdef BUG_ORDER
    for (i = NC - 1; i >= 0; i = i - 1) begin   // planted bug: lowest index wins
`else
    for (i = 0; i < NC; i = i + 1) begin
`endif
      pout = (pout & ~wq_pvm[i]) | wq_pvv[i];
      poe  = (poe  & ~wq_pdm[i]) | wq_pdv[i];
    end
  end
  always @(posedge clk or negedge rst_n)
    if (!rst_n) begin pst <= 16'h0; dst <= 16'h0; end
`ifdef BUG_HOLD
    else begin pst <= pst; dst <= poe; end      // planted bug: pin state not updated
`else
    else begin pst <= pout; dst <= poe; end
`endif

`ifdef FORMAL
  // pg_core: pv_val = (s_vv & s_vm) | (m_vv & m_vm & ~s_vm), pv_mask = m_vm | s_vm
  // (same for pd_*), so the value is zero outside the mask.
  always @* begin
    assume ((pvv & ~pvm) == 0);
    assume ((pdv & ~pdm) == 0);
  end
  reg init = 1'b1;
  always @(posedge clk) init <= 1'b0;
  always @* if (init) assume (!rst_n);
  always @* begin
    assert (pout == o_pout);
    assert (poe  == o_poe);
  end
`endif
endmodule
