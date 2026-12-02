"""Polyglot host driver for the Tiny Tapeout demo board (RP2350, MicroPython).

Untested on silicon (none exists yet); written against the tt-micropython-firmware
SDK. Assemble programs on a PC first:

    python -m polyglot.asm programs/uart_tx.pga -o uart_tx.json

copy the .json to the board, then:

    import polyglot_mp as pg
    chip = pg.Polyglot.from_demoboard(clock_hz=50_000_000)
    chip.load_json("uart_tx.json", core=0)
    chip.start(0b0001)
    chip.push(0, *b"Hello")

SPI is bit-banged on the project's ui[7:5] / uo[7] pins through the SDK so it
works whatever GPIO mapping the board revision uses. The chip accepts
SCK <= clk/8, so even a slow loop is fine.

SPDX-License-Identifier: Apache-2.0
"""
import json

R_CTRL, R_STEP, R_FLAGS, R_FIFOSTAT, R_PINS, R_ID = 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5
R_POLY, R_POLY_HI = 0xA8, 0xB8
R_DBG_X, R_DBG_Y, R_DBG_CRC, R_DBG_CRC_HI = 0xAC, 0xB0, 0xB4, 0xBC
CHIP_ID = 0x504702
IMEM_WORDS = 256          # words per core bank (two 128-word pages)
PAGE_WORDS = 128          # JMP and wrap are in-page: a program must not cross a page
BANK_BASE = 0x400         # IMEM of core c: BANK_BASE + 0x100 * c


def creg(core, n):
    return 0x80 + 8 * core + n


def i2c_word(byte, start=False, stop=False, ack=1):
    """Pack one 16-bit TX word for programs/i2c_master.pga."""
    return (int(start) << 15) | (int(stop) << 14) | (((byte << 1) | (ack & 1)) << 5)


def usb_crc16(data):
    """CRC-16/USB over payload bytes (inverted, reflected 0xA001)."""
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if (crc & 1) else (crc >> 1)
    return crc ^ 0xFFFF


def pack_usb_ls(pid, payload=b""):
    """Pack SYNC (0x80) + PID + payload (+ CRC-16/USB for DATA0/DATA1) into
    16-bit little-endian TX words for programs/usb_ls_tx.pga."""
    pkt = bytearray([0x80, pid & 0xFF])
    pkt.extend(payload)
    if pid in (0xC3, 0x4B):  # DATA0 / DATA1
        crc = usb_crc16(payload)
        pkt.append(crc & 0xFF)
        pkt.append((crc >> 8) & 0xFF)
    if len(pkt) & 1:
        pkt.append(0)
    return [pkt[i] | (pkt[i + 1] << 8) for i in range(0, len(pkt), 2)]


def pack_can_frame(arb_id, data=b""):
    """Pack a CAN 2.0A data frame into TX words for programs/can_tx.pga.
    Hardware computes CRC-15, 5-bit stuffing, and ACK slot automatically."""
    bits = [(arb_id >> i) & 1 for i in range(10, -1, -1)]
    bits += [0, 0, 0] + [(len(data) >> i) & 1 for i in range(3, -1, -1)]
    for b in data:
        bits += [(b >> i) & 1 for i in range(7, -1, -1)]
    words = [len(bits) - 1]
    for i in range(0, len(bits), 16):
        chunk = bits[i:i + 16]
        if len(chunk) < 16:
            chunk = chunk + [0] * (16 - len(chunk))
        w = 0
        for b in chunk:
            w = (w << 1) | b
        words.append(w)
    return words


class Polyglot:
    def __init__(self, set_cs, set_sck, set_mosi, get_miso):
        self._cs, self._sck, self._mosi, self._miso = set_cs, set_sck, set_mosi, get_miso
        self._cs(1)
        self._sck(0)
        self.next_origin = [0, 0, 0, 0]   # per core bank

    @classmethod
    def from_demoboard(cls, clock_hz=50_000_000, project="tt_um_polyglot"):
        from ttboard.demoboard import DemoBoard  # tt-micropython-firmware
        tt = DemoBoard.get()
        getattr(tt.shuttle, project).enable()
        tt.clock_project_PWM(clock_hz)
        tt.reset_project(True)
        tt.reset_project(False)
        ui, uo = tt.ui_in, tt.uo_out
        # SDK ports support per-bit indexing: tt.ui_in[7] = 1, tt.uo_out[7]
        return cls(lambda v: ui.__setitem__(7, v),
                   lambda v: ui.__setitem__(6, v),
                   lambda v: ui.__setitem__(5, v),
                   lambda: uo[7])

    # ---------------------------------------------------------------- SPI
    def _xfer(self, data):
        out = bytearray()
        self._cs(0)
        for b in data:
            r = 0
            for i in range(7, -1, -1):
                self._mosi((b >> i) & 1)
                self._sck(0)
                r = (r << 1) | (self._miso() & 1)
                self._sck(1)
            out.append(r)
        self._sck(0)
        self._cs(1)
        return out

    def write(self, addr, *words):
        b = bytearray([0x80 | (addr >> 8) & 0x7F, addr & 0xFF])
        for w in words:
            b += bytes([(w >> 16) & 255, (w >> 8) & 255, w & 255])
        self._xfer(b)

    def read(self, addr, n=1):
        r = self._xfer(bytes([(addr >> 8) & 0x7F, addr & 0xFF]) + bytes(3 * n))
        vals = [(r[2 + 3 * i] << 16) | (r[3 + 3 * i] << 8) | r[4 + 3 * i] for i in range(n)]
        return vals if n > 1 else vals[0]

    # ---------------------------------------------------------------- API
    def check(self):
        i = self.read(R_ID)
        if i != CHIP_ID:
            raise OSError("Polyglot not responding (ID=0x%06x)" % i)

    def load(self, words, regs, poly, core, origin=None, poly_hi=0):
        """words: relocatable program words; regs: list of 5 config words
        computed for origin 0 (wrap fields are re-based here).  The program
        goes into `core`'s own bank; the core must be stopped."""
        o = self.next_origin[core] if origin is None else origin
        if o + len(words) > IMEM_WORDS:
            raise ValueError("IMEM full")
        if (o % PAGE_WORDS) + len(words) > PAGE_WORDS:
            raise ValueError("program would cross a 128-word page")
        reloc = [(w & ~0x7F) | ((w + o) & 0x7F) if (w >> 20) & 15 == 0 else w for w in words]
        self.write(BANK_BASE + 0x100 * core + o, *reloc)
        wb, wt = regs[1] & 0x7F, (regs[1] >> 7) & 0x7F
        regs = list(regs)
        regs[1] = (regs[1] & ~0x3FFF) | ((wb + o) & 0x7F) | (((wt + o) & 0x7F) << 7)
        self.write(creg(core, 0), *regs)
        self.write(R_POLY + core, poly)
        self.write(R_POLY_HI + core, poly_hi)
        self.write(creg(core, 6), o)
        self.next_origin[core] = max(self.next_origin[core], o + len(words))
        return o

    def load_json(self, path, core, origin=None):
        with open(path) as f:
            p = json.load(f)
        c = p["cfg"]
        n = len(p["words"])
        wb = p["wrap_bot"] if p["wrap_bot"] is not None else 0
        wt = p["wrap_top"] if p["wrap_top"] is not None else n - 1
        # .get(): JSON from older pgasm versions has no v2.1 fields
        regs = [(c["clkdiv"] & 0xFFFF) | (c.get("clkfrac", 0) & 0xFF) << 16,
                wb | wt << 7 | c["jmp_pin"] << 14 | c["side_pindir"] << 19 | c["od"] << 20 |
                (c.get("dpll_mode", 0) & 3) << 21,
                c["out_dir"] | c["in_dir"] << 1 | c["autopull"] << 2 | c["autopush"] << 3 |
                c["pull_th"] << 4 | c["push_th"] << 9 | c["crc_src"] << 14 | c["crc_reflect"] << 16 |
                (c.get("fifo_join", 0) & 3) << 17 | (c.get("crc_wide", 0) & 1) << 19 |
                (c.get("lc_mode", 0) & 3) << 20 | (c.get("lc_pol", 0) & 1) << 22 |
                (c.get("lc_diff", 0) & 1) << 23,
                c["out_base"] | c["out_cnt"] << 5 | c["set_base"] << 10 | c["set_cnt"] << 15,
                c["in_base"] | c["side_base"] << 5 | c["side_cnt"] << 10 | (c.get("lc_stuff", 0) & 7) << 12]
        return self.load(p["words"], regs, c["poly"], core, origin, poly_hi=c.get("poly_hi", 0))

    def start(self, mask):
        self.write(R_CTRL, (mask & 15) | (mask & 15) << 4 | (mask & 15) << 8)

    def stop(self):
        self.write(R_CTRL, 0)

    def push(self, core, *vals):
        for v in vals:
            while self.read(R_FIFOSTAT) >> core & 1:
                pass
            self.write(creg(core, 5), v & 0xFFFF)

    def pop(self, core, n=4):
        """Drain up to n words in one burst."""
        ws = self.read(creg(core, 5), n)
        ws = ws if isinstance(ws, list) else [ws]
        return [w & 0xFFFF for w in ws if w >> 23 & 1]

    def exec(self, core, word):
        self.write(creg(core, 7), word)

    def step(self, mask):
        self.write(R_STEP, mask)

    def flags(self):
        return self.read(R_FLAGS)

    def clear_flags(self, value=0):
        self.write(R_FLAGS, value & 0xFF)

    def crc(self, core):
        return self.read(R_DBG_CRC + core) & 0xFFFF

    def crc32(self, core):
        return ((self.read(R_DBG_CRC_HI + core) & 0xFFFF) << 16) | (self.read(R_DBG_CRC + core) & 0xFFFF)

    def send_can(self, core, arb_id, data=b""):
        """Queue a CAN 2.0A data frame on a core running can_tx.pga."""
        self.push(core, *pack_can_frame(arb_id, data))

    def send_usb_ls(self, core, pid, payload=b""):
        """Queue a USB 1.1 low-speed packet on a core running usb_ls_tx.pga."""
        self.push(core, *pack_usb_ls(pid, payload))