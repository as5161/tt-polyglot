#!/usr/bin/env python3
"""Mutation testing of the verification environment.

Each mutant injects one realistic RTL bug.  The co-simulation must detect
every mutant; a surviving mutant means a hole in the stimulus/checker.

SPDX-License-Identifier: Apache-2.0
"""
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.abspath(os.path.join(HERE, "..", "..", "src"))

MUTANTS = [
    ("pg_core.v", "4'd2:  begin cond = (x != 16'h0); nx = x - 16'h1; end",
     "4'd2:  begin cond = (x != 16'h0); nx = x - 16'h2; end", "X-- decrements by 2"),
    ("pg_core.v", "4'd5:  cond = (x != y);", "4'd5:  cond = (x == y);", "X!=Y inverted"),
    ("pg_core.v", "4'd7:  cond = ~osre;", "4'd7:  cond = osre;", "!OSRE inverted"),
    ("pg_core.v", "wire        osre    = (osr_cnt >= pull_th);", "wire        osre    = (osr_cnt > pull_th);",
     "OSR-empty off by one"),
    # cnt_sum >= push_th is computed as nbits - 1 >= push_th - isr_cnt - 1 (see pg_core.v)
    ("pg_core.v", "(~ap_e[4] & (nm1 >= ap_e[3:0])));", "(~ap_e[4] & (nm1 > ap_e[3:0])));",
     "autopush threshold off by one"),
    ("pg_core.v", "wire [15:0] j_out   = is_in ? (lc_in_act ? lc_j_in : j_in) : j_isr;",
     "wire [15:0] j_out   = is_in ? isr_sh : isr;", "push not right-justified"),
    # (nm1 < fit_e) would be an equivalent mutant: at isr_cnt + nbits == 16 both branches agree
    ("pg_core.v", "wire        in_fit  = ~isr_cnt[4] & (nm1 <= fit_e);",
     "wire        in_fit  = ~isr_cnt[4] & ({1'b0, nm1} <= {1'b0, fit_e} + 5'd1);", "autopush justify: fit test off by one"),
    ("pg_core.v", "wire        ap_hit  = ap_ok & (", "wire        ap_hit  = (",
     "autopush threshold > 16 hits"),
    ("pg_core.v", "if (!go || (is_out && eff_out_stall)) begin", "if (!go) begin",
     "stalled OUT still commits"),
    ("pg_core.v", "assign pd[2:0] = sh[3:1];", "assign pd[2:0] = w[3:1];",
     "predecode: shift amount not negated"),
    ("pg_core.v", "assign pd[3]   = (op == 4'd2);          // IN", "assign pd[3]   = (op == 4'd2) & w[19];",
     "predecode: IN lost unless side-set"),
    ("pg_core.v", "wire [7:0]  pd      = exec_valid ? pd_x : (EXT_IR ? imem_pd : pd_q);",
     "wire [7:0]  pd      = EXT_IR ? imem_pd : pd_q;", "EXEC uses the fetched word's predecode"),
    ("pg_cluster.v", ".wdata({bank_wpd, hwdata})", ".wdata({8'h0, hwdata})",
     "bank stores no predecode"),
    ("pg_core.v", "2'd2: movv = rev16(srcv);", "2'd2: movv = srcv;", "MOV bit-reverse missing"),
    ("pg_core.v", "fb = c[0] ^ b;\n          crc_step = {16'h0, (c[15:0] >> 1)", "fb = c[1] ^ b;\n          crc_step = {16'h0, (c[15:0] >> 1)", "reflected CRC taps wrong bit"),
    ("pg_core.v", "assign pv_val  = (s_vv & s_vm) | (m_vv & m_vm & ~s_vm);",
     "assign pv_val  = (m_vv & m_vm) | (s_vv & s_vm & ~m_vm);", "side-set priority swapped"),
    ("pg_core.v", "wire [31:0] m_vv = od ? 32'h0 : mw_val;", "wire [31:0] m_vv = mw_val;",
     "open-drain drives high"),
    ("pg_core.v", "end else if (tick && !exec_valid && dly != 5'd0) begin",
     "end else if (!exec_valid && dly != 5'd0) begin", "delay counts sysclk not ticks"),
    ("pg_core.v", "if (wsat && a[10]) flag_clr[a[2:0]] = 1'b1;", "", "WAIT FLAG doesn't auto-clear"),
    ("pg_core.v", "wire [AW-1:0] pc_inc = ((pc & PM) == (wrap_top & PM)) ? ((pc & ~PM) | (wrap_bot & PM)) : pc + 1'b1;",
     "wire [AW-1:0] pc_inc = pc + 1'b1;", "wrap ignored"),
    ("pg_core.v", "wire [AW-1:0] pc_inc = ((pc & PM) == (wrap_top & PM)) ? ((pc & ~PM) | (wrap_bot & PM)) : pc + 1'b1;",
     "wire [AW-1:0] pc_inc = (pc == wrap_top) ? wrap_bot : pc + 1'b1;", "wrap not in-page (page 1 wraps to page 0)"),
    ("pg_core.v", "        jtarget = (pc & ~PM) | (a[AW-1:0] & PM);",
     "        jtarget = a[AW-1:0] & PM;", "JMP leaves the current page"),
    ("pg_core.v", "3'd5: nx = {a[7:0], x[7:0]};", "3'd5: nx = {a[7:0], 8'h0};", "SET XH clobbers low byte"),
    ("pg_cluster.v", "pout = (pout & ~wq_pvm[i]) | wq_pvv[i];",
     "pout = pout | wq_pvv[i];", "pin write can't clear"),
    ("pg_cluster.v", "      pst <= pout;", "      pst <= pst;", "retimed pin state never updates"),
    ("pg_cluster.v", "for (i = 0; i < NC; i = i + 1) begin   // higher core index wins",
     "for (i = NC - 1; i >= 0; i = i - 1) begin   // higher core index wins", "pin-write priority reversed"),
    ("pg_cluster.v", "wq_pdm[w] <= c_pdm[w][15:0];", "wq_pdm[w] <= c_pvm[w][15:0];", "pindir write uses the pin-value window"),
    ("pg_cluster.v", "end else if (en[c]) begin",
     "end else begin", "divider runs when disabled"),
    ("pg_fifo.v", "assign tx_full  = join_rx ? 1'b1 : (join_tx ? (tx_cnt == 4'd8) : (tx_cnt == 4'd4));",
     "assign tx_full  = join_rx ? 1'b1 : (join_tx ? (tx_cnt == 4'd8) : (tx_cnt == 4'd3));", "FIFO depth 3"),
    ("pg_cluster.v", "end else if (exec_done || restart) begin", "end else if (exec_done) begin",
     "restart doesn't cancel EXEC"),
    ("pg_cluster.v", "wire bank_host = imem_hit && imem_bank == c && !en[c];",
     "wire bank_host = imem_hit && imem_bank == c;", "host can write a running core's bank"),
    ("pg_cluster.v", "wire [7:0]  bank_a = (bank_we | bank_hrd) ? ra : {{(8-AW){1'b0}}, pc_next};",
     "wire [7:0]  bank_a = bank_we ? ra : {{(8-AW){1'b0}}, pc_next};", "IMEM read peek not addressed"),
    ("pg_cluster.v", "assign c_imem[c] = en[c] ? 24'h0 : bank_q[23:0];",
     "assign c_imem[c] = bank_q[23:0];", "IMEM read of a running core leaks fetch"),
    ("pg_bank.v", "    if (we) mem[addr] <= wdata;\n    else    q <= mem[addr];",
     "    if (we) mem[addr] <= wdata;\n    q <= mem[addr];", "bank reads during a write"),
    ("pg_cluster.v", "wire       imem_hit  = (haddr[14:10] == 5'b00001) && (ra < DEPTH);",
     "wire       imem_hit  = (haddr[13:10] == 4'b0001) && (ra < DEPTH);", "IMEM decode ignores A14"),
    ("pg_core.v", "    if (pc_we) pc_next = pc_wdata;\n", "", "host PC write not fetched"),
    ("pg_core.v", "4'd8:  cond = ~pins[jmp_pin];", "4'd8:  cond = ~pins[jmp_pin+1];", "!PIN wrong pin"),
    ('pg_cluster.v', "wire [16:0] div_lim    = {1'b0, div_m1} + {16'd0, eff_carry};", "wire [16:0] div_lim    = {1'b0, div_m1};", 'fractional clkdiv carry ignored'),
    ('pg_cluster.v', 'if (divsync || dpll_sync) begin', 'if (divsync) begin', 'DPLL edge-sync ignored'),
    ('pg_fifo.v', "assign tx_full  = join_rx ? 1'b1 : (join_tx ? (tx_cnt == 4'd8) : (tx_cnt == 4'd4));", "assign tx_full  = join_rx ? 1'b1 : (tx_cnt == 4'd4);", 'FIFO join_tx capped at 4'),
    ('pg_cluster.v', '.clr(fifoclr | join_chg)', '.clr(fifoclr)', 'FIFO_JOIN change keeps stale contents'),
    ('pg_cluster.v', 'wire [31:0] eff_pins = {pins_in[31:8], (loopback & lb_val) | (~loopback & pins_in[7:0])};', 'wire [31:0] eff_pins = pins_in;', 'R_LOOP internal loopback ignored'),
]


def main():
    seeds = int(sys.argv[1]) if len(sys.argv) > 1 else 30
    survived = 0
    tested = 0
    stale = 0
    for fname, old, new, desc in MUTANTS:
        if old == new:
            continue
        tmp = tempfile.mkdtemp()
        for f in os.listdir(SRC):
            if os.path.isfile(os.path.join(SRC, f)):
                shutil.copy(os.path.join(SRC, f), tmp)
        p = os.path.join(tmp, fname)
        s = open(p).read()
        if old not in s:
            # a stale pattern silently shrinks the mutant set: that is a failure, not a skip
            print(f"  [STALE] pattern not found: {desc}")
            stale += 1
            continue
        open(p, "w").write(s.replace(old, new, 1))
        r = subprocess.run([sys.executable, os.path.join(HERE, "run_cosim.py"), "--seeds", str(seeds),
                            "--cycles", "2000", "--src", tmp, "--work", os.path.join(tmp, "work")],
                           capture_output=True, text=True)
        tested += 1
        killed = r.returncode != 0
        survived += not killed
        first = next((ln for ln in r.stdout.splitlines() if "MISMATCH" in ln), "")
        print(f"  [{'KILLED' if killed else 'SURVIVED'}] {desc:36s} {first[:70]}")
        shutil.rmtree(tmp)
    print(f"mutation score: {tested - survived}/{tested} mutants killed, {stale} stale")
    sys.exit(1 if (survived or stale) else 0)


if __name__ == "__main__":
    main()
