(* Independent Hardcaml (HC-1) implementation of tt_um_polyglot (src/project.v).
 * Matches src/project.v port-for-port and cycle-for-cycle.
 * SPDX-License-Identifier: Apache-2.0
 *)
open Hardcaml
open Signal

module I = struct
  type 'a t =
    { ui_in  : 'a [@bits 8]
    ; uio_in : 'a [@bits 8]
    ; ena    : 'a [@bits 1]
    ; clk    : 'a [@bits 1]
    ; rst_n  : 'a [@bits 1]
    }
  [@@deriving hardcaml]
end

module O = struct
  type 'a t =
    { uo_out  : 'a [@bits 8]
    ; uio_out : 'a [@bits 8]
    ; uio_oe  : 'a [@bits 8]
    }
  [@@deriving hardcaml]
end

let sel x hi lo =
  concat_msb (List.init (hi - lo + 1) (fun k -> bit x (hi - k)))

let create (i : _ I.t) : _ O.t =
  let _unused_ena = i.ena in
  let spec_ctl =
    Reg_spec.override
      ~reset_edge:Edge.Falling
      (Reg_spec.create ~clock:i.clk ~reset:i.rst_n ())
  in

  (* 2-flop input synchronisers; ui_s0/ui_s1 reset to 8'hE0 *)
  let mask_e0 = concat_msb [ ones 3; zero 5 ] in
  let ui_s0_raw = reg spec_ctl (i.ui_in ^: mask_e0) -- "ui_s0_raw" in
  let ui_s0     = (ui_s0_raw ^: mask_e0) -- "ui_s0" in
  let ui_s1_raw = reg spec_ctl (ui_s0 ^: mask_e0) -- "ui_s1_raw" in
  let ui_s1     = (ui_s1_raw ^: mask_e0) -- "ui_s1" in

  let uio_s0 = reg spec_ctl i.uio_in -- "uio_s0" in
  let uio_s1 = reg spec_ctl uio_s0   -- "uio_s1" in

  let rd_msb_w = wire 1 in
  let rd_d23_w = wire 1 in

  let u_host =
    Instantiation.create
      ~name:"pg_host_spi"
      ~instance:"u_host"
      ~inputs:
        [ "clk", i.clk
        ; "rst_n", i.rst_n
        ; "cs_n", bit ui_s1 7
        ; "sck", bit ui_s1 6
        ; "mosi", bit ui_s1 5
        ; "rd_msb", rd_msb_w
        ; "rd_d23", rd_d23_w
        ]
      ~outputs:
        [ "miso", 1
        ; "hw_en", 1
        ; "hr_en", 1
        ; "hr_peek", 1
        ; "haddr", 15
        ; "hwdata", 24
        ; "sh_ld", 1
        ; "sh_shift", 1
        ; "sh_clr", 1
        ]
      ()
  in
  let miso     = Instantiation.output u_host "miso" in
  let hw_en    = Instantiation.output u_host "hw_en" in
  let hr_en    = Instantiation.output u_host "hr_en" in
  let hr_peek  = Instantiation.output u_host "hr_peek" in
  let haddr    = Instantiation.output u_host "haddr" in
  let hwdata   = Instantiation.output u_host "hwdata" in
  let sh_ld    = Instantiation.output u_host "sh_ld" in
  let sh_shift = Instantiation.output u_host "sh_shift" in
  let sh_clr   = Instantiation.output u_host "sh_clr" in

  let pout_w = wire 16 in
  let pins = concat_msb [ zero 8; ui_s1; miso; sel pout_w 14 8; uio_s1 ] in

  let u_cluster =
    Instantiation.create
      ~name:"pg_cluster"
      ~instance:"u_cluster"
      ~inputs:
        [ "clk", i.clk
        ; "rst_n", i.rst_n
        ; "hw_en", hw_en
        ; "hr_en", hr_en
        ; "hr_peek", hr_peek
        ; "haddr", haddr
        ; "hwdata", hwdata
        ; "sh_ld", sh_ld
        ; "sh_shift", sh_shift
        ; "sh_clr", sh_clr
        ; "pins_in", pins
        ]
      ~outputs:
        [ "hrdata", 24
        ; "rd_msb", 1
        ; "rd_d23", 1
        ; "pout", 16
        ; "poe", 16
        ]
      ()
  in
  let _unused_hrdata = Instantiation.output u_cluster "hrdata" in
  rd_msb_w <== Instantiation.output u_cluster "rd_msb";
  rd_d23_w <== Instantiation.output u_cluster "rd_d23";
  pout_w   <== Instantiation.output u_cluster "pout";
  let poe = Instantiation.output u_cluster "poe" in

  { O.uo_out  = concat_msb [ miso; sel pout_w 14 8 ]
  ; uio_out = sel pout_w 7 0
  ; uio_oe  = sel poe 7 0
  }
