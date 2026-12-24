#!/bin/sh
# Build the playground, a static site, in OUTDIR.
#   playground/build.sh OUTDIR
# Needs verilator 5, emscripten, yosys, node/npm, pip and libsigrokdecode's
# decoders (apt install verilator emscripten yosys libsigrokdecode4).
# SPDX-License-Identifier: Apache-2.0
set -e
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/.." && pwd)
out=${1:?usage: build.sh OUTDIR}
mkdir -p "$out"
out=$(cd "$out" && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
PYODIDE=314.0.8
PYSAT=1.9.dev27
FONT=5.3.1
VROOT=${VERILATOR_ROOT:-$(verilator --getenv VERILATOR_ROOT)}

# 1. The chip: src/ through Verilator and Emscripten.
src=$root/src
verilator --cc -O3 --x-assign fast --x-initial fast --no-timing -Wno-fatal -Wno-lint -Wno-style -Wno-MULTITOP \
  --top-module tt_um_polyglot --prefix Vrtl --Mdir "$tmp/rtl" "$src/project.v" "$src/pg_host_spi.v" "$src/pg_cluster.v" \
  "$src/pg_core.v" "$src/pg_fifo.v" "$src/pg_bank.v" > "$tmp/log" 2>&1 || { cat "$tmp/log"; exit 1; }
CXX="em++ -std=c++17 -O3 -DVL_IGNORE_UNKNOWN_ARCH -I$VROOT/include -I$VROOT/include/vltstd -I$tmp/rtl"
ls "$tmp"/rtl/*.cpp "$VROOT/include/verilated.cpp" "$VROOT/include/verilated_threads.cpp" "$here/chip_wasm.cpp" |
  xargs -P "$(nproc)" -I{} sh -c "$CXX -c {} -o $tmp/\$(basename {} .cpp).o"
fns=$(sed -n 's/^[A-Za-z_].*[ *]\(chip_[a-z_]*\)(.*/_\1/p' "$root/test/rtl/chip.cpp" | sort -u | paste -sd, -)
em++ -O3 "$tmp"/*.o -sMODULARIZE=1 -sEXPORT_NAME=PolyglotChip -sALLOW_MEMORY_GROWTH=1 -sENVIRONMENT=web,worker \
  -sFILESYSTEM=0 -sEXPORT_ES6=1 -sEXPORTED_FUNCTIONS="_malloc,_free,$fns" -o "$out/chip.mjs"

# 2. The same RTL as an and-inverter graph, for the prover.
"$root/tools/prove/chip_aig.sh" "$tmp/chip.aag"

# 3. The repository's Python, its programs and tests, and sigrok's decoders.
code=$tmp/code
mkdir -p "$code"
(cd "$root" && tar cf - --exclude=__pycache__ tools/polyglot tools/prove programs heldout test/sigrok test/proto test/learn \
   test/rtl/rtl_bench.py playground/bridge.py fpga/basys3/*.pga docs/programs.md) | tar xf - -C "$code"
cp "$tmp/chip.aag" "$code/chip.aag"
for d in ${SIGROKDECODE_DIR:-/usr/share/libsigrokdecode/decoders}; do dec=$d; done
cp -r "$dec" "$code/decoders"
find "$code" -name __pycache__ -prune -exec rm -rf {} +
rm -f "$out/code.zip"
(cd "$code" && python3 - "$out/code.zip" <<'PY'
import os, sys, zipfile
with zipfile.ZipFile(sys.argv[1], "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
    for d, _, fs in sorted(os.walk(".")):
        for f in sorted(fs):
            p = os.path.join(d, f)
            z.writestr(zipfile.ZipInfo(os.path.relpath(p, "."), (2026, 1, 1, 0, 0, 0)), open(p, "rb").read(), zipfile.ZIP_DEFLATED, 9)
PY
)

# 4. Python and the SAT solver for the browser, from npm and PyPI, served from the same place.
(cd "$tmp" && npm pack --silent pyodide@$PYODIDE > /dev/null && tar xzf pyodide-$PYODIDE.tgz)
mkdir -p "$out/pyodide"
(cd "$tmp/package" && cp pyodide.mjs pyodide.asm.mjs pyodide.asm.wasm python_stdlib.zip pyodide-lock.json "$out/pyodide/")
pip download --quiet --no-deps --platform pyemscripten_2026_0_wasm32 --python-version 314 --only-binary=:all: \
  -d "$tmp/wheel" python-sat==$PYSAT
cp "$tmp"/wheel/python_sat-*.whl "$out/pyodide/python_sat.zip"

# 5. The page and its typeface.
cp "$here/index.html" "$here/style.css" "$here/app.js" "$here/worker.js" "$here/viewer.html" "$here/remotes.json" "$out/"
(cd "$tmp" && npm pack --silent @fontsource-variable/recursive@$FONT > /dev/null && tar xzf fontsource-variable-recursive-$FONT.tgz)
cp "$tmp/package/files/recursive-latin-mono-normal.woff2" "$out/recursive.woff2"

# 6. A first result for the page to show while it loads, and a test of all of it.
node "$here/prerun.mjs" "$out"
du -sh "$out"
