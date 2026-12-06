(* Independent Hardcaml (HC-1) implementation of pg_core (parameterized by AW and EXT_IR).
 * Matches src/pg_core.v port-for-port and cycle-for-cycle.
 * SPDX-License-Identifier: Apache-2.0
 *)
open Hardcaml
open Signal

(* Version-safe bit slicing & barrel shifters *)
let sel x hi lo =
  concat_msb (List.init (hi - lo + 1) (fun k -> bit x (hi - k)))

let bits_of x w = List.init w (fun k -> bit x k)

let shl16 x amt4 =
  let a0 = mux2 (bit amt4 0) (sll x 1) x in
  let a1 = mux2 (bit amt4 1) (sll a0 2) a0 in
  let a2 = mux2 (bit amt4 2) (sll a1 4) a1 in
  mux2 (bit amt4 3) (sll a2 8) a2

let shr16 x amt4 =
  let a0 = mux2 (bit amt4 0) (srl x 1) x in
  let a1 = mux2 (bit amt4 1) (srl a0 2) a0 in
  let a2 = mux2 (bit amt4 2) (srl a1 4) a1 in
  mux2 (bit amt4 3) (srl a2 8) a2

let shr16_5 x amt5 =
  mux2 (bit amt5 4) (zero 16) (shr16 x (sel amt5 3 0))

let shl16_5 x amt5 =
  mux2 (bit amt5 4) (zero 16) (shl16 x (sel amt5 3 0))

let rotl32 v s =
  let step acc k =
    let sh = 1 lsl k in
    let rot = concat_msb [ sel acc (31 - sh) 0; sel acc 31 (32 - sh) ] in
    mux2 (bit s k) rot acc
  in
  step (step (step (step (step v 0) 1) 2) 3) 4

let rotr32 v s =
  let step acc k =
    let sh = 1 lsl k in
    let rot = concat_msb [ sel acc (sh - 1) 0; sel acc 31 sh ] in
    mux2 (bit s k) rot acc
  in
  step (step (step (step (step v 0) 1) 2) 3) 4

let mask16 n5 =
  let one16 = concat_msb [ zero 15; vdd ] in
  mux2 (bit n5 4) (ones 16) (shl16 one16 (sel n5 3 0) -:. 1)

let rev16 v =
  concat_msb (List.init 16 (fun k -> bit v k))

let onehot8 idx3 =
  concat_msb (List.init 8 (fun k -> idx3 ==:. (7 - k)))

let pg_predecode w =
  let op = sel w 23 20 in
  let sh = zero 4 -: sel w 3 0 in
  concat_msb
    [ op ==:. 7
    ; op ==:. 5
    ; op ==:. 4
    ; op ==:. 3
    ; op ==:. 2
    ; sel sh 3 1
    ]

let crc_step c b refl wide poly =
  let c16 = sel c 15 0 in
  let p16 = sel poly 15 0 in
  let w_refl =
    let fb = bit c 0 ^: b in
    srl c 1 ^: mux2 fb poly (zero 32)
  in
  let w_norm =
    let fb = bit c 31 ^: b in
    sll c 1 ^: mux2 fb poly (zero 32)
  in
  let n_refl =
    let fb = bit c 0 ^: b in
    concat_msb [ zero 16; srl c16 1 ^: mux2 fb p16 (zero 16) ]
  in
  let n_norm =
    let fb = bit c 15 ^: b in
    concat_msb [ zero 16; sll c16 1 ^: mux2 fb p16 (zero 16) ]
  in
  mux2 wide (mux2 refl w_refl w_norm) (mux2 refl n_refl n_norm)

module Make (P : sig
  val aw : int
  val ext_ir : bool
end) = struct
  module I = struct
    type 'a t =
      { clk         : 'a [@bits 1]
      ; rst_n       : 'a [@bits 1]
      ; tick        : 'a [@bits 1]
      ; exec_valid  : 'a [@bits 1]
      ; exec_instr  : 'a [@bits 24]
      ; imem_next   : 'a [@bits 24]
      ; imem_pd     : 'a [@bits 8]
      ; pc_we       : 'a [@bits 1]
      ; pc_wdata    : 'a [@bits P.aw]
      ; restart     : 'a [@bits 1]
      ; wrap_bot    : 'a [@bits P.aw]
      ; wrap_top    : 'a [@bits P.aw]
      ; jmp_pin     : 'a [@bits 5]
      ; side_pindir : 'a [@bits 1]
      ; od          : 'a [@bits 1]
      ; out_dir     : 'a [@bits 1]
      ; in_dir      : 'a [@bits 1]
      ; autopull    : 'a [@bits 1]
      ; autopush    : 'a [@bits 1]
      ; pull_th_f   : 'a [@bits 5]
      ; push_th_f   : 'a [@bits 5]
      ; crc_src     : 'a [@bits 2]
      ; crc_reflect : 'a [@bits 1]
      ; crc_wide    : 'a [@bits 1]
      ; crc_poly    : 'a [@bits 16]
      ; crc_poly_hi : 'a [@bits 16]
      ; lc_mode     : 'a [@bits 2]
      ; lc_pol      : 'a [@bits 1]
      ; lc_diff     : 'a [@bits 1]
      ; lc_stuff    : 'a [@bits 3]
      ; out_base    : 'a [@bits 5]
      ; out_cnt     : 'a [@bits 5]
      ; set_base    : 'a [@bits 5]
      ; set_cnt     : 'a [@bits 4]
      ; in_base     : 'a [@bits 5]
      ; side_base   : 'a [@bits 5]
      ; side_cnt    : 'a [@bits 2]
      ; pins        : 'a [@bits 32]
      ; flags       : 'a [@bits 8]
      ; time_i      : 'a [@bits 16]
      ; tx_empty    : 'a [@bits 1]
      ; tx_data     : 'a [@bits 16]
      ; tx_level    : 'a [@bits 3]
      ; rx_full     : 'a [@bits 1]
      ; rx_level    : 'a [@bits 3]
      }
    [@@deriving hardcaml]
  end

  module O = struct
    type 'a t =
      { exec_done : 'a [@bits 1]
      ; pc_o      : 'a [@bits P.aw]
      ; pc_next   : 'a [@bits P.aw]
      ; tx_pop    : 'a [@bits 1]
      ; rx_push   : 'a [@bits 1]
      ; rx_data   : 'a [@bits 16]
      ; pv_mask   : 'a [@bits 32]
      ; pv_val    : 'a [@bits 32]
      ; pd_mask   : 'a [@bits 32]
      ; pd_val    : 'a [@bits 32]
      ; flag_set  : 'a [@bits 8]
      ; flag_clr  : 'a [@bits 8]
      ; x_o       : 'a [@bits 16]
      ; y_o       : 'a [@bits 16]
      ; crc_o     : 'a [@bits 16]
      ; crc_hi_o  : 'a [@bits 16]
      ; lc_err_o  : 'a [@bits 1]
      }
    [@@deriving hardcaml]
  end

  let create (i : _ I.t) : _ O.t =
    let spec_ctl =
      Reg_spec.override
        ~reset_edge:Edge.Falling
        (Reg_spec.create ~clock:i.clk ~reset:i.rst_n ())
    in

    let pc_w      = wire P.aw in
    let x_w       = wire 16 in
    let y_w       = wire 16 in
    let isr_w     = wire 16 in
    let osr_w     = wire 16 in
    let crc_w     = wire 32 in
    let isr_cnt_w = wire 5 in
    let osr_cnt_raw = wire 5 in
    let osr_cnt_w = concat_msb [ ~:(msb osr_cnt_raw); lsbs osr_cnt_raw ] -- "osr_cnt" in
    let dly_w     = wire 5 in
    let lc_prev_w = wire 1 in
    let lc_half_w = wire 1 in
    let lc_err_w  = wire 1 in
    let lc_run_w  = wire 3 in

    (* Decode *)
    let ir, pd =
      if P.ext_ir then
        ( mux2 i.exec_valid i.exec_instr i.imem_next
        , mux2 i.exec_valid (pg_predecode i.exec_instr) i.imem_pd )
      else
        let ir_q_w = reg spec_ctl i.imem_next -- "ir_q" in
        ( mux2 i.exec_valid i.exec_instr ir_q_w
        , mux2 i.exec_valid (pg_predecode i.exec_instr) (pg_predecode ir_q_w) )
    in
    let op      = sel ir 23 20 in
    let side_en = bit ir 19 in
    let side_v  = sel ir 18 16 in
    let idly    = sel ir 15 11 in
    let a       = sel ir 10 0 in
    let f3      = sel a 10 8 in
    let a30     = sel a 3 0 in
    let nbits   = mux2 (a30 ==:. 0) (concat_msb [ vdd; zero 4 ]) (concat_msb [ gnd; a30 ]) in
    let sh16    = concat_msb [ sel pd 2 0; bit a 0 ] in
    let nm1     = ~:sh16 in
    let mask_n  = shr16 (ones 16) sh16 in

    let is_in   = bit pd 3 in
    let is_out  = bit pd 4 in
    let is_pp   = bit pd 5 in
    let is_mov  = bit pd 6 in
    let is_set  = bit pd 7 in
    let is_jmp  = op ==:. 0 in
    let is_wait = op ==:. 1 in
    let is_flag = op ==:. 6 in
    let is_add  = op ==:. 8 in

    let go = i.exec_valid |: (i.tick &: (dly_w ==:. 0)) in

    let c16_5   = concat_msb [ vdd; zero 4 ] in
    let pull_th = mux2 (i.pull_th_f ==:. 0) c16_5 i.pull_th_f in
    let push_th = mux2 (i.push_th_f ==:. 0) c16_5 i.push_th_f in

    let rin    = rotr32 i.pins i.in_base in
    let osre   = osr_cnt_w >=: pull_th in
    let status = concat_msb [ i.flags; zero 2; i.rx_level; i.tx_level ] in

    (* Shared datapath: IN *)
    let in_src =
      mux f3
        [ sel rin 15 0; x_w; y_w; zero 16; isr_w; osr_w; sel crc_w 15 0; i.time_i ]
    in
    let idata = in_src &: mask_n in
    let isr_sh =
      mux2 i.in_dir
        (shl16 (sll isr_w 1) nm1 |: idata)
        (shr16 (srl isr_w 1) nm1 |: shl16 in_src sh16)
    in
    let cnt_sum_6 = concat_msb [ gnd; isr_cnt_w ] +: concat_msb [ gnd; nbits ] in
    let cnt_sum   = mux2 (cnt_sum_6 >:. 16) c16_5 (isr_cnt_w +: nbits) in
    let ap_e      = concat_msb [ gnd; push_th ] -: concat_msb [ gnd; isr_cnt_w ] -:. 1 in
    let ap_ok     = ~:(bit push_th 4 &: (sel push_th 3 0 <>:. 0)) in
    let ap_hit    = ap_ok &: (bit ap_e 5 |: (~:(bit ap_e 4) &: (nm1 >=: sel ap_e 3 0))) in

    (* Shared datapath: OUT *)
    let refill    = i.autopull &: osre &: ~:(i.tx_empty) in
    let out_stall = i.autopull &: osre &: i.tx_empty in
    let osr_src   = mux2 refill i.tx_data osr_w in
    let osr_csrc  = mux2 refill (zero 5) osr_cnt_w in
    let odata     = mux2 i.out_dir (shr16 osr_src sh16) (osr_src &: mask_n) in
    let osr_sh    = mux2 i.out_dir (shl16 (sll osr_src 1) nm1) (shr16 (srl osr_src 1) nm1) in
    let osr_csum6 = concat_msb [ gnd; osr_csrc ] +: concat_msb [ gnd; nbits ] in
    let osr_csum  = mux2 (osr_csum6 >:. 16) c16_5 (osr_csrc +: nbits) in

    (* Universal PHY Line-Code & Stuffing Unit *)
    let lc_en       = (i.lc_mode <>:. 0) |: (i.lc_stuff <>:. 0) |: i.lc_diff in
    let lc_1b_pins  = (a30 ==:. 1) &: (f3 ==:. 0) in
    let lc_in_act   = lc_en &: is_in &: lc_1b_pins in
    let lc_out_act  = lc_en &: is_out &: lc_1b_pins in
    let lc_stuff_en = (i.lc_stuff <>:. 0) &: ~:(bit i.lc_mode 1) in
    let lc_stf_due  = lc_stuff_en &: (lc_run_w >=: i.lc_stuff) in

    let lc_tx_raw  = mux2 i.out_dir (bit osr_src 15) (bit osr_src 0) in
    let lc_tx_ntog = lc_tx_raw <>: i.lc_pol in
    let lc_tx_m0_w = mux2 lc_stf_due (~:lc_prev_w) lc_tx_raw in
    let lc_tx_m0_h = lc_stf_due in
    let lc_tx_m0_p = lc_tx_m0_w in
    let lc_tx_m0_r =
      mux2 lc_stf_due (concat_msb [ zero 2; vdd ])
        (mux2 ((lc_run_w <>:. 0) &: (lc_tx_raw ==: lc_prev_w)) (lc_run_w +:. 1) (concat_msb [ zero 2; vdd ]))
    in
    let lc_tx_m1_w = mux2 lc_stf_due (~:lc_prev_w) (mux2 lc_tx_ntog lc_prev_w (~:lc_prev_w)) in
    let lc_tx_m1_h = lc_stf_due in
    let lc_tx_m1_p = lc_tx_m1_w in
    let lc_tx_m1_r = mux2 lc_stf_due (zero 3) (mux2 lc_tx_ntog (lc_run_w +:. 1) (zero 3)) in
    let lc_tx_m2_w = mux2 (~:lc_half_w) (lc_tx_raw ^: i.lc_pol) (~:(lc_tx_raw ^: i.lc_pol)) in
    let lc_tx_m2_h = ~:lc_half_w in
    let lc_tx_m2_nh = ~:lc_half_w in
    let lc_tx_m3_w = mux2 (~:lc_half_w) (~:lc_prev_w) (mux2 lc_tx_ntog (~:lc_prev_w) lc_prev_w) in
    let lc_tx_m3_h = ~:lc_half_w in
    let lc_tx_m3_p = lc_tx_m3_w in
    let lc_tx_m3_nh = ~:lc_half_w in

    let lc_tx_wire = mux i.lc_mode [ lc_tx_m0_w; lc_tx_m1_w; lc_tx_m2_w; lc_tx_m3_w ] in
    let lc_tx_hold = mux i.lc_mode [ lc_tx_m0_h; lc_tx_m1_h; lc_tx_m2_h; lc_tx_m3_h ] in
    let lc_tx_np   = mux i.lc_mode [ lc_tx_m0_p; lc_tx_m1_p; lc_prev_w;  lc_tx_m3_p ] in
    let lc_tx_nh   = mux i.lc_mode [ lc_half_w;  lc_half_w;  lc_tx_m2_nh; lc_tx_m3_nh ] in
    let lc_tx_nr   = mux i.lc_mode [ lc_tx_m0_r; lc_tx_m1_r; lc_run_w;   lc_run_w ] in

    let lc_out_val =
      mux2 i.lc_diff
        (concat_msb [ zero 14; ~:lc_tx_wire; lc_tx_wire ])
        (concat_msb [ zero 15; lc_tx_wire ])
    in
    let lc_osr_sh   = mux2 i.out_dir (concat_msb [ sel osr_src 14 0; gnd ]) (concat_msb [ gnd; sel osr_src 15 1 ]) in
    let lc_osr_csum = mux2 (osr_csrc ==:. 16) c16_5 (osr_csrc +:. 1) in
    let eff_out_stall = out_stall &: ~:(lc_out_act &: lc_stf_due) in

    let lc_rx_wire = bit rin 0 in
    let lc_rx_same = lc_rx_wire ==: lc_prev_w in
    let lc_rx_m0_s = lc_stf_due in
    let lc_rx_m0_p = lc_rx_wire in
    let lc_rx_m0_e = mux2 lc_stf_due (lc_err_w |: lc_rx_same) lc_err_w in
    let lc_rx_m0_r =
      mux2 lc_stf_due (concat_msb [ zero 2; vdd ])
        (mux2 ((lc_run_w <>:. 0) &: lc_rx_same) (lc_run_w +:. 1) (concat_msb [ zero 2; vdd ]))
    in
    let lc_rx_m1_b = mux2 lc_stf_due lc_rx_wire (lc_rx_same ^: i.lc_pol) in
    let lc_rx_m1_s = lc_stf_due in
    let lc_rx_m1_p = lc_rx_wire in
    let lc_rx_m1_e = mux2 lc_stf_due (lc_err_w |: lc_rx_same) lc_err_w in
    let lc_rx_m1_r = mux2 lc_stf_due (zero 3) (mux2 lc_rx_same (lc_run_w +:. 1) (zero 3)) in
    let lc_rx_m2_b = mux2 (~:lc_half_w) lc_rx_wire (lc_prev_w ^: i.lc_pol) in
    let lc_rx_m2_s = ~:lc_half_w in
    let lc_rx_m2_p = mux2 (~:lc_half_w) lc_rx_wire lc_prev_w in
    let lc_rx_m2_nh = ~:lc_half_w in
    let lc_rx_m2_e = mux2 (~:lc_half_w) lc_err_w (lc_err_w |: lc_rx_same) in
    let lc_rx_m3_b = mux2 (~:lc_half_w) lc_rx_wire ((~:lc_rx_same) ^: i.lc_pol) in
    let lc_rx_m3_s = ~:lc_half_w in
    let lc_rx_m3_p = lc_rx_wire in
    let lc_rx_m3_nh = ~:lc_half_w in
    let lc_rx_m3_e = mux2 (~:lc_half_w) (lc_err_w |: lc_rx_same) lc_err_w in

    let lc_rx_bit  = mux i.lc_mode [ lc_rx_wire; lc_rx_m1_b; lc_rx_m2_b; lc_rx_m3_b ] in
    let lc_rx_supp = mux i.lc_mode [ lc_rx_m0_s; lc_rx_m1_s; lc_rx_m2_s; lc_rx_m3_s ] in
    let lc_rx_np   = mux i.lc_mode [ lc_rx_m0_p; lc_rx_m1_p; lc_rx_m2_p; lc_rx_m3_p ] in
    let lc_rx_nh   = mux i.lc_mode [ lc_half_w;  lc_half_w;  lc_rx_m2_nh; lc_rx_m3_nh ] in
    let lc_rx_ne   = mux i.lc_mode [ lc_rx_m0_e; lc_rx_m1_e; lc_rx_m2_e; lc_rx_m3_e ] in
    let lc_rx_nr   = mux i.lc_mode [ lc_rx_m0_r; lc_rx_m1_r; lc_run_w;   lc_run_w ] in

    let lc_isr_sh  = mux2 i.in_dir (concat_msb [ sel isr_w 14 0; lc_rx_bit ]) (concat_msb [ lc_rx_bit; sel isr_w 15 1 ]) in
    let lc_cnt_sum = mux2 (isr_cnt_w ==:. 16) c16_5 (isr_cnt_w +:. 1) in
    let lc_ap_hit  = ap_ok &: (lc_cnt_sum >=: push_th) in

    (* CRC *)
    let osr_src_sh16 = mux sh16 (bits_of osr_src 16) in
    let crc_bit =
      mux2 lc_in_act lc_rx_bit
        (mux2 lc_out_act lc_tx_raw
           (mux2 is_in (bit in_src 0) (mux2 i.out_dir osr_src_sh16 (bit osr_src 0))))
    in
    let crc_out =
      crc_step crc_w crc_bit i.crc_reflect i.crc_wide (concat_msb [ i.crc_poly_hi; i.crc_poly ])
    in

    (* Right-justified push data *)
    let j_isr   = mux2 i.in_dir isr_w (shr16_5 isr_w (c16_5 -: isr_cnt_w)) in
    let fit_e   = ones 4 -: sel isr_cnt_w 3 0 in
    let in_fit  = ~:(bit isr_cnt_w 4) &: (nm1 <=: fit_e) in
    let j_in    = mux2 (i.in_dir |: ~:in_fit) isr_sh (j_isr |: shl16_5 idata isr_cnt_w) in
    let lc_j_in = mux2 (i.in_dir |: bit isr_cnt_w 4) lc_isr_sh (j_isr |: shl16 (concat_msb [ zero 15; lc_rx_bit ]) (sel isr_cnt_w 3 0)) in
    let j_out   = mux2 is_in (mux2 lc_in_act lc_j_in j_in) j_isr in

    (* Execute: JMP *)
    let jmp_pin_v = mux i.jmp_pin (bits_of i.pins 32) in
    let jmp_sel   = sel a 10 7 in
    let jmp_cond  =
      mux jmp_sel
        [ vdd
        ; x_w ==:. 0
        ; x_w <>:. 0
        ; y_w ==:. 0
        ; y_w <>:. 0
        ; x_w <>: y_w
        ; jmp_pin_v
        ; ~:osre
        ; ~:jmp_pin_v
        ; ~:(i.tx_empty)
        ; ~:(i.rx_full)
        ; gnd; gnd; gnd; gnd; gnd
        ]
    in
    let jmp_dec_x = is_jmp &: (jmp_sel ==:. 2) in
    let jmp_dec_y = is_jmp &: (jmp_sel ==:. 4) in

    (* WAIT *)
    let w_pol = bit a 10 in
    let w_pin = mux (sel a 4 0) (bits_of i.pins 32) ==: w_pol in
    let w_rin = mux (sel a 4 0) (bits_of rin 32) ==: w_pol in
    let w_flg = mux (sel a 2 0) (bits_of i.flags 8) ==: w_pol in
    let w_pat = ((sel rin 15 0 &: y_w) ==: x_w) ==: w_pol in
    let wsat  = mux (sel a 9 8) [ w_pin; w_rin; w_flg; w_pat ] in
    let wait_stall = is_wait &: ~:wsat in
    let wait_fclr  = mux2 (is_wait &: (sel a 9 8 ==:. 2) &: wsat &: w_pol) (onehot8 (sel a 2 0)) (zero 8) in

    (* IN *)
    let in_lc_ap_do    = lc_in_act &: ~:lc_rx_supp &: i.autopush &: lc_ap_hit in
    let in_lc_stall    = in_lc_ap_do &: i.rx_full in
    let in_lc_push     = in_lc_ap_do &: ~:(i.rx_full) in
    let in_norm_ap_do  = ~:lc_in_act &: i.autopush &: ap_hit in
    let in_norm_stall  = in_norm_ap_do &: i.rx_full in
    let in_norm_push   = in_norm_ap_do &: ~:(i.rx_full) in
    let in_stall       = is_in &: (in_lc_stall |: in_norm_stall) in
    let in_rx_push     = is_in &: (in_lc_push |: in_norm_push) in
    let in_crc_feed    =
      is_in &: mux2 lc_in_act
        (~:lc_rx_supp &: bit i.crc_src 1 &: ~:in_lc_stall)
        (bit i.crc_src 1 &: (nbits ==:. 1) &: ~:in_norm_stall)
    in

    (* OUT *)
    let out_tx_pop   = is_out &: mux2 lc_out_act (~:lc_tx_hold &: refill) refill in
    let out_crc_feed =
      is_out &: mux2 lc_out_act (~:lc_tx_hold &: bit i.crc_src 0) (bit i.crc_src 0 &: (nbits ==:. 1))
    in
    let out_mw_en  = is_out &: ((f3 ==:. 0) |: (f3 ==:. 4)) in
    let out_mw_dir = is_out &: (f3 ==:. 4) in

    (* PUSH / PULL *)
    let pp_pull_act = is_pp &: bit a 10 &: ~:(bit a 9 &: ~:osre) in
    let pp_pull_stall = pp_pull_act &: i.tx_empty &: bit a 8 in
    let pp_pull_pop   = pp_pull_act &: ~:(i.tx_empty) in
    let pp_pull_x     = pp_pull_act &: i.tx_empty &: ~:(bit a 8) in
    let pp_push_act   = is_pp &: ~:(bit a 10) &: ~:(bit a 9 &: (isr_cnt_w <: push_th)) in
    let pp_push_stall = pp_push_act &: i.rx_full &: bit a 8 in
    let pp_push_do    = pp_push_act &: ~:pp_push_stall in
    let pp_rx_push    = pp_push_do &: ~:(i.rx_full) in

    (* MOV *)
    let srcv =
      mux a30
        [ sel rin 15 0; x_w; y_w; zero 16; sel crc_w 15 0; i.time_i; isr_w; osr_w
        ; status; sel crc_w 31 16; zero 16; zero 16; zero 16; zero 16; zero 16; zero 16 ]
    in
    let movv =
      mux (sel a 7 6)
        [ srcv; ~:srcv; rev16 srcv; concat_msb [ sel srcv 7 0; sel srcv 15 8 ] ]
    in
    let mov_mw_en  = is_mov &: ((f3 ==:. 0) |: (f3 ==:. 4)) in
    let mov_mw_dir = is_mov &: (f3 ==:. 4) in

    (* SET *)
    let set_mw_en  = is_set &: ((f3 ==:. 0) |: (f3 ==:. 4)) in
    let set_mw_dir = is_set &: (f3 ==:. 4) in

    (* ADD *)
    let simm = concat_msb (List.init 8 (fun _ -> bit a 7) @ [ sel a 7 0 ]) in

    (* Combined pre-hold outputs *)
    let stall = wait_stall |: in_stall |: (is_out &: eff_out_stall) |: pp_pull_stall |: pp_push_stall in
    let jump_raw = (is_jmp &: jmp_cond) |: (is_out &: (f3 ==:. 5)) |: (is_mov &: (f3 ==:. 5)) in
    let jmp_target =
      if P.aw > 7 then concat_msb [ sel pc_w (P.aw - 1) 7; sel a 6 0 ]
      else sel a (P.aw - 1) 0
    in
    let jtarget =
      mux2 is_jmp jmp_target
        (mux2 is_out (sel odata (P.aw - 1) 0)
           (mux2 is_mov (sel movv (P.aw - 1) 0) (zero P.aw)))
    in
    let nx_raw =
      mux2 jmp_dec_x (x_w -:. 1)
        (mux2 (is_out &: (f3 ==:. 1)) odata
           (mux2 (is_mov &: (f3 ==:. 1)) movv
              (mux2 (is_set &: (f3 ==:. 1)) (concat_msb [ zero 8; sel a 7 0 ])
                 (mux2 (is_set &: (f3 ==:. 5)) (concat_msb [ sel a 7 0; sel x_w 7 0 ])
                    (mux2 (is_add &: ~:(bit a 10)) (x_w +: simm) x_w)))))
    in
    let ny_raw =
      mux2 jmp_dec_y (y_w -:. 1)
        (mux2 (is_out &: (f3 ==:. 2)) odata
           (mux2 (is_mov &: (f3 ==:. 2)) movv
              (mux2 (is_set &: (f3 ==:. 2)) (concat_msb [ zero 8; sel a 7 0 ])
                 (mux2 (is_set &: (f3 ==:. 6)) (concat_msb [ sel a 7 0; sel y_w 7 0 ])
                    (mux2 (is_add &: bit a 10) (y_w +: simm) y_w)))))
    in
    let nisr_in =
      mux2 lc_in_act
        (mux2 lc_rx_supp isr_w (mux2 in_lc_push (zero 16) (mux2 in_lc_stall isr_w lc_isr_sh)))
        (mux2 in_norm_push (zero 16) (mux2 in_norm_stall isr_w isr_sh))
    in
    let nisr_cnt_in =
      mux2 lc_in_act
        (mux2 lc_rx_supp isr_cnt_w (mux2 in_lc_push (zero 5) (mux2 in_lc_stall isr_cnt_w lc_cnt_sum)))
        (mux2 in_norm_push (zero 5) (mux2 in_norm_stall isr_cnt_w cnt_sum))
    in
    let nisr_raw =
      mux2 is_in nisr_in
        (mux2 (is_out &: (f3 ==:. 6)) odata
           (mux2 pp_push_do (zero 16)
              (mux2 (is_mov &: (f3 ==:. 6)) movv isr_w)))
    in
    let nisr_cnt_raw =
      mux2 is_in nisr_cnt_in
        (mux2 (is_out &: (f3 ==:. 6)) nbits
           (mux2 pp_push_do (zero 5)
              (mux2 (is_mov &: (f3 ==:. 6)) (zero 5) isr_cnt_w)))
    in
    let nosr_out = mux2 lc_out_act (mux2 lc_tx_hold osr_w lc_osr_sh) osr_sh in
    let nosr_cnt_out = mux2 lc_out_act (mux2 lc_tx_hold osr_cnt_w lc_osr_csum) osr_csum in
    let nosr_raw =
      mux2 is_out nosr_out
        (mux2 pp_pull_pop i.tx_data
           (mux2 pp_pull_x x_w
              (mux2 (is_mov &: (f3 ==:. 7)) movv osr_w)))
    in
    let nosr_cnt_raw =
      mux2 is_out nosr_cnt_out
        (mux2 (pp_pull_pop |: pp_pull_x) (zero 5)
           (mux2 (is_mov &: (f3 ==:. 7)) (zero 5) osr_cnt_w))
    in
    let crc_feed = in_crc_feed |: out_crc_feed in
    let ncrc_pre =
      mux2 (is_mov &: (f3 ==:. 3))
        (mux2 i.crc_wide (concat_msb [ movv; movv ]) (concat_msb [ zero 16; movv ]))
        (mux2 (is_set &: (f3 ==:. 3)) (concat_msb [ zero 24; sel a 7 0 ]) crc_w)
    in
    let ncrc_raw = mux2 crc_feed crc_out ncrc_pre in

    let lc_in_upd = lc_in_act &: ~:in_lc_stall in
    let mov_isr   = is_mov &: (f3 ==:. 6) in
    let set_pins  = is_set &: (f3 ==:. 0) in
    let nlc_prev_raw =
      mux2 lc_in_upd lc_rx_np
        (mux2 lc_out_act lc_tx_np
           (mux2 mov_isr (bit rin 0)
              (mux2 set_pins (bit a 0) lc_prev_w)))
    in
    let nlc_half_raw =
      mux2 lc_in_upd lc_rx_nh
        (mux2 lc_out_act lc_tx_nh
           (mux2 (mov_isr |: set_pins) gnd lc_half_w))
    in
    let nlc_err_raw =
      mux2 lc_in_upd lc_rx_ne
        (mux2 mov_isr gnd lc_err_w)
    in
    let nlc_run_raw =
      mux2 lc_in_upd lc_rx_nr
        (mux2 lc_out_act lc_tx_nr
           (mux2 (mov_isr |: set_pins) (zero 3) lc_run_w))
    in

    let mw_en_raw  = out_mw_en |: mov_mw_en |: set_mw_en in
    let mw_dir     = out_mw_dir |: mov_mw_dir |: set_mw_dir in
    let tx_pop_raw = out_tx_pop |: pp_pull_pop in
    let rx_push_raw = in_rx_push |: pp_rx_push in
    let rx_data    = mux2 (in_rx_push |: pp_push_do) j_out (zero 16) in
    let flag_set_raw = mux2 (is_flag &: (sel a 10 9 ==:. 0)) (onehot8 (sel a 2 0)) (zero 8) in
    let flag_clr_raw =
      wait_fclr |: mux2 (is_flag &: (sel a 10 9 ==:. 1)) (onehot8 (sel a 2 0)) (zero 8)
    in

    (* Hold gating on !go or OUT stall *)
    let hold = ~:go |: (is_out &: eff_out_stall) in
    let jump     = mux2 hold gnd jump_raw in
    let nx       = mux2 hold x_w nx_raw in
    let ny       = mux2 hold y_w ny_raw in
    let nisr     = mux2 hold isr_w nisr_raw in
    let nosr     = mux2 hold osr_w nosr_raw in
    let ncrc     = mux2 hold crc_w ncrc_raw in
    let nisr_cnt = mux2 hold isr_cnt_w nisr_cnt_raw in
    let nosr_cnt = mux2 hold osr_cnt_w nosr_cnt_raw in
    let nlc_prev = mux2 hold lc_prev_w nlc_prev_raw in
    let nlc_half = mux2 hold lc_half_w nlc_half_raw in
    let nlc_err  = mux2 hold lc_err_w nlc_err_raw in
    let nlc_run  = mux2 hold lc_run_w nlc_run_raw in
    let mw_en    = mux2 hold gnd mw_en_raw in
    let tx_pop   = mux2 hold gnd tx_pop_raw in
    let rx_push  = mux2 hold gnd rx_push_raw in
    let flag_set = mux2 hold (zero 8) flag_set_raw in
    let flag_clr = mux2 hold (zero 8) flag_clr_raw in

    (* Pin writes *)
    let set_m16  = mask16 (concat_msb [ gnd; i.set_cnt ]) in
    let out_m16  = mask16 (mux2 (i.out_cnt >:. 16) c16_5 i.out_cnt) in
    let set_mask = rotl32 (concat_msb [ zero 16; set_m16 ]) i.set_base in
    let out_mask = rotl32 (concat_msb [ zero 16; out_m16 ]) i.out_base in
    let mw_dout  = mux2 is_out (mux2 lc_out_act lc_out_val odata) movv in
    let mw_mask  = mux2 is_set set_mask out_mask in
    let mw_val   =
      mux2 is_set
        (rotl32 (concat_msb [ zero 24; sel a 7 0 &: sel set_m16 7 0 ]) i.set_base)
        (rotl32 (concat_msb [ zero 16; mw_dout &: out_m16 ]) i.out_base)
    in
    let sw_en   = go &: side_en &: (i.side_cnt <>:. 0) in
    let sw_m16  = mask16 (concat_msb [ zero 3; i.side_cnt ]) in
    let sw_mask = rotl32 (concat_msb [ zero 16; sw_m16 ]) i.side_base in
    let sw_val  = rotl32 (concat_msb [ zero 16; concat_msb [ zero 13; side_v ] &: sw_m16 ]) i.side_base in

    let m_isdir = mw_dir in
    let s_isdir = i.side_pindir in
    let m_vm = mux2 (mw_en &: ~:m_isdir) mw_mask (zero 32) in
    let m_dm = mux2 (mw_en &: (m_isdir |: i.od)) mw_mask (zero 32) in
    let m_dv = mux2 m_isdir mw_val (~:mw_val) in
    let m_vv = mux2 i.od (zero 32) mw_val in
    let s_vm = mux2 (sw_en &: ~:s_isdir) sw_mask (zero 32) in
    let s_dm = mux2 (sw_en &: (s_isdir |: i.od)) sw_mask (zero 32) in
    let s_dv = mux2 s_isdir sw_val (~:sw_val) in
    let s_vv = mux2 i.od (zero 32) sw_val in

    let pv_mask = m_vm |: s_vm in
    let pv_val  = (s_vv &: s_vm) |: (m_vv &: m_vm &: ~:s_vm) in
    let pd_mask = m_dm |: s_dm in
    let pd_val  = (s_dv &: s_dm) |: (m_dv &: m_dm &: ~:s_dm) in

    let exec_done = i.exec_valid &: ~:stall in

    (* Sequential *)
    let pc_inc =
      if P.aw > 7 then
        mux2
          (sel pc_w 6 0 ==: sel i.wrap_top 6 0)
          (concat_msb [ sel pc_w (P.aw - 1) 7; sel i.wrap_bot 6 0 ])
          (pc_w +:. 1)
      else
        mux2 (pc_w ==: i.wrap_top) i.wrap_bot (pc_w +:. 1)
    in
    let pc_step = mux2 (go &: ~:stall) (mux2 jump jtarget (mux2 (~:(i.exec_valid)) pc_inc pc_w)) pc_w in
    let pc_next = mux2 i.pc_we i.pc_wdata pc_step in

    let dly_0 =
      mux2 (go &: ~:stall) idly
        (mux2 (i.tick &: ~:(i.exec_valid) &: (dly_w <>:. 0)) (dly_w -:. 1) dly_w)
    in
    let dly_next     = mux2 (i.pc_we |: i.restart) (zero 5) dly_0 in
    let isr_next     = mux2 i.restart (zero 16) nisr in
    let osr_next     = mux2 i.restart (zero 16) nosr in
    let isr_cnt_next = mux2 i.restart (zero 5) nisr_cnt in
    let osr_cnt_next = mux2 i.restart c16_5 nosr_cnt in
    let lc_prev_next = mux2 i.restart gnd nlc_prev in
    let lc_half_next = mux2 i.restart gnd nlc_half in
    let lc_err_next  = mux2 i.restart gnd nlc_err in
    let lc_run_next  = mux2 i.restart (zero 3) nlc_run in

    pc_w        <== (reg spec_ctl pc_next      -- "pc");
    x_w         <== (reg spec_ctl nx           -- "x");
    y_w         <== (reg spec_ctl ny           -- "y");
    isr_w       <== (reg spec_ctl isr_next     -- "isr");
    osr_w       <== (reg spec_ctl osr_next     -- "osr");
    crc_w       <== (reg spec_ctl ncrc         -- "crc");
    isr_cnt_w   <== (reg spec_ctl isr_cnt_next -- "isr_cnt");
    osr_cnt_raw <== (reg spec_ctl (concat_msb [ ~:(msb osr_cnt_next); lsbs osr_cnt_next ]) -- "osr_cnt_raw");
    dly_w       <== (reg spec_ctl dly_next     -- "dly");
    lc_prev_w   <== (reg spec_ctl lc_prev_next -- "lc_prev");
    lc_half_w   <== (reg spec_ctl lc_half_next -- "lc_half");
    lc_err_w    <== (reg spec_ctl lc_err_next  -- "lc_err");
    lc_run_w    <== (reg spec_ctl lc_run_next  -- "lc_run");

    { O.exec_done
    ; pc_o = pc_w
    ; pc_next
    ; tx_pop
    ; rx_push
    ; rx_data
    ; pv_mask
    ; pv_val
    ; pd_mask
    ; pd_val
    ; flag_set
    ; flag_clr
    ; x_o = x_w
    ; y_o = y_w
    ; crc_o = sel crc_w 15 0
    ; crc_hi_o = sel crc_w 31 16
    ; lc_err_o = lc_err_w
    }
end

module Aw6 = Make (struct let aw = 6 let ext_ir = false end)
module Aw8_extir = Make (struct let aw = 8 let ext_ir = true end)
