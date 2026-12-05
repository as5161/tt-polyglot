(* Independent Hardcaml (HC-1) implementation of pg_fifo (depth 4, W=16).
 * Matches src/pg_fifo.v port-for-port and cycle-for-cycle, including
 * async active-low reset on rp/wp/cnt and unreset storage flops mem0..3.
 * SPDX-License-Identifier: Apache-2.0
 *)
open Hardcaml
open Signal

module I = struct
  type 'a t =
    { clk   : 'a [@bits 1]
    ; rst_n : 'a [@bits 1]
    ; clr   : 'a [@bits 1]
    ; push  : 'a [@bits 1]
    ; wdata : 'a [@bits 16]
    ; pop   : 'a [@bits 1]
    }
  [@@deriving hardcaml]
end

module O = struct
  type 'a t =
    { rdata : 'a [@bits 16]
    ; empty : 'a [@bits 1]
    ; full  : 'a [@bits 1]
    ; level : 'a [@bits 3]
    }
  [@@deriving hardcaml]
end

let create (i : _ I.t) : _ O.t =
  (* Async active-low reset for control registers (matches always @(posedge clk or negedge rst_n)) *)
  let spec_ctl =
    Reg_spec.override
      ~reset_edge:Edge.Falling
      (Reg_spec.create ~clock:i.clk ~reset:i.rst_n ())
  in
  (* Unreset clock-only spec for storage flops (matches always @(posedge clk)) *)
  let spec_mem = Reg_spec.create ~clock:i.clk () in

  let rp_w  = wire 2 in
  let wp_w  = wire 2 in
  let cnt_w = wire 3 in

  let empty   = cnt_w ==:. 0 in
  let full    = cnt_w ==:. 4 in
  let do_push = i.push &: ~:full in
  let do_pop  = i.pop  &: ~:empty in

  let mem =
    Array.init 4 (fun idx ->
      reg spec_mem ~enable:(do_push &: (wp_w ==:. idx)) i.wdata
      -- Printf.sprintf "mem%d" idx)
  in

  let wp_next  = mux2 i.clr (zero 2) (mux2 do_push (wp_w +:. 1) wp_w) in
  let rp_next  = mux2 i.clr (zero 2) (mux2 do_pop  (rp_w +:. 1) rp_w) in
  let cnt_next =
    mux2 i.clr (zero 3)
      (cnt_w +: concat_msb [ zero 2; do_push ] -: concat_msb [ zero 2; do_pop ])
  in

  rp_w  <== (reg spec_ctl rp_next  -- "rp");
  wp_w  <== (reg spec_ctl wp_next  -- "wp");
  cnt_w <== (reg spec_ctl cnt_next -- "cnt");

  let rdata = mux rp_w (Array.to_list mem) in
  { O.rdata; empty; full; level = cnt_w }
