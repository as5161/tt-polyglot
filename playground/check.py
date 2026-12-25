"""The built playground in a real browser: it starts, invents and learns a
protocol, runs a test, notices a broken program and proves a contract.

    playground/build.sh site
    python3 playground/check.py site [--shots DIR]

Needs Playwright (pip install playwright) and Chrome.
SPDX-License-Identifier: Apache-2.0
"""
import functools
import http.server
import os
import shutil
import sys
import threading

from playwright.sync_api import sync_playwright


class Handler(http.server.SimpleHTTPRequestHandler):
    extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map, ".mjs": "text/javascript", ".wasm": "application/wasm"}

    def log_message(self, *a):
        pass


def main(argv):
    shots = None
    if "--shots" in argv:
        i = argv.index("--shots")
        shots = argv[i + 1]
        del argv[i:i + 2]
        os.makedirs(shots, exist_ok=True)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Handler, directory=argv[0]))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    problems = []
    with sync_playwright() as p:
        chrome = next((c for c in map(shutil.which, ("google-chrome", "chromium", "chromium-browser")) if c), None)
        b = p.chromium.launch(executable_path=chrome, args=["--no-sandbox", "--no-proxy-server"])
        pg = b.new_page(viewport={"width": 1440, "height": 900})
        pg.on("console", lambda m: problems.append(f"console: {m.text[:300]}") if m.type == "error" else None)
        pg.on("pageerror", lambda e: problems.append(f"page: {str(e)[:300]}"))

        def press(button):
            pg.click(button)
            pg.wait_for_function(f"!document.querySelector('{button}').classList.contains('busy')", timeout=180_000)
            pg.wait_for_timeout(400)

        def expect(what, ok):
            print(("ok   " if ok else "FAIL ") + what, flush=True)
            if not ok:
                problems.append(what)

        def shot(name):
            if shots:
                pg.screenshot(path=os.path.join(shots, name + ".png"))

        pg.goto(f"http://127.0.0.1:{srv.server_port}/index.html")
        pg.wait_for_selector("#invent-wave canvas", timeout=30_000)
        expect("a first result is there before the engine is", True)
        pg.wait_for_selector(".status.on, .status.off", timeout=180_000)
        expect(pg.inner_text("#status"), "The chip is up" in pg.inner_text("#status"))
        shot("top")
        for _ in range(3):
            press("#go-invent")
            r = pg.inner_text("#invent-result")
            expect("invented, learned, spoken: " + " ".join(r.split("What the host")[0].split()[3:]),
                   "3 of 3 frames" in r and "proved on the chip" in r and "\n0 of " in r)
        shot("invent")
        pg.select_option("#remote-pick", label="Philips CD player: Shuffle")
        press("#go-remote")
        r = pg.inner_text("#remote-result")
        expect("a real remote control, repeated: " + " ".join(r.split("Message")[1].split()[:3]), "11 bits 05C" in r and "17 of 17" in r and "proved on the chip" in r)
        pg.select_option("#remote-pick", "own")
        pg.fill("#remote-text", "name: Power\ntype: raw\nfrequency: 38000\nduty_cycle: 0.330000\ndata: 9000 4500 " + "560 560 560 1690 " * 16 + "560")
        press("#go-remote")
        expect("a pasted recording", "32 bits 55555555" in pg.inner_text("#remote-result"))
        pg.fill("#remote-text", "1067 21000 1040 21500 1055")
        press("#go-remote")
        expect("a signal without a coding, repeated as heard", "No coding fits" in pg.inner_text("#remote-result") and "5 of 5" in pg.inner_text("#remote-result"))
        pg.locator("#remote").scroll_into_view_if_needed()
        shot("remote")
        press("#test")
        expect("ws2812 passes: " + pg.inner_text("#test-result"), pg.inner_text("#test-result").startswith("Passed"))
        shot("test")
        press("#prove")
        expect("its contracts are proved", pg.inner_text("#proof").count("core") >= 4 and "Proved." in pg.inner_text("#proof"))
        pg.evaluate("""() => { const t = document.querySelector('#text');
            t.value = t.value.replace('side 1 [3]', 'side 1 [4]'); t.dispatchEvent(new Event('input')); }""")
        pg.wait_for_selector("#contracts .no", timeout=30_000)
        expect("one tick more breaks a contract", "Broken." in pg.inner_text("#contracts"))
        shot("broken")
        press("#prove")
        expect("and the proof", "Not proved." in pg.inner_text("#proof"))
        pg.fill("#find", "flexray")
        pg.click("#list button")
        press("#test")
        expect("flexray_tx passes", pg.inner_text("#test-result").startswith("Passed"))
        shot("flexray")
        b.close()
    print("\n".join(problems) if problems else "the page works")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
