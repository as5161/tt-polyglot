"""Film the page.

    python3 video/render.py DIR --stills 3 12.5 40        # frames, to look at
    python3 video/render.py DIR [--part 0/2]              # DIR/part_NN.mp4, one per scene
    python3 video/render.py DIR --cues                    # DIR/cues.json, for sound.py
    python3 video/render.py DIR --join SOUND.wav          # DIR/polyglot.mp4

DIR holds film.html, film.js and what data.py and assets.py made.  Needs Playwright with
Chrome, and ffmpeg.

SPDX-License-Identifier: Apache-2.0
"""
import base64
import functools
import http.server
import json
import os
import subprocess
import sys
import threading

from playwright.sync_api import sync_playwright

FPS = 30
ENC = ["-c:v", "libx264", "-preset", "medium", "-pix_fmt", "yuv420p", "-r", str(FPS), "-video_track_timescale", "15360",
       "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-vf", "scale=out_color_matrix=bt709:out_range=tv"]


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


def main(argv):
    d = argv.pop(0)
    if "--join" in argv:
        parts = sorted(p for p in os.listdir(d) if p.startswith("part_") and p.endswith(".mp4"))
        with open(os.path.join(d, "parts.txt"), "w") as f:
            f.writelines(f"file '{p}'\n" for p in parts)
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", os.path.join(d, "parts.txt"), "-i", argv[argv.index("--join") + 1],
                        "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart",
                        os.path.join(d, "polyglot.mp4")], check=True)
        return 0
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=d))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    with sync_playwright() as p:
        b = p.chromium.launch(channel="chrome", args=["--no-sandbox"])
        page = b.new_page(viewport=dict(width=1920, height=1080))
        page.on("pageerror", lambda e: print("page:", e))
        page.goto(f"http://127.0.0.1:{srv.server_port}/film.html")
        page.evaluate("() => ready")
        shot = lambda t: base64.b64decode(page.evaluate("t => { draw(t); return document.getElementById('c').toDataURL('image/jpeg', .93).slice(23); }", t))  # noqa: E731
        if "--cues" in argv:
            with open(os.path.join(d, "cues.json"), "w") as f:
                json.dump(page.evaluate("() => cues()"), f)
            return 0
        if "--stills" in argv:
            for t in argv[argv.index("--stills") + 1:]:
                with open(os.path.join(d, f"still_{float(t):06.2f}.jpg"), "wb") as f:
                    f.write(shot(float(t)))
            return 0
        k, n = map(int, argv[argv.index("--part") + 1].split("/")) if "--part" in argv else (0, 1)
        cuts = page.evaluate("() => CUTS")
        for i, (a, z) in enumerate(cuts):
            if i % n != k:
                continue
            out = os.path.join(d, f"part_{i:02d}.mp4")
            tmp = os.path.join(d, f"tmp_{i:02d}.mp4")
            enc = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "image2pipe", "-c:v", "mjpeg", "-framerate", str(FPS), "-i", "-", *ENC,
                                    "-crf", "18" if i + 1 < len(cuts) else "27", tmp], stdin=subprocess.PIPE)
            for f in range(round(a * FPS), round(z * FPS)):
                enc.stdin.write(shot(f / FPS))
            enc.stdin.close()
            if enc.wait():
                return 1
            os.replace(tmp, out)
            print(out, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
