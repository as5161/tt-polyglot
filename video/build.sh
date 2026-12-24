#!/bin/sh
# The film, from the RTL, the captures and the layout to polyglot.mp4.
#   video/build.sh OUT_DIR tt_submission/
# Needs verilator, yosys, ffmpeg, Chrome, npm, sigrok-cli, and from pip: python-sat, playwright,
# klayout, fonttools, brotli, opencv-python-headless.
# SPDX-License-Identifier: Apache-2.0
set -e
here=$(cd "$(dirname "$0")" && pwd)
root=$(dirname "$here")
out=${1:?usage: build.sh OUT_DIR tt_submission/}
sub=${2:?usage: build.sh OUT_DIR tt_submission/}
FONT=5.3.1
mkdir -p "$out"
[ -f "$root/build/rtl/libchip.so" ] || "$root/test/rtl/build.sh" "$root/build/rtl"
[ -f "$root/build/chip.aag" ] || "$root/tools/prove/chip_aig.sh" "$root/build/chip.aag"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
(cd "$tmp" && npm pack --silent @fontsource-variable/recursive@$FONT > /dev/null && tar xzf fontsource-variable-recursive-$FONT.tgz)
python3 "$here/data.py" "$out"
python3 "$here/assets.py" "$out" "$sub" "$tmp/package/files/recursive-latin-mono-normal.woff2"
cp "$here/film.html" "$here/film.js" "$out/"
python3 "$here/render.py" "$out" --cues
python3 "$here/sound.py" "$out/cues.json" 125 "$out/sound.wav"
n=$(nproc)
i=0
pids=
while [ $i -lt "$n" ]; do
  python3 "$here/render.py" "$out" --part $i/"$n" & pids="$pids $!"
  i=$((i + 1))
done
for p in $pids; do wait "$p"; done
python3 "$here/render.py" "$out" --join "$out/sound.wav"
# the poster, and the layout for the README
python3 "$here/render.py" "$out" --stills 78
ffmpeg -y -v error -i "$out/still_078.00.jpg" -vf scale=1280:-1 -q:v 4 "$out/film.jpg"
ffmpeg -y -v error -i "$out/layout.jpg" -vf scale=1400:-1 -q:v 5 "$out/layout_small.jpg"
ls -la "$out"/polyglot.mp4 "$out"/film.jpg "$out"/layout_small.jpg
