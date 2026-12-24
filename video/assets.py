"""Fonts, the layers of the layout and a piece of the netlist for the film.

    python3 video/assets.py OUT_DIR tt_submission/ recursive.woff2

tt_submission/ is the artifact of the gds workflow; the font is Recursive (OFL) from
@fontsource-variable/recursive.  Needs klayout, fonttools, brotli, opencv-python-headless.

SPDX-License-Identifier: Apache-2.0
"""
import json
import os
import re
import sys

import cv2
import klayout.lay as lay
import numpy as np
from fontTools.ttLib import TTFont
from fontTools.varLib import instancer

# GDS layer, colour (blue, green, red) from the substrate up
LAYERS = [("activ", 1, (74, 112, 60)), ("poly", 5, (60, 60, 190)), ("metal 1", 8, (150, 120, 60)), ("metal 2", 10, (60, 150, 200)),
          ("metal 3", 30, (170, 170, 90)), ("metal 4", 50, (230, 235, 235))]
GROUND = (45, 38, 15)
WIDTH = 3448


def fonts(out, path):
    for name, mono in (("rec", 0), ("recmono", 1)):
        f = instancer.instantiateVariableFont(TTFont(path), {"MONO": mono})
        f.flavor = "woff2"
        f.save(os.path.join(out, name + ".woff2"))


def layout(out, gds):
    view = lay.LayoutView(True)
    for k, v in (("background-color", "#000000"), ("grid-visible", "false"), ("text-visible", "false"), ("cell-box-visible", "false")):
        view.set_config(k, v)
    view.load_layout(gds, True)
    view.max_hier()
    box = view.active_cellview().layout().top_cell().dbbox()
    size = WIDTH, round(WIDTH * box.height() / box.width())
    flat = np.empty((size[1], size[0], 3), np.float32)
    flat[:] = GROUND
    for i, (_, n, colour) in enumerate(LAYERS):
        view.clear_layers()
        p = lay.LayerProperties()
        p.source, p.fill_color, p.frame_color, p.dither_pattern, p.width = f"{n}/0@1", 0xffffff, 0xffffff, 0, 0
        view.insert_layer(view.end_layers(), p)
        tmp = os.path.join(out, "mask.png")
        view.save_image_with_options(tmp, *size, 1, 3, 0, box, False)
        a = cv2.imread(tmp, 0).astype(np.float32) / 255 * 0.72
        os.remove(tmp)
        flat = flat * (1 - a[..., None]) + np.array(colour, np.float32) * a[..., None]
        img = np.dstack([np.full_like(a, c) for c in colour] + [a * 255]) if i else np.dstack([flat, np.full_like(a, 255)])
        cv2.imwrite(os.path.join(out, f"layer{i}.png"), img.astype(np.uint8))
    cv2.imwrite(os.path.join(out, "crop.jpg"), flat[560:560 + 524, 2100:2100 + 784].astype(np.uint8), [cv2.IMWRITE_JPEG_QUALITY, 92])
    cv2.imwrite(os.path.join(out, "layout.jpg"), cv2.resize(flat, (WIDTH // 2, size[1] // 2), interpolation=cv2.INTER_AREA).astype(np.uint8), [cv2.IMWRITE_JPEG_QUALITY, 85])


def netlist(out, path):
    """The cells around the delay counter of core 3, as they are in the netlist."""
    with open(path) as f:
        cells = re.findall(r"\n (sg13cmos5l_\w+ \S+ \(.*?\);)", f.read(), re.S)
    want = [re.sub(r"\s+", " ", c) for c in cells if "g_core[3].u_core.dly" in c]
    lines = []
    for c in want:
        c = c.replace("sg13cmos5l_", "").replace("\\u_cluster.g_core[3].u_core.", "").replace(" ,", ",").replace(" )", ")")
        while c and len(lines) < 12:
            cut = c if len(c) <= 40 else c[:c.rfind(" ", 0, 40)]
            lines.append(("" if c.startswith(("dfr", "nand", "nor", "and", "or", "inv", "mux", "a2", "o2", "x", "buf", "dly")) else "    ") + cut)
            c = c[len(cut):].strip()
    with open(os.path.join(out, "netlist.js"), "w") as f:
        f.write("window.NETLIST=" + json.dumps(lines) + ";\n")
    print("\n".join(lines))


def main(argv):
    out, sub, font = argv
    os.makedirs(out, exist_ok=True)
    fonts(out, font)
    layout(out, os.path.join(sub, "tt_um_polyglot.gds"))
    netlist(out, os.path.join(sub, "tt_um_polyglot.v"))


if __name__ == "__main__":
    main(sys.argv[1:])
