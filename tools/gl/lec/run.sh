#!/bin/bash
# Formal equivalence of the RTL in src/ and a tapeout netlist.
#   tools/gl/lec/run.sh NETLIST.v LIBERTY.lib [WORKDIR]
# Needs Yosys (the version the flow used: LibreLane 3.1 / Yosys 0.71; YoWASP
# works: YOSYS=yowasp-yosys), ABC (yosys-abc), Python 3.  Exit 0 only if
# every compared point is proved equal (ABC iprove: UNSATISFIABLE).
set -euo pipefail
NET=$1; LIB=$2; WD=${3:-lec_work}
YOSYS=${YOSYS:-yosys}; ABC=${ABC:-yosys-abc}   # ABC: any build of ABC (apt yosys ships yosys-abc)
mkdir -p "$WD"
here=tools/gl/lec
sed "s#LEC_DIR#$WD#" $here/gold.ys > "$WD/gold.ys"
sed -e "s#LEC_DIR#$WD#" -e "s#LIBERTY#$LIB#" -e "s#NETLIST#$NET#" $here/gate.ys > "$WD/gate.ys"
$YOSYS -q -l "$WD/gold.log" "$WD/gold.ys"
$YOSYS -q -l "$WD/gate.log" "$WD/gate.ys"
( cd "$WD" && python3 "$OLDPWD/$here/lec.py" gold.json gate.json --seqsim )
( cd "$WD" && $ABC -c "read miter_cut.aig; strash; print_stats; iprove" ) | tee "$WD/abc.log"
grep -q "^UNSATISFIABLE" "$WD/abc.log" && echo "EQUIVALENT: every compared point proved equal" && exit 0
echo "NOT PROVED"; exit 1
