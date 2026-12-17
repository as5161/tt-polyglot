/*
 * Polyglot protocol emulator - bit-engine core
 * Copyright (c) 2026 Polyglot authors
 * SPDX-License-Identifier: Apache-2.0
 *
 * One core = one cycle-exact protocol thread.  Every instruction takes
 * exactly (1 + delay) ticks unless it stalls on a WAIT / FIFO condition.
 * See docs/isa.md for the instruction set.  tools/pgsim.py is the golden
 * model; test/cosim checks this RTL against it cycle by cycle.
 */
`default_nettype none

module pg_core #(
    parameter AW = 6,
    // EXT_IR = 0: the core registers imem_next into its own fetch register.
    // EXT_IR = 1: imem_next already IS that register (a synchronous-read
    // memory addressed with pc_next), so it is used directly.
    parameter EXT_IR = 0
) (
    input  wire        clk,
    input  wire        rst_n,

    // sequencing
    input  wire        tick,          // divided-clock enable (or single-step)
    input  wire        exec_valid,    // host-injected instruction pending
    input  wire [23:0] exec_instr,
    output wire        exec_done,
    input  wire [23:0] imem_next,     // EXT_IR=0: imem[pc_next]; EXT_IR=1: imem[pc] (registered)
    input  wire [7:0]  imem_pd,       // EXT_IR=1: pg_predecode(imem_next), stored next to it in the bank
    output wire [AW-1:0] pc_o,
    output reg  [AW-1:0] pc_next,

    // host control
    input  wire        pc_we,
    input  wire [AW-1:0] pc_wdata,
    input  wire        restart,

    // configuration
    input  wire [AW-1:0] wrap_bot,
    input  wire [AW-1:0] wrap_top,
    input  wire [4:0]  jmp_pin,
    input  wire        side_pindir,
    input  wire        od,
    input  wire        out_dir,       // 0: shift right (LSB first)  1: left (MSB first)
    input  wire        in_dir,
    input  wire        autopull,
    input  wire        autopush,
    input  wire [4:0]  pull_th_f,     // 0 => 16
    input  wire [4:0]  push_th_f,
    input  wire [1:0]  crc_src,       // bit0: OUT bits, bit1: IN bits
    input  wire        crc_reflect,
    input  wire        crc_wide,      // 0: 16-bit CRC, 1: 32-bit CRC
    input  wire [15:0] crc_poly,
    input  wire [15:0] crc_poly_hi,
    input  wire [1:0]  lc_mode,       // 0:NRZ 1:NRZI 2:Manchester 3:BMC
    input  wire        lc_pol,        // NRZI toggle polarity / biphase polarity
    input  wire        lc_diff,       // 1: 1-bit LCU OUT drives {!b, b}
    input  wire [2:0]  lc_stuff,      // 0: off; 1..7: stuff/unstuff run length
    input  wire [4:0]  out_base,
    input  wire [4:0]  out_cnt,
    input  wire [4:0]  set_base,
    input  wire [3:0]  set_cnt,
    input  wire [4:0]  in_base,
    input  wire [4:0]  side_base,
    input  wire [1:0]  side_cnt,

    // environment
    input  wire [31:0] pins,
    input  wire [7:0]  flags,
    input  wire [15:0] time_i,
    input  wire        tx_empty,
    input  wire [15:0] tx_data,
    input  wire [2:0]  tx_level,
    output reg         tx_pop,
    input  wire        rx_full,
    input  wire [2:0]  rx_level,
    output reg         rx_push,
    output reg  [15:0] rx_data,

    // pin writes this cycle (32-bit pin space)
    output wire [31:0] pv_mask,
    output wire [31:0] pv_val,
    output wire [31:0] pd_mask,
    output wire [31:0] pd_val,
    output reg  [7:0]  flag_set,
    output reg  [7:0]  flag_clr,

    output wire [15:0] x_o,
    output wire [15:0] y_o,
    output wire [15:0] crc_o,
    output wire [15:0] crc_hi_o,
    output wire        lc_err_o
);

  // ---------------------------------------------------------------- opcodes
  // (IN, OUT, PP, MOV and SET are decoded by pg_predecode, see below)
  /* verilator lint_off UNUSEDPARAM */
  localparam OP_JMP = 4'd0, OP_WAIT = 4'd1, OP_IN = 4'd2, OP_OUT = 4'd3,
             OP_PP  = 4'd4, OP_MOV  = 4'd5, OP_FLAG = 4'd6, OP_SET = 4'd7,
             OP_ADD = 4'd8;
  /* verilator lint_on UNUSEDPARAM */

  // ---------------------------------------------------------------- state
  reg [AW-1:0] pc;
  reg [23:0]   ir_q;      // fetch register: always equals imem[pc]
  reg [15:0]   x, y, isr, osr;
  reg [31:0]   crc;
  reg [4:0]    isr_cnt, osr_cnt, dly;
  reg          lc_prev, lc_half, lc_err;
  reg [2:0]    lc_run;

  assign pc_o     = pc;
  assign x_o      = x;
  assign y_o      = y;
  assign crc_o    = crc[15:0];
  assign crc_hi_o = crc[31:16];
  assign lc_err_o = lc_err;

  // ---------------------------------------------------------------- helpers
  /* verilator lint_off UNUSEDSIGNAL */
  function [31:0] rotl32(input [31:0] v, input [4:0] s);
    reg [63:0] t;
    begin
      t = {v, v} << s;
      rotl32 = t[63:32];
    end
  endfunction

  function [31:0] rotr32(input [31:0] v, input [4:0] s);
    reg [63:0] t;
    begin
      t = {v, v} >> s;
      rotr32 = t[31:0];
    end
  endfunction
  /* verilator lint_on UNUSEDSIGNAL */

  function [15:0] mask16(input [4:0] n);  // n in 0..16
    begin
      mask16 = (n >= 5'd16) ? 16'hffff : ((16'h1 << n) - 16'h1);
    end
  endfunction

  function [15:0] rev16(input [15:0] v);
    integer i;
    begin
      for (i = 0; i < 16; i = i + 1) rev16[i] = v[15-i];
    end
  endfunction

  // one CRC step (serial bit b; 16-bit when wide=0, 32-bit when wide=1)
  function [31:0] crc_step(input [31:0] c, input b, input refl, input wide, input [31:0] poly);
    reg fb;
    begin
      if (wide) begin
        if (refl) begin
          fb = c[0] ^ b;
          crc_step = (c >> 1) ^ (fb ? poly : 32'h0);
        end else begin
          fb = c[31] ^ b;
          crc_step = (c << 1) ^ (fb ? poly : 32'h0);
        end
      end else begin
        if (refl) begin
          fb = c[0] ^ b;
          crc_step = {16'h0, (c[15:0] >> 1) ^ (fb ? poly[15:0] : 16'h0)};
        end else begin
          fb = c[15] ^ b;
          crc_step = {16'h0, (c[15:0] << 1) ^ (fb ? poly[15:0] : 16'h0)};
        end
      end
    end
  endfunction

  // ---------------------------------------------------------------- decode
  // Timing (60 MHz): with EXT_IR the instruction comes straight from the
  // SRAM output (5.5 ns clk->q), so as little logic as possible sits between
  // an instruction bit and a register: the shift amount and the opcode class
  // come predecoded from the bank (pg_predecode, bits [31:24] of each word),
  // and configuration/state-only terms are computed off that path.
  wire [23:0] ir_f    = EXT_IR ? imem_next : ir_q;
  wire [23:0] ir      = exec_valid ? exec_instr : ir_f;
  wire [7:0]  pd_q, pd_x;
  pg_predecode u_pd_q (.w(ir_q), .pd(pd_q));          // EXT_IR = 0 only
  pg_predecode u_pd_x (.w(exec_instr), .pd(pd_x));    // host EXEC word (a register)
  wire [7:0]  pd      = exec_valid ? pd_x : (EXT_IR ? imem_pd : pd_q);
  wire [3:0]  op      = ir[23:20];
  wire        side_en = ir[19];
  wire [2:0]  side_v  = ir[18:16];
  wire [4:0]  idly    = ir[15:11];
  wire [10:0] a       = ir[10:0];
  wire [2:0]  f3      = a[10:8];
  wire [4:0]  nbits   = (a[3:0] == 4'd0) ? 5'd16 : {1'b0, a[3:0]};
  // 4-bit shift amounts (nbits = 1..16): x << nbits == (x << 1) << nm1 and
  // x >> (16 - nbits) == x >> sh16, with no 5-bit subtract in front.
  wire [3:0]  sh16    = {pd[2:0], a[0]};        // 16 - nbits (mod 16)
  wire [3:0]  nm1     = ~sh16;                  // nbits - 1
  wire [15:0] mask_n  = 16'hffff >> sh16;       // mask16(nbits)
  // one-hot opcode: IN/OUT/PUSH-PULL/MOV/SET predecoded, the rest decoded here
  wire        is_in   = pd[3];
  wire        is_out  = pd[4];
  wire        is_pp   = pd[5];
  wire        is_mov  = pd[6];
  wire        is_set  = pd[7];
  wire        is_jmp  = (op == OP_JMP);
  wire        is_wait = (op == OP_WAIT);
  wire        is_flag = (op == OP_FLAG);
  wire        is_add  = (op == OP_ADD);

  wire        go      = exec_valid | (tick & (dly == 5'd0));

  wire [4:0]  pull_th = (pull_th_f == 5'd0) ? 5'd16 : pull_th_f;
  wire [4:0]  push_th = (push_th_f == 5'd0) ? 5'd16 : push_th_f;

  wire [31:0] rin     = rotr32(pins, in_base);
  wire        osre    = (osr_cnt >= pull_th);   // OSR "empty"

  wire [15:0] status  = {flags, 2'b00, rx_level, tx_level};

  // ---------------------------------------------------------------- execute
  reg         stall;
  reg         jump;
  reg [AW-1:0] jtarget;
  // Banks larger than 128 words (AW = 8) are used as 128-word pages: the
  // 7-bit JMP field and the 7-bit wrap fields address the current page, and
  // MOV/OUT PC (and a host PC write) reach any word.  PM = in-page bits.
  localparam [AW-1:0] PM = (AW > 7) ? 127 : {AW{1'b1}};
  reg [15:0]  nx, ny, nisr, nosr;
  reg [31:0]  ncrc;
  reg [4:0]   nisr_cnt, nosr_cnt;
  reg         nlc_prev, nlc_half, nlc_err;
  reg [2:0]   nlc_run;

  reg         mw_en, mw_dir;   // main-op pin write (data and window: see pin writes)

  // temporaries
  reg [15:0]  srcv, movv;
  reg         cond, wsat;
  reg [15:0]  simm;
  reg         crc_feed;

  // ---------------------------------------------------------------- shared datapath
  // Computed outside the execute block (pure functions of state + decode).
  // IN path
  reg  [15:0] in_src;
  always @* begin
    case (f3)
      3'd0: in_src = rin[15:0];
      3'd1: in_src = x;
      3'd2: in_src = y;
      3'd3: in_src = 16'h0;
      3'd4: in_src = isr;
      3'd5: in_src = osr;
      3'd6: in_src = crc[15:0];
      default: in_src = time_i;
    endcase
  end
  wire [15:0] idata   = in_src & mask_n;
  // (in_src & mask16(nbits)) << (16 - nbits) == in_src << (16 - nbits)
  wire [15:0] isr_sh  = in_dir ? (((isr << 1) << nm1) | idata) : (((isr >> 1) >> nm1) | (in_src << sh16));
  wire [4:0]  cnt_sum = (({1'b0, isr_cnt} + {1'b0, nbits}) > 6'd16) ? 5'd16 : (isr_cnt + nbits);
  // autopush threshold cnt_sum >= push_th, as nbits - 1 >= push_th - isr_cnt - 1
  // (the subtraction is state-only, so only a 4-bit compare is left after the
  // instruction).  cnt_sum saturates at 16, so a threshold above 16 never hits.
  wire [5:0]  ap_e    = {1'b0, push_th} - {1'b0, isr_cnt} - 6'd1;
  wire        ap_ok   = ~(push_th[4] & (push_th[3:0] != 4'd0));      // push_th <= 16
  wire        ap_hit  = ap_ok & (ap_e[5] | (~ap_e[4] & (nm1 >= ap_e[3:0])));
  // OUT path (autopull refills the OSR in the same instruction)
  wire        refill   = autopull & osre & ~tx_empty;
  wire        out_stall = autopull & osre & tx_empty;   // OUT stalls (state only)
  wire [15:0] osr_src  = refill ? tx_data : osr;
  wire [4:0]  osr_csrc = refill ? 5'd0 : osr_cnt;
  wire [15:0] odata    = out_dir ? (osr_src >> sh16) : (osr_src & mask_n);
  wire [15:0] osr_sh   = out_dir ? ((osr_src << 1) << nm1) : ((osr_src >> 1) >> nm1);
  wire [4:0]  osr_csum = (({1'b0, osr_csrc} + {1'b0, nbits}) > 6'd16) ? 5'd16 : (osr_csrc + nbits);
  // Universal PHY Line-Code & Stuffing Unit (state-only 1-bit parallel path)
  wire        lc_en       = (lc_mode != 2'd0) || (lc_stuff != 3'd0) || lc_diff;
  wire        lc_1b_pins  = (a[3:0] == 4'd1) && (f3 == 3'd0);
  wire        lc_in_act   = lc_en && is_in  && lc_1b_pins;
  wire        lc_out_act  = lc_en && is_out && lc_1b_pins;
  wire        lc_stuff_en = (lc_stuff != 3'd0) && !lc_mode[1];
  wire        lc_stf_due  = lc_stuff_en && (lc_run >= lc_stuff);

  wire        lc_tx_raw   = out_dir ? osr_src[15] : osr_src[0];
  wire        lc_tx_ntog  = (lc_tx_raw != lc_pol);
  reg         lc_tx_wire, lc_tx_hold, lc_tx_np, lc_tx_nh;
  reg  [2:0]  lc_tx_nr;
  always @* begin
    lc_tx_wire = lc_tx_raw;
    lc_tx_hold = 1'b0;
    lc_tx_np   = lc_prev;
    lc_tx_nh   = lc_half;
    lc_tx_nr   = lc_run;
    case (lc_mode)
      2'd0: begin // NRZ + optional CAN/HDLC bit-stuffing
        if (lc_stf_due) begin
          lc_tx_wire = ~lc_prev; lc_tx_hold = 1'b1; lc_tx_np = ~lc_prev; lc_tx_nr = 3'd1;
        end else begin
          lc_tx_wire = lc_tx_raw; lc_tx_np = lc_tx_raw;
          lc_tx_nr   = (lc_run != 3'd0 && lc_tx_raw == lc_prev) ? (lc_run + 3'd1) : 3'd1;
        end
      end
      2'd1: begin // NRZI + optional USB/HDLC bit-stuffing
        if (lc_stf_due) begin
          lc_tx_wire = ~lc_prev; lc_tx_hold = 1'b1; lc_tx_np = ~lc_prev; lc_tx_nr = 3'd0;
        end else begin
          lc_tx_wire = lc_tx_ntog ? lc_prev : ~lc_prev;
          lc_tx_np   = lc_tx_wire;
          lc_tx_nr   = lc_tx_ntog ? (lc_run + 3'd1) : 3'd0;
        end
      end
      2'd2: begin // Manchester (lc_pol=0: Thomas, lc_pol=1: IEEE 802.3)
        if (!lc_half) begin
          lc_tx_wire = lc_tx_raw ^ lc_pol; lc_tx_hold = 1'b1; lc_tx_nh = 1'b1;
        end else begin
          lc_tx_wire = ~(lc_tx_raw ^ lc_pol); lc_tx_hold = 1'b0; lc_tx_nh = 1'b0;
        end
      end
      default: begin // BMC (USB-PD / S/PDIF)
        if (!lc_half) begin
          lc_tx_wire = ~lc_prev; lc_tx_hold = 1'b1; lc_tx_np = ~lc_prev; lc_tx_nh = 1'b1;
        end else begin
          lc_tx_wire = lc_tx_ntog ? ~lc_prev : lc_prev;
          lc_tx_hold = 1'b0; lc_tx_np = lc_tx_wire; lc_tx_nh = 1'b0;
        end
      end
    endcase
  end
  wire [15:0] lc_out_val   = lc_diff ? {14'h0, ~lc_tx_wire, lc_tx_wire} : {15'h0, lc_tx_wire};
  wire [15:0] lc_osr_sh    = out_dir ? {osr_src[14:0], 1'b0} : {1'b0, osr_src[15:1]};
  wire [4:0]  lc_osr_csum  = (osr_csrc == 5'd16) ? 5'd16 : (osr_csrc + 5'd1);
  wire        eff_out_stall = out_stall & ~(lc_out_act & lc_stf_due);

  wire        lc_rx_wire  = rin[0];
  wire        lc_rx_same  = (lc_rx_wire == lc_prev);
  reg         lc_rx_bit, lc_rx_supp, lc_rx_np, lc_rx_nh, lc_rx_ne;
  reg  [2:0]  lc_rx_nr;
  always @* begin
    lc_rx_bit  = lc_rx_wire;
    lc_rx_supp = 1'b0;
    lc_rx_np   = lc_prev;
    lc_rx_nh   = lc_half;
    lc_rx_ne   = lc_err;
    lc_rx_nr   = lc_run;
    case (lc_mode)
      2'd0: begin // NRZ + unstuffing
        if (lc_stf_due) begin
          lc_rx_supp = 1'b1; lc_rx_np = lc_rx_wire; lc_rx_nr = 3'd1; lc_rx_ne = lc_err | lc_rx_same;
        end else begin
          lc_rx_bit = lc_rx_wire; lc_rx_np = lc_rx_wire;
          lc_rx_nr  = (lc_run != 3'd0 && lc_rx_same) ? (lc_run + 3'd1) : 3'd1;
        end
      end
      2'd1: begin // NRZI + unstuffing
        if (lc_stf_due) begin
          lc_rx_supp = 1'b1; lc_rx_np = lc_rx_wire; lc_rx_nr = 3'd0; lc_rx_ne = lc_err | lc_rx_same;
        end else begin
          lc_rx_bit = lc_rx_same ^ lc_pol; lc_rx_np = lc_rx_wire;
          lc_rx_nr  = lc_rx_same ? (lc_run + 3'd1) : 3'd0;
        end
      end
      2'd2: begin // Manchester
        if (!lc_half) begin
          lc_rx_supp = 1'b1; lc_rx_np = lc_rx_wire; lc_rx_nh = 1'b1;
        end else begin
          lc_rx_bit = lc_prev ^ lc_pol; lc_rx_nh = 1'b0; lc_rx_ne = lc_err | lc_rx_same;
        end
      end
      default: begin // BMC
        if (!lc_half) begin
          lc_rx_supp = 1'b1; lc_rx_ne = lc_err | lc_rx_same; lc_rx_np = lc_rx_wire; lc_rx_nh = 1'b1;
        end else begin
          lc_rx_bit = (~lc_rx_same) ^ lc_pol; lc_rx_np = lc_rx_wire; lc_rx_nh = 1'b0;
        end
      end
    endcase
  end
  wire [15:0] lc_isr_sh   = in_dir ? {isr[14:0], lc_rx_bit} : {lc_rx_bit, isr[15:1]};
  wire [4:0]  lc_cnt_sum  = (isr_cnt == 5'd16) ? 5'd16 : (isr_cnt + 5'd1);
  wire        lc_ap_hit   = ap_ok & (lc_cnt_sum >= push_th);

  // CRC is fed by 1-bit IN / OUT shifts only (taps decoded/raw bit when LCU active)
  wire        crc_bit = lc_in_act ? lc_rx_bit : (lc_out_act ? lc_tx_raw :
                        (is_in ? in_src[0] : (out_dir ? osr_src[sh16] : osr_src[0])));
  wire [31:0] crc_out = crc_step(crc, crc_bit, crc_reflect, crc_wide, {crc_poly_hi, crc_poly});
  // right-justified push data.  PUSH: ISR >> (16 - isr_cnt) (state only).
  // IN with autopush: isr_sh >> (16 - cnt_sum) without a second late shift:
  // if isr_cnt + nbits <= 16 it is (ISR >> (16 - isr_cnt)) | (idata << isr_cnt),
  // else cnt_sum saturates at 16 and it is isr_sh itself.
  wire [15:0] j_isr   = in_dir ? isr : (isr >> (5'd16 - isr_cnt));
  wire [3:0]  fit_e   = 4'd15 - isr_cnt[3:0];
  wire        in_fit  = ~isr_cnt[4] & (nm1 <= fit_e);        // isr_cnt + nbits <= 16
  wire [15:0] j_in    = (in_dir | ~in_fit) ? isr_sh : (j_isr | (idata << isr_cnt));
  wire [15:0] lc_j_in = (in_dir | isr_cnt[4]) ? lc_isr_sh : (j_isr | ({15'h0, lc_rx_bit} << isr_cnt[3:0]));
  wire [15:0] j_out   = is_in ? (lc_in_act ? lc_j_in : j_in) : j_isr;

  always @* begin
    stall    = 1'b0;
    jump     = 1'b0;
    jtarget  = {AW{1'b0}};
    nx       = x;
    ny       = y;
    nisr     = isr;
    nosr     = osr;
    ncrc     = crc;
    nisr_cnt = isr_cnt;
    nosr_cnt = osr_cnt;
    nlc_prev = lc_prev;
    nlc_half = lc_half;
    nlc_err  = lc_err;
    nlc_run  = lc_run;
    mw_en    = 1'b0;
    mw_dir   = 1'b0;
    tx_pop   = 1'b0;
    rx_push  = 1'b0;
    rx_data  = 16'h0;
    flag_set = 8'h0;
    flag_clr = 8'h0;
    srcv     = 16'h0;
    movv     = 16'h0;
    cond     = 1'b0;
    wsat     = 1'b0;
    simm     = {{8{a[7]}}, a[7:0]};
    crc_feed = 1'b0;

    (* parallel_case *)
    case (1'b1)   // one-hot opcode (reserved opcodes: none set => NOP)
      // ------------------------------------------------------------ JMP
      is_jmp: begin
        case (a[10:7])
          4'd0:  cond = 1'b1;
          4'd1:  cond = (x == 16'h0);
          4'd2:  begin cond = (x != 16'h0); nx = x - 16'h1; end
          4'd3:  cond = (y == 16'h0);
          4'd4:  begin cond = (y != 16'h0); ny = y - 16'h1; end
          4'd5:  cond = (x != y);
          4'd6:  cond = pins[jmp_pin];
          4'd7:  cond = ~osre;
          4'd8:  cond = ~pins[jmp_pin];
          4'd9:  cond = ~tx_empty;
          4'd10: cond = ~rx_full;
          default: cond = 1'b0;
        endcase
        jump    = cond;
        jtarget = (pc & ~PM) | (a[AW-1:0] & PM);
      end

      // ------------------------------------------------------------ WAIT
      is_wait: begin
        case (a[9:8])
          2'd0: wsat = (pins[a[4:0]] == a[10]);
          2'd1: wsat = (rin[a[4:0]] == a[10]);
          2'd2: begin
            wsat = (flags[a[2:0]] == a[10]);
            if (wsat && a[10]) flag_clr[a[2:0]] = 1'b1;
          end
          default: wsat = (((rin[15:0] & y) == x) == a[10]);
        endcase
        stall = ~wsat;
        if (stall) flag_clr = 8'h0;
      end

      // ------------------------------------------------------------ IN
      is_in: begin
        if (lc_in_act) begin
          nlc_prev = lc_rx_np; nlc_half = lc_rx_nh; nlc_err = lc_rx_ne; nlc_run = lc_rx_nr;
          if (!lc_rx_supp) begin
            crc_feed = crc_src[1];
            if (autopush && lc_ap_hit) begin
              if (rx_full) begin
                stall = 1'b1; crc_feed = 1'b0;
                nlc_prev = lc_prev; nlc_half = lc_half; nlc_err = lc_err; nlc_run = lc_run;
              end else begin
                rx_push  = 1'b1;
                rx_data  = j_out;
                nisr     = 16'h0;
                nisr_cnt = 5'd0;
              end
            end else begin
              nisr     = lc_isr_sh;
              nisr_cnt = lc_cnt_sum;
            end
          end
        end else begin
          crc_feed = crc_src[1] && (nbits == 5'd1);
          if (autopush && ap_hit) begin                             // cnt_sum >= push_th
            if (rx_full) begin stall = 1'b1; crc_feed = 1'b0; end
            else begin
              rx_push  = 1'b1;
              rx_data  = j_out;
              nisr     = 16'h0;
              nisr_cnt = 5'd0;
            end
          end else begin
            nisr     = isr_sh;
            nisr_cnt = cnt_sum;
          end
        end
      end

      // ------------------------------------------------------------ OUT
      is_out: begin
        if (eff_out_stall) stall = 1'b1;
        if (lc_out_act) begin
          nlc_prev = lc_tx_np; nlc_half = lc_tx_nh; nlc_run = lc_tx_nr;
          if (!lc_tx_hold) begin
            tx_pop   = refill;
            nosr     = lc_osr_sh;
            nosr_cnt = lc_osr_csum;
            crc_feed = crc_src[0];
          end
        end else begin
          tx_pop   = refill;
          nosr     = osr_sh;
          nosr_cnt = osr_csum;
          crc_feed = crc_src[0] && (nbits == 5'd1);
        end
        case (f3)
          3'd0: mw_en = 1'b1;                                       // PINS
          3'd1: nx = odata;
          3'd2: ny = odata;
          3'd3: ;                                                   // NULL
          3'd4: begin mw_en = 1'b1; mw_dir = 1'b1; end
          3'd5: begin jump = 1'b1; jtarget = odata[AW-1:0]; end
          3'd6: begin nisr = odata; nisr_cnt = nbits; end
          default: ;
        endcase
      end

      // ------------------------------------------------------------ PUSH / PULL
      is_pp: begin
        if (a[10]) begin                                            // PULL
          if (!(a[9] && !osre)) begin
            if (tx_empty) begin
              if (a[8]) stall = 1'b1;
              else begin nosr = x; nosr_cnt = 5'd0; end
            end else begin
              tx_pop = 1'b1; nosr = tx_data; nosr_cnt = 5'd0;
            end
          end
        end else begin                                              // PUSH
          if (!(a[9] && (isr_cnt < push_th))) begin
            if (rx_full && a[8]) stall = 1'b1;
            else begin
              rx_push  = ~rx_full;
              rx_data  = j_out;
              nisr     = 16'h0;
              nisr_cnt = 5'd0;
            end
          end
        end
      end

      // ------------------------------------------------------------ MOV
      is_mov: begin
        case (a[3:0])
          4'd0: srcv = rin[15:0];
          4'd1: srcv = x;
          4'd2: srcv = y;
          4'd3: srcv = 16'h0;
          4'd4: srcv = crc[15:0];
          4'd5: srcv = time_i;
          4'd6: srcv = isr;
          4'd7: srcv = osr;
          4'd8: srcv = status;
          4'd9: srcv = crc[31:16];
          default: srcv = 16'h0;
        endcase
        case (a[7:6])
          2'd0: movv = srcv;
          2'd1: movv = ~srcv;
          2'd2: movv = rev16(srcv);
          default: movv = {srcv[7:0], srcv[15:8]};
        endcase
        case (f3)
          3'd0: mw_en = 1'b1;
          3'd1: nx = movv;
          3'd2: ny = movv;
          3'd3: ncrc = crc_wide ? {movv, movv} : {16'h0, movv};
          3'd4: begin mw_en = 1'b1; mw_dir = 1'b1; end
          3'd5: begin jump = 1'b1; jtarget = movv[AW-1:0]; end
          3'd6: begin
            nisr = movv; nisr_cnt = 5'd0;
            nlc_prev = rin[0]; nlc_half = 1'b0; nlc_err = 1'b0; nlc_run = 3'd0;
          end
          default: begin nosr = movv; nosr_cnt = 5'd0; end
        endcase
      end

      // ------------------------------------------------------------ FLAG
      is_flag: begin
        if (a[10:9] == 2'd0) flag_set[a[2:0]] = 1'b1;
        else if (a[10:9] == 2'd1) flag_clr[a[2:0]] = 1'b1;
      end

      // ------------------------------------------------------------ SET
      is_set: begin
        case (f3)
          3'd0: begin                            // SET window: also re-arms TX LCU
            mw_en = 1'b1;
            nlc_prev = a[0]; nlc_half = 1'b0; nlc_run = 3'd0;
          end
          3'd1: nx = {8'h0, a[7:0]};
          3'd2: ny = {8'h0, a[7:0]};
          3'd3: ncrc = {24'h0, a[7:0]};
          3'd4: begin mw_en = 1'b1; mw_dir = 1'b1; end
          3'd5: nx = {a[7:0], x[7:0]};
          3'd6: ny = {a[7:0], y[7:0]};
          default: ;
        endcase
      end

      // ------------------------------------------------------------ ADD
      is_add: begin
        if (a[10]) ny = y + simm;
        else       nx = x + simm;
      end

      default: ;  // reserved opcodes execute as NOP
    endcase

    if (crc_feed) ncrc = crc_out;

    // A stalled instruction changes nothing but the side-set pins.  WAIT,
    // PUSH, PULL and IN already leave every register and strobe untouched
    // on their stall branches above, so only OUT (whose stall condition is
    // state-only) needs the hold here.  This keeps the late WAIT condition
    // off the X/Y/ISR/OSR/CRC/pin/FIFO paths; it still gates PC and delay.
    if (!go || (is_out && eff_out_stall)) begin
      // nothing but side-set happens
      jump     = 1'b0;
      nx       = x;
      ny       = y;
      nisr     = isr;
      nosr     = osr;
      ncrc     = crc;
      nisr_cnt = isr_cnt;
      nosr_cnt = osr_cnt;
      nlc_prev = lc_prev;
      nlc_half = lc_half;
      nlc_err  = lc_err;
      nlc_run  = lc_run;
      mw_en    = 1'b0;
      tx_pop   = 1'b0;
      rx_push  = 1'b0;
      flag_set = 8'h0;
      flag_clr = 8'h0;
    end
  end


  // ---------------------------------------------------------------- pin writes
  // main op write (OUT/MOV: OUT_BASE/OUT_COUNT window, SET: SET_BASE/SET_COUNT)
  // The windows (masks rotated to their base) depend only on configuration
  // registers, so both are formed before the late, SRAM-derived is_set picks
  // one; only the data goes through a rotator after the SRAM.
  wire [15:0] set_m16  = mask16({1'b0, set_cnt});
  wire [15:0] out_m16  = mask16(out_cnt > 5'd16 ? 5'd16 : out_cnt);
  wire [31:0] set_mask = rotl32({16'h0, set_m16}, set_base);
  wire [31:0] out_mask = rotl32({16'h0, out_m16}, out_base);
  wire [15:0] mw_dout  = is_out ? (lc_out_act ? lc_out_val : odata) : movv;
  wire [31:0] mw_mask  = is_set ? set_mask : out_mask;
  wire [31:0] mw_val   = is_set ? rotl32({24'h0, a[7:0] & set_m16[7:0]}, set_base)
                                : rotl32({16'h0, mw_dout & out_m16}, out_base);
  // side-set write (applied whenever the instruction is presented, even if stalled)
  wire        sw_en   = go & side_en & (side_cnt != 2'd0);
  wire [15:0] sw_m16  = mask16({3'b0, side_cnt});
  wire [31:0] sw_mask = rotl32({16'h0, sw_m16}, side_base);
  wire [31:0] sw_val  = rotl32({16'h0, {13'h0, side_v} & sw_m16}, side_base);

  // classify into value / direction writes (open-drain: value write => dir = ~v, value = 0)
  wire        m_isdir = mw_dir;
  wire        s_isdir = side_pindir;
  wire [31:0] m_vm = (mw_en & ~m_isdir) ? mw_mask : 32'h0;
  wire [31:0] m_dm = (mw_en & (m_isdir | od)) ? mw_mask : 32'h0;
  wire [31:0] m_dv = m_isdir ? mw_val : ~mw_val;
  wire [31:0] m_vv = od ? 32'h0 : mw_val;
  wire [31:0] s_vm = (sw_en & ~s_isdir) ? sw_mask : 32'h0;
  wire [31:0] s_dm = (sw_en & (s_isdir | od)) ? sw_mask : 32'h0;
  wire [31:0] s_dv = s_isdir ? sw_val : ~sw_val;
  wire [31:0] s_vv = od ? 32'h0 : sw_val;

  assign pv_mask = m_vm | s_vm;
  assign pv_val  = (s_vv & s_vm) | (m_vv & m_vm & ~s_vm);
  assign pd_mask = m_dm | s_dm;
  assign pd_val  = (s_dv & s_dm) | (m_dv & m_dm & ~s_dm);

  assign exec_done = exec_valid & ~stall;

  // ---------------------------------------------------------------- sequential
  wire [AW-1:0] pc_inc = ((pc & PM) == (wrap_top & PM)) ? ((pc & ~PM) | (wrap_bot & PM)) : pc + 1'b1;

  // next PC is computed combinationally so the cluster can fetch imem[pc_next]
  // into ir_q in the same cycle: the IMEM read mux leaves the execute path.
  always @* begin
    pc_next = pc;
    if (go && !stall) begin
      if (jump)             pc_next = jtarget;
      else if (!exec_valid) pc_next = pc_inc;
    end
    if (pc_we) pc_next = pc_wdata;
  end

  always @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      pc      <= {AW{1'b0}};
      ir_q    <= 24'h0;
      x       <= 16'h0;
      y       <= 16'h0;
      isr     <= 16'h0;
      osr     <= 16'h0;
      crc     <= 32'h0;
      isr_cnt <= 5'd0;
      osr_cnt <= 5'd16;
      dly     <= 5'd0;
      lc_prev <= 1'b0;
      lc_half <= 1'b0;
      lc_err  <= 1'b0;
      lc_run  <= 3'd0;
    end else begin
      pc   <= pc_next;
      ir_q <= imem_next;
      // nx..nosr_cnt already equal the current values unless the
      // instruction completes (see the hold at the end of the execute block)
      x       <= nx;
      y       <= ny;
      isr     <= nisr;
      osr     <= nosr;
      crc     <= ncrc;
      isr_cnt <= nisr_cnt;
      osr_cnt <= nosr_cnt;
      lc_prev <= nlc_prev;
      lc_half <= nlc_half;
      lc_err  <= nlc_err;
      lc_run  <= nlc_run;
      if (go && !stall) begin
        dly     <= idly;
      end else if (tick && !exec_valid && dly != 5'd0) begin
        dly <= dly - 5'd1;
      end
      if (pc_we) dly <= 5'd0;
      if (restart) begin
        isr     <= 16'h0;
        osr     <= 16'h0;
        isr_cnt <= 5'd0;
        osr_cnt <= 5'd16;
        dly     <= 5'd0;
        lc_prev <= 1'b0;
        lc_half <= 1'b0;
        lc_err  <= 1'b0;
        lc_run  <= 3'd0;
      end
    end
  end

  // ---------------------------------------------------------------- formal
`ifdef FORMAL
  reg f_init = 1'b1;
  always @(posedge clk) f_init <= 1'b0;
  always @* if (f_init) assume (!rst_n);   // start in reset
  // contract with pg_cluster: a bank word's bits [31:24] are its predecode
  wire [7:0] f_pd;
  pg_predecode f_u_pd (.w(imem_next), .pd(f_pd));
  always @* if (EXT_IR) assume (imem_pd == f_pd);
  reg f_past = 1'b0;
  always @(posedge clk) f_past <= 1'b1;
  wire f_host = pc_we | restart;

  always @* if (rst_n) begin
    assert (isr_cnt <= 5'd16);                 // shift counters never exceed width
    assert (osr_cnt <= 5'd16);
    if (rx_push) assert (!rx_full);            // never push into a full FIFO
    if (tx_pop)  assert (!tx_empty);           // never pop an empty FIFO
    if (exec_done) assert (exec_valid);
    if (!go) assert (!rx_push && !tx_pop && flag_set == 8'h0 && flag_clr == 8'h0 && pv_mask == 32'h0 && pd_mask == 32'h0);
    // never late, for any program: an issued instruction can only be held up
    // by a WAIT whose condition is not met yet or by the FIFO it needs (RX
    // full, TX empty), which are the program's own stated synchronisation
    // points; every other instruction completes in its issue cycle, and the
    // delay properties below then fix the cycle of the next issue exactly.
    if (go && stall) assert (is_wait || rx_full || tx_empty);
  end

  always @(posedge clk) if (f_past && rst_n && $past(rst_n) && !$past(f_host)) begin
    // a stalled instruction has no architectural side effect
    if ($past(go && stall)) begin
      assert (pc == $past(pc));
      assert (x == $past(x) && y == $past(y) && crc == $past(crc));
      assert (isr == $past(isr) && osr == $past(osr));
      assert (isr_cnt == $past(isr_cnt) && osr_cnt == $past(osr_cnt));
    end
    // cycle-exact timing: a completed instruction loads exactly its delay ...
    if ($past(go && !stall)) assert (dly == $past(idly));
    // ... and every tick of delay counts down by one without executing
    if ($past(!exec_valid && tick && dly != 5'd0)) begin
      assert (dly == $past(dly) - 5'd1);
      assert (pc == $past(pc) && x == $past(x) && osr_cnt == $past(osr_cnt));
    end
    // no tick, no exec => frozen
    if ($past(!tick && !exec_valid)) assert (pc == $past(pc) && dly == $past(dly) && x == $past(x));
  end
`endif

endmodule

// Instruction predecode, stored in bits [31:24] of every bank word next to
// the 24-bit instruction (pg_cluster computes it on the host write path;
// pg_core computes it for an EXEC word from its register).  It is a pure
// function of the instruction, so it changes nothing architecturally; it
// only moves decode logic off the SRAM-output timing path.  It is 0 for a
// zero word (JMP 0), so a zeroed bank stays consistent.
/* verilator lint_off DECLFILENAME */
/* verilator lint_off UNUSEDSIGNAL */
module pg_predecode (
    input  wire [23:0] w,
    output wire [7:0]  pd
);
  wire [3:0] op = w[23:20];
  wire [3:0] sh = 4'd0 - w[3:0];          // 16 - nbits (mod 16); nbits = 1..16, 0 => 16
  assign pd[2:0] = sh[3:1];               // (sh[0] is w[0])
  assign pd[3]   = (op == 4'd2);          // IN
  assign pd[4]   = (op == 4'd3);          // OUT
  assign pd[5]   = (op == 4'd4);          // PUSH / PULL
  assign pd[6]   = (op == 4'd5);          // MOV
  assign pd[7]   = (op == 4'd7);          // SET
endmodule
/* verilator lint_on UNUSEDSIGNAL */
/* verilator lint_on DECLFILENAME */
