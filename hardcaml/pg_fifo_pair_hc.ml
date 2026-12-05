(* Independent Hardcaml (HC-1) implementation of pg_fifo_pair (4+4 / 8-TX / 8-RX, W=16).
 * Matches src/pg_fifo.v port-for-port and cycle-for-cycle, including
 * async active-low reset on pointers/counters and unreset storage flops mem0..7.
 * SPDX-License-Identifier: Apache-2.0
 *)
open Hardcaml
open Signal

module I = struct
  type 'a t =
    { clk       : 'a [@bits 1]
    ; rst_n     : 'a [@bits 1]
    ; clr       : 'a [@bits 1]
    ; join_mode : 'a [@bits 2]
    ; tx_push   : 'a [@bits 1]
    ; tx_wdata  : 'a [@bits 16]
    ; tx_pop    : 'a [@bits 1]
    ; rx_push   : 'a [@bits 1]
    ; rx_wdata  : 'a [@bits 16]
    ; rx_pop    : 'a [@bits 1]
    }
  [@@deriving hardcaml]
end

module O = struct
  type 'a t =
    { tx_rdata : 'a [@bits 16]
    ; tx_empty : 'a [@bits 1]
    ; tx_full  : 'a [@bits 1]
    ; tx_level : 'a [@bits 3]
    ; rx_rdata : 'a [@bits 16]
    ; rx_empty : 'a [@bits 1]
    ; rx_full  : 'a [@bits 1]
    ; rx_level : 'a [@bits 3]
    }
  [@@deriving hardcaml]
end

let create (i : _ I.t) : _ O.t =
  let spec_ctl =
    Reg_spec.override
      ~reset_edge:Edge.Falling
      (Reg_spec.create ~clock:i.clk ~reset:i.rst_n ())
  in
  let spec_mem = Reg_spec.create ~clock:i.clk () in

  let join_tx = i.join_mode ==:. 1 in
  let join_rx = i.join_mode ==:. 2 in

  let tx_rp_w  = wire 3 in
  let tx_wp_w  = wire 3 in
  let tx_cnt_w = wire 4 in
  let rx_rp_w  = wire 3 in
  let rx_wp_w  = wire 3 in
  let rx_cnt_w = wire 4 in

  let tx_empty = mux2 join_rx vdd (tx_cnt_w ==:. 0) in
  let tx_full  = mux2 join_rx vdd (mux2 join_tx (tx_cnt_w ==:. 8) (tx_cnt_w ==:. 4)) in
  let tx_level = mux2 join_rx (zero 3) (mux2 (msb tx_cnt_w) (ones 3) (lsbs tx_cnt_w)) in

  let rx_empty = mux2 join_tx vdd (rx_cnt_w ==:. 0) in
  let rx_full  = mux2 join_tx vdd (mux2 join_rx (rx_cnt_w ==:. 8) (rx_cnt_w ==:. 4)) in
  let rx_level = mux2 join_tx (zero 3) (mux2 (msb rx_cnt_w) (ones 3) (lsbs rx_cnt_w)) in

  let do_tx_push = i.tx_push &: ~:tx_full in
  let do_tx_pop  = i.tx_pop  &: ~:tx_empty in
  let do_rx_push = i.rx_push &: ~:rx_full in
  let do_rx_pop  = i.rx_pop  &: ~:rx_empty in

  (* Bank A (mem0..3): owned by RX in join_rx, otherwise TX *)
  let ba_raddr = mux2 join_rx (lsbs rx_rp_w) (lsbs tx_rp_w) in
  let ba_waddr = mux2 join_rx (lsbs rx_wp_w) (lsbs tx_wp_w) in
  let ba_wdata = mux2 join_rx i.rx_wdata i.tx_wdata in
  let ba_we =
    mux2 join_rx
      (do_rx_push &: ~:(msb rx_wp_w))
      (do_tx_push &: (~:join_tx |: ~:(msb tx_wp_w)))
  in

  (* Bank B (mem4..7): owned by TX in join_tx, otherwise RX *)
  let bb_raddr = mux2 join_tx (lsbs tx_rp_w) (lsbs rx_rp_w) in
  let bb_waddr = mux2 join_tx (lsbs tx_wp_w) (lsbs rx_wp_w) in
  let bb_wdata = mux2 join_tx i.tx_wdata i.rx_wdata in
  let bb_we =
    mux2 join_tx
      (do_tx_push &: msb tx_wp_w)
      (do_rx_push &: (~:join_rx |: msb rx_wp_w))
  in

  let mem_a =
    Array.init 4 (fun idx ->
      reg spec_mem ~enable:(ba_we &: (ba_waddr ==:. idx)) ba_wdata
      -- Printf.sprintf "mem%d" idx)
  in
  let mem_b =
    Array.init 4 (fun idx ->
      reg spec_mem ~enable:(bb_we &: (bb_waddr ==:. idx)) bb_wdata
      -- Printf.sprintf "mem%d" (idx + 4))
  in

  let ba_rdata = mux ba_raddr (Array.to_list mem_a) in
  let bb_rdata = mux bb_raddr (Array.to_list mem_b) in

  let tx_rdata = mux2 (join_tx &: msb tx_rp_w) bb_rdata ba_rdata in
  let rx_rdata = mux2 (join_rx &: ~:(msb rx_rp_w)) ba_rdata bb_rdata in

  let tx_wp_inc = mux2 join_tx (tx_wp_w +:. 1) (concat_msb [ gnd; lsbs tx_wp_w +:. 1 ]) in
  let tx_rp_inc = mux2 join_tx (tx_rp_w +:. 1) (concat_msb [ gnd; lsbs tx_rp_w +:. 1 ]) in
  let tx_wp_next = mux2 i.clr (zero 3) (mux2 do_tx_push tx_wp_inc tx_wp_w) in
  let tx_rp_next = mux2 i.clr (zero 3) (mux2 do_tx_pop  tx_rp_inc tx_rp_w) in
  let tx_cnt_next =
    mux2 i.clr (zero 4)
      (tx_cnt_w +: concat_msb [ zero 3; do_tx_push ] -: concat_msb [ zero 3; do_tx_pop ])
  in

  let rx_wp_inc = mux2 join_rx (rx_wp_w +:. 1) (concat_msb [ gnd; lsbs rx_wp_w +:. 1 ]) in
  let rx_rp_inc = mux2 join_rx (rx_rp_w +:. 1) (concat_msb [ gnd; lsbs rx_rp_w +:. 1 ]) in
  let rx_wp_next = mux2 i.clr (zero 3) (mux2 do_rx_push rx_wp_inc rx_wp_w) in
  let rx_rp_next = mux2 i.clr (zero 3) (mux2 do_rx_pop  rx_rp_inc rx_rp_w) in
  let rx_cnt_next =
    mux2 i.clr (zero 4)
      (rx_cnt_w +: concat_msb [ zero 3; do_rx_push ] -: concat_msb [ zero 3; do_rx_pop ])
  in

  tx_rp_w  <== (reg spec_ctl tx_rp_next  -- "tx_rp");
  tx_wp_w  <== (reg spec_ctl tx_wp_next  -- "tx_wp");
  tx_cnt_w <== (reg spec_ctl tx_cnt_next -- "tx_cnt");
  rx_rp_w  <== (reg spec_ctl rx_rp_next  -- "rx_rp");
  rx_wp_w  <== (reg spec_ctl rx_wp_next  -- "rx_wp");
  rx_cnt_w <== (reg spec_ctl rx_cnt_next -- "rx_cnt");

  { O.tx_rdata; tx_empty; tx_full; tx_level; rx_rdata; rx_empty; rx_full; rx_level }
