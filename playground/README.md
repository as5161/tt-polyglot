# The playground

<https://as5161.github.io/tt-polyglot/> runs the chip in the browser. It is
not a model of the chip: `src/` goes through Verilator and Emscripten and comes
out as a 240 KB WebAssembly file, wrapped in the same bench that CI uses
([`test/rtl/chip.cpp`](../test/rtl/chip.cpp)): programs are loaded and FIFOs
served over the SPI pins, and everything is read from the 24 pins.

Python runs beside it (Pyodide), with this repository unpacked in its file system,
so the page uses the real thing for each step:

| on the page | in the repository |
|---|---|
| checking as you type | [`asm.py`](../tools/polyglot/asm.py), [`timing.py`](../tools/polyglot/timing.py) |
| "Prove on the chip's logic" | [`prove.py`](../tools/prove/prove.py) on the and-inverter graph of `src/`, with CaDiCaL |
| "Run its test on the chip" | the test of that program in [`test/sigrok`](../test/sigrok) or [`heldout`](../heldout) |
| the text under the waveforms | sigrok's decoders, run by [`srd.py`](../tools/polyglot/srd.py) in place of libsigrokdecode |
| "Break one instruction" | the operators of the program mutation tests ([`runner.py`](../test/sigrok/runner.py)) |
| "Invent a protocol" | [`invent.py`](../test/learn/invent.py) with [`learn.py`](../tools/polyglot/learn.py) |
| the remote controls | [`remotes.py`](../test/learn/remotes.py) with 17 recordings from the Flipper-IRDB (CC0), [`remotes.json`](remotes.json) |

Links: `#p/ws2812` opens a program, `#invent/42` repeats a draw, `#remote/3` presses the button of a remote.

```sh
sudo apt install verilator yosys emscripten libsigrokdecode4     # and Node
playground/build.sh site                    # about a minute
node playground/prerun.mjs site --all       # all tests in the page's engine, without a browser
python3 playground/check.py site            # the page itself, in Chrome
python3 -m http.server -d site              # look at it
```

[`playground.yaml`](../.github/workflows/playground.yaml) does all of this on
every push and publishes from `main`.
