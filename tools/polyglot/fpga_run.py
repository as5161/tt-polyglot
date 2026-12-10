import argparse
import os
import sys
import time

import serial

# polyglot package lives in <repo>/tools, wherever this script is run from
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from polyglot import asm, host


class ESP32Bridge:
    def __init__(self, port="COM5", baud=115200):
        self.ser = serial.Serial(port, baud, timeout=2)
        time.sleep(2.0)
        self.ser.reset_input_buffer()

    def xfer(self, data: bytes) -> bytes:
        self.ser.write(len(data).to_bytes(2, "big") + data)
        resp = self.ser.read(len(data))
        if len(resp) != len(data):
            raise TimeoutError(f"Expected {len(data)} bytes, got {len(resp)}")
        return resp

    def close(self):
        self.ser.close()


def main():
    ap = argparse.ArgumentParser(description="Run .pga programs on Basys 3 via ESP32")
    ap.add_argument("programs", nargs="+", help=".pga files (loaded onto cores 0..3)")
    ap.add_argument("--port", default=os.environ.get("POLYGLOT_PORT", "COM5"),
                    help="ESP32 bridge serial port (default: $POLYGLOT_PORT or COM5)")
    ap.add_argument("--loop", type=lambda x: int(x, 0), default=0,
                    help="Internal pin loopback mask written to R_LOOP (e.g. 0xFF)")
    ap.add_argument("--push", action="append", default=[],
                    help="Push words to core: '0:0x48,0x69' or '0x48,0x69' (core 0)")
    ap.add_argument("--wait", type=float, default=0.1, help="Run time in seconds")
    args = ap.parse_args()

    bridge = ESP32Bridge(args.port)
    try:
        pg = host.Host(bridge.xfer)
        cid = pg.chip_id()
        assert cid == host.CHIP_ID, f"Bad Chip ID: {cid:#x}"
        print(f"Connected to Polyglot (ID {cid:#08x})")

        pg.stop()
        pg.write(host.R_CTRL, 0xF000)   # clear all FIFOs: words left over from a run that hung must not leak into this one
        pg.write(host.R_LOOP, args.loop)
        pg.write(host.R_FLAGS, 0)

        mask = 0
        for core, path in enumerate(args.programs):
            prog = asm.load_file(path)
            pg.load(prog, core)
            mask |= 1 << core
            print(f"  Core {core}: loaded {path} ({len(prog.words)} words)")

        # Pre-load TX FIFOs before starting cores
        for spec in args.push:
            if ":" in spec:
                c_str, vals_str = spec.split(":", 1)
                core = int(c_str)
            else:
                core, vals_str = 0, spec
            vals = [int(v, 0) for v in vals_str.split(",") if v]
            pg.push(core, *vals)
            print(f"  Core {core}: pushed {[hex(v) for v in vals]}")

        pg.enable(mask, restart=True, divsync=True)
        time.sleep(args.wait)
        pg.stop()
        print(f"FIFOSTAT: {pg.fifostat():#08x}  PINS: {pg.read(host.R_PINS):#08x}  FLAGS: {pg.read(host.R_FLAGS):#04x}")
        for core in range(len(args.programs)):
            rx = []
            while True:
                w = pg.pop(core)
                if w is None:
                    break
                rx.append(w)
            if rx:
                ascii_str = "".join(chr(w & 0xFF) if 32 <= (w & 0xFF) < 127 else "." for w in rx)
                print(f"  Core {core} RX ({len(rx)}): {[hex(w) for w in rx]}  '{ascii_str}'")
            else:
                print(f"  Core {core} RX: (empty)")
    finally:
        bridge.close()


if __name__ == "__main__":
    main()
