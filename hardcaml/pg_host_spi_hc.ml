(* Independent Hardcaml (HC-1) implementation of pg_host_spi.
 * Matches src/pg_host_spi.v port-for-port and cycle-for-cycle.
 * SPDX-License-Identifier: Apache-2.0
 *)
open Hardcaml
open Signal

module I = struct
  type 'a t =
    { clk    : 'a [@bits 1]
    ; rst_n  : 'a [@bits 1]
    ; cs_n   : 'a [@bits 1]
    ; sck    : 'a [@bits 1]
    ; mosi   : 'a [@bits 1]
    ; rd_msb : 'a [@bits 1]
    ; rd_d23 : 'a [@bits 1]
    }
  [@@deriving hardcaml]
end

module O = struct
  type 'a t =
    { miso     : 'a [@bits 1]
    ; hw_en    : 'a [@bits 1]
    ; hr_en    : 'a [@bits 1]
    ; hr_peek  : 'a [@bits 1]
    ; haddr    : 'a [@bits 15]
    ; hwdata   : 'a [@bits 24]
    ; sh_ld    : 'a [@bits 1]
    ; sh_shift : 'a [@bits 1]
    ; sh_clr   : 'a [@bits 1]
    }
  [@@deriving hardcaml]
end

let sel x hi lo =
  concat_msb (List.init (hi - lo + 1) (fun k -> bit x (hi - k)))

let create (i : _ I.t) : _ O.t =
  let spec_ctl =
    Reg_spec.override
      ~reset_edge:Edge.Falling
      (Reg_spec.create ~clock:i.clk ~reset:i.rst_n ())
  in

  let sck_q_w      = wire 1 in
  let bitcnt_w     = wire 5 in
  let hdr_raw      = wire 1 in
  let hdr_w        = ~:hdr_raw -- "hdr" in
  let wr_w         = wire 1 in
  let addr_w       = wire 15 in
  let waddr_w      = wire 15 in
  let shin_w       = wire 23 in
  let rd_req_w     = wire 1 in
  let rd_next_w    = wire 1 in
  let peek_valid_w = wire 1 in
  let hw_en_w      = wire 1 in
  let hr_en_w      = wire 1 in
  let hwdata_w     = wire 24 in

  let rise     = i.sck &: ~:sck_q_w &: ~:(i.cs_n) in
  let shin_n   = concat_msb [ shin_w; i.mosi ] in
  let is_fifo  = (sel addr_w 14 8 ==:. 0) &: (sel addr_w 7 5 ==:. 4) &: (sel addr_w 2 0 ==:. 5) in
  let addr_inc = mux2 is_fifo addr_w (addr_w +:. 1) in

  let hdr_done  = rise &: hdr_w &: (bitcnt_w ==:. 15) in
  let data_done = rise &: ~:hdr_w &: (bitcnt_w ==:. 23) in
  let wr_done   = data_done &: wr_w in
  let rd_done   = data_done &: ~:wr_w in

  let sck_q_next = i.sck in
  let bitcnt_rise =
    mux2 hdr_w
      (mux2 (bitcnt_w ==:. 15) (zero 5) (bitcnt_w +:. 1))
      (mux2 (bitcnt_w ==:. 23) (zero 5) (bitcnt_w +:. 1))
  in
  let bitcnt_next = mux2 i.cs_n (zero 5) (mux2 rise bitcnt_rise bitcnt_w) in
  let hdr_next    = mux2 i.cs_n vdd (mux2 hdr_done gnd hdr_w) in
  let wr_next     = mux2 hdr_done (bit shin_n 15) wr_w in
  let addr_next   = mux2 hdr_done (sel shin_n 14 0) (mux2 data_done addr_inc addr_w) in
  let waddr_next  = mux2 wr_done addr_w waddr_w in
  let shin_next   = mux2 rise (sel shin_n 22 0) shin_w in
  let rd_req_next = mux2 i.cs_n gnd rd_next_w in
  let rd_next_next =
    mux2 i.cs_n gnd
      (mux2 hdr_done (~:(bit shin_n 15))
         (mux2 rd_done vdd gnd))
  in
  let pv_0 = mux2 (rd_req_w &: ~:hdr_w) (is_fifo &: i.rd_d23) peek_valid_w in
  let peek_valid_next = mux2 i.cs_n gnd (mux2 rd_done gnd pv_0) in
  let hw_en_next  = wr_done in
  let hr_en_next  = mux2 rd_done peek_valid_w gnd in
  let hwdata_next = mux2 wr_done shin_n hwdata_w in

  sck_q_w      <== (reg spec_ctl sck_q_next      -- "sck_q");
  bitcnt_w     <== (reg spec_ctl bitcnt_next     -- "bitcnt");
  hdr_raw      <== (reg spec_ctl (~:hdr_next)    -- "hdr_raw");
  wr_w         <== (reg spec_ctl wr_next         -- "wr");
  addr_w       <== (reg spec_ctl addr_next       -- "addr");
  waddr_w      <== (reg spec_ctl waddr_next      -- "waddr");
  shin_w       <== (reg spec_ctl shin_next       -- "shin");
  rd_req_w     <== (reg spec_ctl rd_req_next     -- "rd_req");
  rd_next_w    <== (reg spec_ctl rd_next_next    -- "rd_next");
  peek_valid_w <== (reg spec_ctl peek_valid_next -- "peek_valid");
  hw_en_w      <== reg spec_ctl hw_en_next;
  hr_en_w      <== reg spec_ctl hr_en_next;
  hwdata_w     <== reg spec_ctl hwdata_next;

  { O.miso     = i.rd_msb
  ; hw_en      = hw_en_w
  ; hr_en      = hr_en_w
  ; hr_peek    = rd_next_w
  ; haddr      = mux2 hw_en_w waddr_w addr_w
  ; hwdata     = hwdata_w
  ; sh_ld      = rd_req_w &: ~:hdr_w
  ; sh_shift   = rise
  ; sh_clr     = i.cs_n
  }
