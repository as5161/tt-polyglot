(* Independent Hardcaml (HC-1) implementation of pg_cluster (AW=8, NC=4).
 * Matches src/pg_cluster.v port-for-port and cycle-for-cycle.
 * SPDX-License-Identifier: Apache-2.0
 *)
open Hardcaml
open Signal

module I = struct
  type 'a t =
    { clk      : 'a [@bits 1]
    ; rst_n    : 'a [@bits 1]
    ; hw_en    : 'a [@bits 1]
    ; hr_en    : 'a [@bits 1]
    ; hr_peek  : 'a [@bits 1]
    ; haddr    : 'a [@bits 15]
    ; hwdata   : 'a [@bits 24]
    ; sh_ld    : 'a [@bits 1]
    ; sh_shift : 'a [@bits 1]
    ; sh_clr   : 'a [@bits 1]
    ; pins_in  : 'a [@bits 32]
    }
  [@@deriving hardcaml]
end

module O = struct
  type 'a t =
    { hrdata : 'a [@bits 24]
    ; rd_msb : 'a [@bits 1]
    ; rd_d23 : 'a [@bits 1]
    ; pout   : 'a [@bits 16]
    ; poe    : 'a [@bits 16]
    }
  [@@deriving hardcaml]
end

let sel x hi lo =
  concat_msb (List.init (hi - lo + 1) (fun k -> bit x (hi - k)))

let bits_of x w = List.init w (fun k -> bit x k)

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

let create (i : _ I.t) : _ O.t =
  let spec_ctl =
    Reg_spec.override
      ~reset_edge:Edge.Falling
      (Reg_spec.create ~clock:i.clk ~reset:i.rst_n ())
  in

  let en_w       = wire 4 in
  let flags_w    = wire 8 in
  let timer_w    = wire 16 in
  let loopback_w = wire 8 in
  let pst_w      = wire 16 in
  let dst_w      = wire 16 in
  let pout_w     = wire 16 in
  let poe_w      = wire 16 in

  let page0     = sel i.haddr 14 8 ==:. 0 in
  let ra        = sel i.haddr 7 0 in
  let host_core = page0 &: (sel ra 7 5 ==:. 4) in
  let hc        = sel ra 4 3 in
  let hn        = sel ra 2 0 in

  (* AW = 8 => DEPTH = 256, ra < 256 is always true *)
  let imem_hit  = sel i.haddr 14 10 ==:. 1 in
  let imem_bank = sel i.haddr 9 8 in

  let w_ctrl  = i.hw_en &: page0 &: (ra ==:. 0xA0) in
  let w_step  = i.hw_en &: page0 &: (ra ==:. 0xA1) in
  let w_flags = i.hw_en &: page0 &: (ra ==:. 0xA2) in
  let w_loop  = i.hw_en &: page0 &: (ra ==:. 0xA7) in

  let lb_val = ~:(sel poe_w 7 0) |: sel pout_w 7 0 in
  let eff_pins =
    concat_msb
      [ sel i.pins_in 31 8
      ; (loopback_w &: lb_val) |: (~:loopback_w &: sel i.pins_in 7 0)
      ]
  in

  let make_core c =
    let pfx name = Printf.sprintf "c%d_%s" c name in
    let c_sel  = host_core &: (hc ==:. c) in
    let wsel   = i.hw_en &: c_sel in
    let w_n n  = wsel &: (hn ==:. n) in
    let w_poly    = i.hw_en &: page0 &: (ra ==:. (0xA8 + c)) in
    let w_poly_hi = i.hw_en &: page0 &: (ra ==:. (0xB8 + c)) in

    let r_en en_sig d name =
      let q = wire (width d) in
      q <== (reg spec_ctl (mux2 en_sig d q) -- pfx name);
      q
    in

    let clkdiv      = r_en (w_n 0) (sel i.hwdata 15 0)  "clkdiv" in
    let clkfrac     = r_en (w_n 0) (sel i.hwdata 23 16) "clkfrac" in
    let wrap_bot    = r_en (w_n 1) (sel i.hwdata 6 0)   "wrap_bot" in
    let wrap_top_raw = wire 7 in
    let wrap_top    = ~:wrap_top_raw -- pfx "wrap_top" in
    wrap_top_raw <== (reg spec_ctl (mux2 (w_n 1) (~:(sel i.hwdata 13 7)) wrap_top_raw) -- pfx "wrap_top_raw");
    let jmp_pin     = r_en (w_n 1) (sel i.hwdata 18 14) "jmp_pin" in
    let side_pindir = r_en (w_n 1) (bit i.hwdata 19)    "side_pindir" in
    let od          = r_en (w_n 1) (bit i.hwdata 20)    "od" in
    let dpll_mode   = r_en (w_n 1) (sel i.hwdata 22 21) "dpll_mode" in

    let out_dir     = r_en (w_n 2) (bit i.hwdata 0)     "out_dir" in
    let in_dir      = r_en (w_n 2) (bit i.hwdata 1)     "in_dir" in
    let autopull    = r_en (w_n 2) (bit i.hwdata 2)     "autopull" in
    let autopush    = r_en (w_n 2) (bit i.hwdata 3)     "autopush" in
    let pull_th     = r_en (w_n 2) (sel i.hwdata 8 4)   "pull_th" in
    let push_th     = r_en (w_n 2) (sel i.hwdata 13 9)  "push_th" in
    let crc_src     = r_en (w_n 2) (sel i.hwdata 15 14) "crc_src" in
    let crc_reflect = r_en (w_n 2) (bit i.hwdata 16)    "crc_reflect" in
    let fifo_join   = r_en (w_n 2) (sel i.hwdata 18 17) "fifo_join" in
    let crc_wide    = r_en (w_n 2) (bit i.hwdata 19)    "crc_wide" in
    let lc_mode     = r_en (w_n 2) (sel i.hwdata 21 20) "lc_mode" in
    let lc_pol      = r_en (w_n 2) (bit i.hwdata 22)    "lc_pol" in
    let lc_diff     = r_en (w_n 2) (bit i.hwdata 23)    "lc_diff" in

    let out_base    = r_en (w_n 3) (sel i.hwdata 4 0)   "out_base" in
    let out_cnt     = r_en (w_n 3) (sel i.hwdata 9 5)   "out_cnt" in
    let set_base    = r_en (w_n 3) (sel i.hwdata 14 10) "set_base" in
    let set_cnt     = r_en (w_n 3) (sel i.hwdata 18 15) "set_cnt" in

    let in_base     = r_en (w_n 4) (sel i.hwdata 4 0)   "in_base" in
    let side_base   = r_en (w_n 4) (sel i.hwdata 9 5)   "side_base" in
    let side_cnt    = r_en (w_n 4) (sel i.hwdata 11 10) "side_cnt" in
    let lc_stuff    = r_en (w_n 4) (sel i.hwdata 14 12) "lc_stuff" in

    let poly        = r_en w_poly    (sel i.hwdata 15 0) "poly" in
    let poly_hi     = r_en w_poly_hi (sel i.hwdata 15 0) "poly_hi" in

    (* Clock divider / fractional accumulator / DPLL *)
    let en_c     = bit en_w c in
    let restart  = w_ctrl &: bit i.hwdata (4 + c) in
    let divsync  = w_ctrl &: bit i.hwdata (8 + c) in
    let fifoclr  = w_ctrl &: bit i.hwdata (12 + c) in
    let join_chg = w_n 2 &: (sel i.hwdata 18 17 <>: fifo_join) in
    let step     = w_step &: bit i.hwdata c in

    let divcnt_w       = wire 16 in
    let frac_acc_w     = wire 8 in
    let frac_step_w    = wire 1 in
    let jmp_pin_prev_w = wire 1 in

    let jmp_val   = mux jmp_pin (bits_of eff_pins 32) in
    let jmp_rise  = jmp_val &: ~:jmp_pin_prev_w in
    let jmp_fall  = ~:jmp_val &: jmp_pin_prev_w in
    let dpll_sync = en_c &: ((bit dpll_mode 0 &: jmp_fall) |: (bit dpll_mode 1 &: jmp_rise)) in

    let div_m1     = mux2 (clkdiv ==:. 0) (zero 16) (clkdiv -:. 1) in
    let frac_sum   = concat_msb [ gnd; frac_acc_w ] +: concat_msb [ gnd; clkfrac ] in
    let frac_carry = (clkdiv <>:. 0) &: bit frac_sum 8 in
    let eff_carry  = mux2 (divcnt_w ==:. 0) frac_carry frac_step_w in
    let div_lim    = concat_msb [ gnd; div_m1 ] +: concat_msb [ zero 16; eff_carry ] in
    let div_tick   = en_c &: (divcnt_w ==:. 0) in
    let tick       = div_tick |: step in

    let div_rst = divsync |: dpll_sync in
    let divcnt_next =
      mux2 div_rst (zero 16)
        (mux2 en_c (mux2 (concat_msb [ gnd; divcnt_w ] >=: div_lim) (zero 16) (divcnt_w +:. 1)) divcnt_w)
    in
    let frac_acc_next =
      mux2 div_rst (zero 8)
        (mux2 (en_c &: (divcnt_w ==:. 0)) (mux2 (clkdiv <>:. 0) (sel frac_sum 7 0) (zero 8)) frac_acc_w)
    in
    let frac_step_next =
      mux2 div_rst gnd
        (mux2 (en_c &: (divcnt_w ==:. 0)) frac_carry frac_step_w)
    in
    divcnt_w       <== (reg spec_ctl divcnt_next    -- pfx "divcnt");
    frac_acc_w     <== (reg spec_ctl frac_acc_next  -- pfx "frac_acc");
    frac_step_w    <== (reg spec_ctl frac_step_next -- pfx "frac_step");
    jmp_pin_prev_w <== (reg spec_ctl jmp_val        -- pfx "jmp_pin_prev");

    (* Forward wires for core <-> fifo <-> bank *)
    let tx_pop_w    = wire 1 in
    let rx_push_w   = wire 1 in
    let rx_wdata_w  = wire 16 in
    let exec_done_w = wire 1 in
    let pc_next_w   = wire 8 in

    let host_fifo = c_sel &: (hn ==:. 5) in
    let u_fifos =
      Instantiation.create
        ~name:"pg_fifo_pair"
        ~instance:(Printf.sprintf "u_fifos_%d" c)
        ~inputs:
          [ "clk", i.clk
          ; "rst_n", i.rst_n
          ; "clr", fifoclr |: join_chg
          ; "join_mode", fifo_join
          ; "tx_push", i.hw_en &: host_fifo
          ; "tx_wdata", sel i.hwdata 15 0
          ; "tx_pop", tx_pop_w
          ; "rx_push", rx_push_w
          ; "rx_wdata", rx_wdata_w
          ; "rx_pop", i.hr_en &: host_fifo
          ]
        ~outputs:
          [ "tx_rdata", 16
          ; "tx_empty", 1
          ; "tx_full", 1
          ; "tx_level", 3
          ; "rx_rdata", 16
          ; "rx_empty", 1
          ; "rx_full", 1
          ; "rx_level", 3
          ]
        ()
    in
    let tx_rdata = Instantiation.output u_fifos "tx_rdata" in
    let tx_empty = Instantiation.output u_fifos "tx_empty" in
    let tx_full  = Instantiation.output u_fifos "tx_full" in
    let tx_level = Instantiation.output u_fifos "tx_level" in
    let rx_rdata = Instantiation.output u_fifos "rx_rdata" in
    let rx_empty = Instantiation.output u_fifos "rx_empty" in
    let rx_full  = Instantiation.output u_fifos "rx_full" in
    let rx_level = Instantiation.output u_fifos "rx_level" in

    (* EXEC injection *)
    let exec_pend_w = wire 1 in
    let exec_ir_w   = wire 24 in
    exec_pend_w <== (reg spec_ctl (mux2 (w_n 7) vdd (mux2 (exec_done_w |: restart) gnd exec_pend_w)) -- pfx "exec_pend");
    exec_ir_w   <== (reg spec_ctl (mux2 (w_n 7) i.hwdata exec_ir_w) -- pfx "exec_ir");

    (* Instruction bank *)
    let bank_host = imem_hit &: (imem_bank ==:. c) &: ~:en_c in
    let bank_we   = i.hw_en &: bank_host in
    let bank_hrd  = i.hr_peek &: bank_host in
    let bank_a    = mux2 (bank_we |: bank_hrd) ra pc_next_w in
    let bank_wpd  = pg_predecode i.hwdata in
    let u_bank =
      Instantiation.create
        ~name:"pg_bank"
        ~instance:(Printf.sprintf "u_bank_%d" c)
        ~inputs:
          [ "clk", i.clk
          ; "we", bank_we
          ; "addr", bank_a
          ; "wdata", concat_msb [ bank_wpd; i.hwdata ]
          ]
        ~outputs:[ "rdata", 32 ]
        ()
    in
    let bank_q    = Instantiation.output u_bank "rdata" in
    let imem_next = sel bank_q 23 0 in
    let c_imem    = mux2 en_c (zero 24) imem_next in

    (* Core *)
    let u_core =
      Instantiation.create
        ~name:"pg_core"
        ~instance:(Printf.sprintf "u_core_%d" c)
        ~inputs:
          [ "clk", i.clk
          ; "rst_n", i.rst_n
          ; "tick", tick
          ; "exec_valid", exec_pend_w
          ; "exec_instr", exec_ir_w
          ; "imem_next", imem_next
          ; "imem_pd", sel bank_q 31 24
          ; "pc_we", w_n 6
          ; "pc_wdata", sel i.hwdata 7 0
          ; "restart", restart
          ; "wrap_bot", concat_msb [ gnd; wrap_bot ]
          ; "wrap_top", concat_msb [ gnd; wrap_top ]
          ; "jmp_pin", jmp_pin
          ; "side_pindir", side_pindir
          ; "od", od
          ; "out_dir", out_dir
          ; "in_dir", in_dir
          ; "autopull", autopull
          ; "autopush", autopush
          ; "pull_th_f", pull_th
          ; "push_th_f", push_th
          ; "crc_src", crc_src
          ; "crc_reflect", crc_reflect
          ; "crc_wide", crc_wide
          ; "crc_poly", poly
          ; "crc_poly_hi", poly_hi
          ; "lc_mode", lc_mode
          ; "lc_pol", lc_pol
          ; "lc_diff", lc_diff
          ; "lc_stuff", lc_stuff
          ; "out_base", out_base
          ; "out_cnt", out_cnt
          ; "set_base", set_base
          ; "set_cnt", set_cnt
          ; "in_base", in_base
          ; "side_base", side_base
          ; "side_cnt", side_cnt
          ; "pins", eff_pins
          ; "flags", flags_w
          ; "time_i", timer_w
          ; "tx_empty", tx_empty
          ; "tx_data", tx_rdata
          ; "tx_level", tx_level
          ; "rx_full", rx_full
          ; "rx_level", rx_level
          ]
        ~outputs:
          [ "exec_done", 1
          ; "pc_o", 8
          ; "pc_next", 8
          ; "tx_pop", 1
          ; "rx_push", 1
          ; "rx_data", 16
          ; "pv_mask", 32
          ; "pv_val", 32
          ; "pd_mask", 32
          ; "pd_val", 32
          ; "flag_set", 8
          ; "flag_clr", 8
          ; "x_o", 16
          ; "y_o", 16
          ; "crc_o", 16
          ; "crc_hi_o", 16
          ; "lc_err_o", 1
          ]
        ()
    in
    exec_done_w <== Instantiation.output u_core "exec_done";
    pc_next_w   <== Instantiation.output u_core "pc_next";
    tx_pop_w    <== Instantiation.output u_core "tx_pop";
    rx_push_w   <== Instantiation.output u_core "rx_push";
    rx_wdata_w  <== Instantiation.output u_core "rx_data";

    let pc       = Instantiation.output u_core "pc_o" in
    let c_pvm    = Instantiation.output u_core "pv_mask" in
    let c_pvv    = Instantiation.output u_core "pv_val" in
    let c_pdm    = Instantiation.output u_core "pd_mask" in
    let c_pdv    = Instantiation.output u_core "pd_val" in
    let c_fset   = Instantiation.output u_core "flag_set" in
    let c_fclr   = Instantiation.output u_core "flag_clr" in
    let c_x      = Instantiation.output u_core "x_o" in
    let c_y      = Instantiation.output u_core "y_o" in
    let c_crc    = Instantiation.output u_core "crc_o" in
    let c_crc_hi = Instantiation.output u_core "crc_hi_o" in
    let lc_err   = Instantiation.output u_core "lc_err_o" in

    (* Local read-back *)
    let rd =
      mux hn
        [ concat_msb [ clkfrac; clkdiv ]
        ; concat_msb [ gnd; dpll_mode; od; side_pindir; jmp_pin; wrap_top; wrap_bot ]
        ; concat_msb [ lc_diff; lc_pol; lc_mode; crc_wide; fifo_join; crc_reflect; crc_src; push_th; pull_th; autopush; autopull; in_dir; out_dir ]
        ; concat_msb [ zero 5; set_cnt; set_base; out_cnt; out_base ]
        ; concat_msb [ zero 9; lc_stuff; side_cnt; side_base; in_base ]
        ; concat_msb [ ~:rx_empty; zero 7; mux2 rx_empty (zero 16) rx_rdata ]
        ; concat_msb [ zero 16; pc ]
        ; concat_msb [ zero 16; exec_pend_w; lc_err; rx_level; tx_level ]
        ]
    in
    let rgrp = sel ra 7 2 in
    let rown = sel ra 1 0 ==:. c in
    let p0_word =
      mux2 c_sel rd
        (mux2 ((rgrp ==:. 0x2A) &: rown) (concat_msb [ zero 8; poly ])
           (mux2 ((rgrp ==:. 0x2B) &: rown) (concat_msb [ zero 8; c_x ])
              (mux2 ((rgrp ==:. 0x2C) &: rown) (concat_msb [ zero 8; c_y ])
                 (mux2 ((rgrp ==:. 0x2D) &: rown) (concat_msb [ zero 8; c_crc ])
                    (mux2 ((rgrp ==:. 0x2E) &: rown) (concat_msb [ zero 8; poly_hi ])
                       (mux2 ((rgrp ==:. 0x2F) &: rown) (concat_msb [ zero 8; c_crc_hi ]) (zero 24)))))))
    in
    let word =
      mux2 imem_hit (mux2 (imem_bank ==:. c) c_imem (zero 24))
        (mux2 page0 p0_word (zero 24))
    in
    let rsh_w = wire 24 in
    let rsh_next =
      mux2 i.sh_clr (zero 24)
        (mux2 i.sh_shift (concat_msb [ sel rsh_w 22 0; gnd ])
           (mux2 i.sh_ld word rsh_w))
    in
    rsh_w <== (reg spec_ctl rsh_next -- pfx "rsh");

    (* Retimed pin write queue *)
    let wq_pvm = reg spec_ctl (sel c_pvm 15 0) -- pfx "wq_pvm" in
    let wq_pvv = reg spec_ctl (sel c_pvv 15 0) -- pfx "wq_pvv" in
    let wq_pdm = reg spec_ctl (sel c_pdm 15 0) -- pfx "wq_pdm" in
    let wq_pdv = reg spec_ctl (sel c_pdv 15 0) -- pfx "wq_pdv" in

    ( tx_full, tx_empty, rx_full, rx_empty
    , c_fset, c_fclr
    , wq_pvm, wq_pvv, wq_pdm, wq_pdv
    , word, bit rsh_w 23 )
  in

  let cores = List.init 4 make_core in
  let tx_full_v  = concat_msb (List.rev_map (fun (x,_,_,_,_,_,_,_,_,_,_,_) -> x) cores) in
  let tx_empty_v = concat_msb (List.rev_map (fun (_,x,_,_,_,_,_,_,_,_,_,_) -> x) cores) in
  let rx_full_v  = concat_msb (List.rev_map (fun (_,_,x,_,_,_,_,_,_,_,_,_) -> x) cores) in
  let rx_empty_v = concat_msb (List.rev_map (fun (_,_,_,x,_,_,_,_,_,_,_,_) -> x) cores) in

  let fset = List.fold_left (fun acc (_,_,_,_,x,_,_,_,_,_,_,_) -> acc |: x) (zero 8) cores in
  let fclr = List.fold_left (fun acc (_,_,_,_,_,x,_,_,_,_,_,_) -> acc |: x) (zero 8) cores in

  let pout_calc, poe_calc =
    List.fold_left
      (fun (po, pe) (_,_,_,_,_,_,pvm,pvv,pdm,pdv,_,_) ->
        ((po &: ~:pvm) |: pvv, (pe &: ~:pdm) |: pdv))
      (pst_w, dst_w)
      cores
  in
  pout_w <== pout_calc;
  poe_w  <== poe_calc;

  en_w       <== (reg spec_ctl (mux2 w_ctrl (sel i.hwdata 3 0) en_w) -- "en");
  loopback_w <== (reg spec_ctl (mux2 w_loop (sel i.hwdata 7 0) loopback_w) -- "loopback");
  flags_w    <== (reg spec_ctl (mux2 w_flags (sel i.hwdata 7 0) ((flags_w &: ~:fclr) |: fset)) -- "flags");
  timer_w    <== (reg spec_ctl (timer_w +:. 1) -- "timer");
  pst_w      <== (reg spec_ctl pout_w -- "pst");
  dst_w      <== (reg spec_ctl poe_w  -- "dst");

  let gword_raw =
    mux2 (ra ==:. 0xA0) (concat_msb [ zero 20; en_w ])
      (mux2 (ra ==:. 0xA2) (concat_msb [ zero 16; flags_w ])
         (mux2 (ra ==:. 0xA3) (concat_msb [ zero 8; rx_empty_v; rx_full_v; tx_empty_v; tx_full_v ])
            (mux2 (ra ==:. 0xA4) (sel eff_pins 23 0)
               (mux2 (ra ==:. 0xA5) (of_int ~width:24 0x504702)
                  (mux2 (ra ==:. 0xA6) (concat_msb [ zero 8; timer_w ])
                     (mux2 (ra ==:. 0xA7) (concat_msb [ zero 16; loopback_w ]) (zero 24)))))))
  in
  let gword = mux2 (page0 &: ~:host_core) gword_raw (zero 24) in
  let gsh_w = wire 24 in
  let gsh_next =
    mux2 i.sh_clr (zero 24)
      (mux2 i.sh_shift (concat_msb [ sel gsh_w 22 0; gnd ])
         (mux2 i.sh_ld gword gsh_w))
  in
  gsh_w <== (reg spec_ctl gsh_next -- "gsh");

  let hrdata =
    List.fold_left (fun acc (_,_,_,_,_,_,_,_,_,_,w,_) -> acc |: w) gword cores
  in
  let rd_msb =
    List.fold_left (fun acc (_,_,_,_,_,_,_,_,_,_,_,m) -> acc |: m) (bit gsh_w 23) cores
  in

  { O.hrdata
  ; rd_msb
  ; rd_d23 = bit hrdata 23
  ; pout   = pout_w
  ; poe    = poe_w
  }
