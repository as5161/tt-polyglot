"""Does the prover notice?  Bugs planted in a copy of the RTL, one at a time:
each must make a lemma or a program's refinement fail.

    python3 tools/prove/plant.py [WORKDIR]

SPDX-License-Identifier: Apache-2.0
"""
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
BUGS = [
    ("a delay is one tick long", "pg_core.v", "        dly     <= idly;", "        dly     <= idly + 5'd1;"),
    ("a delay counts down twice as fast", "pg_core.v", "dly <= dly - 5'd1;", "dly <= dly - ((dly > 5'd1) ? 5'd2 : 5'd1);"),
    ("the program wraps one word early", "pg_core.v", "((pc & PM) == (wrap_top & PM)) ?", "((pc & PM) == ((wrap_top - 1'b1) & PM)) ?"),
    ("jmp lands on the wrong word", "pg_core.v", "jtarget = (pc & ~PM) | (a[AW-1:0] & PM);", "jtarget = (pc & ~PM) | ((a[AW-1:0] ^ {pc[4], 7'd0} ^ {7'd0, pc[5]}) & PM);"),
    ("flag set waits for the RX FIFO", "pg_core.v", "        if (a[10:9] == 2'd0) flag_set[a[2:0]] = 1'b1;", "        stall = rx_full; if (a[10:9] == 2'd0) flag_set[a[2:0]] = 1'b1;"),
    ("a jump is dropped while the FIFO is full", "pg_core.v", "      if (jump)             pc_next = jtarget;", "      if (jump && !rx_full) pc_next = jtarget;"),
    ("X counts between ticks", "pg_core.v", "      jump     = 1'b0;\n      nx       = x;", "      jump     = 1'b0;"),
    ("side-set hits the next pin", "pg_core.v", "wire [31:0] sw_mask = rotl32({16'h0, sw_m16}, side_base);", "wire [31:0] sw_mask = rotl32({16'h0, sw_m16}, side_base + 5'd1);"),
    ("the divider is one clock long", "pg_cluster.v", "({1'b0, divcnt} >= div_lim)", "({1'b0, divcnt} > div_lim)"),
    ("the fraction is lost now and then", "pg_cluster.v", "frac_acc  <= (clkdiv != 16'd0) ? frac_sum[7:0] : 8'd0;", "frac_acc  <= (clkdiv != 16'd0 && !(&timer)) ? frac_sum[7:0] : 8'd0;"),
    ("cores 0 and 2 share configuration writes", "pg_cluster.v", "wire sel  = host_core && (hc == c);", "wire sel  = host_core && ((hc == c) || (hc == 2 && c == 0 && hn != 3'd5));"),
    ("a running core's memory can be written", "pg_cluster.v", "imem_bank == c && !en[c];", "imem_bank == c;"),
    ("restarting core 3 restarts core 1", "pg_cluster.v", "wire restart = w_ctrl && hwdata[4+c];", "wire restart = w_ctrl && (hwdata[4+c] || (c == 1 && hwdata[7]));"),
    ("core 1 sees core 0's X register", "pg_cluster.v", ".pins(eff_pins), .flags(flags), .time_i(timer),", ".pins(eff_pins), .flags(flags), .time_i(c == 1 ? timer ^ c_x[0] : timer),"),
    ("a full FIFO next door stalls the divider", "pg_cluster.v", "          end else if (en[c]) begin\n            if (divcnt", "          end else if (en[c] && !(c == 2 && rx_full_v[3])) begin\n            if (divcnt"),
]


def run(i, work):
    name, f, a, b = BUGS[i]
    d = os.path.join(work, f"bug{i}")
    shutil.rmtree(d, ignore_errors=True)
    shutil.copytree(os.path.join(ROOT, "src"), d, ignore=shutil.ignore_patterns("macros"))
    p = os.path.join(d, f)
    s = open(p).read()
    if s.count(a) != 1:
        return name, None, f"the line to change occurs {s.count(a)} times"
    open(p, "w").write(s.replace(a, b))
    r = subprocess.run([os.path.join(HERE, "chip_aig.sh"), os.path.join(d, "chip.aag")], env={**os.environ, "SRC": d},
                       capture_output=True, text=True)
    if r.returncode:
        return name, None, r.stdout[-300:] + r.stderr[-300:]
    r = subprocess.run([sys.executable, os.path.join(HERE, "prove.py"), os.path.join(d, "chip.aag")]
                       + [os.path.join(ROOT, "programs", x + ".pga") for x in ("uart_rx", "can_tx", "ws2812", "i2c_target", "stepper_stepdir")],
                       capture_output=True, text=True)
    first = next((x for x in r.stdout.split("\n") if "FAIL" in x), r.stderr[-200:])
    return name, r.returncode != 0 and "FAIL" in r.stdout, first[:170]


def main(argv):
    work = argv[0] if argv else tempfile.mkdtemp()
    with ThreadPoolExecutor(max_workers=os.cpu_count() or 1) as ex:
        res = list(ex.map(lambda i: run(i, work), range(len(BUGS))))
    for name, caught, msg in res:
        print(f"{'caught' if caught else 'ERROR ' if caught is None else 'MISSED'} {name}: {msg}")
    n = sum(1 for r in res if r[1])
    print(f"\n{n}/{len(BUGS)} planted bugs caught")
    return 0 if n == len(BUGS) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
