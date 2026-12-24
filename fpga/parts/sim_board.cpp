// The parts of a Basys 3 around onboard_top, for onboard.py --sim: a keyboard
// behind its PS/2 lines, the PC's end of the serial port, an SPI flash of either
// make, the four digits and a monitor.  Called from Python.
// SPDX-License-Identifier: Apache-2.0
#include <cstdint>
#include <cstring>
#include <deque>
#include <vector>

#include "Vsim_board.h"
#include "verilated.h"

double sc_time_stamp() { return 0; }
static const int US = 60;                                  // clocks

struct Keyboard {                                          // makes the clock in both directions
  std::deque<int> out;                                     // scan codes to send; 256 + n: n ms of rest
  std::deque<uint8_t> in;                                  // what the host said
  bool clk_low = false, data_low = false;
  int wait = 500 * US, step = 0, held = 0;
  enum { IDLE, SEND, TAKE } st = IDLE;
  uint16_t sh = 0;
  bool was_low = false;
  static uint16_t frame(uint8_t b) { return uint16_t(1 << 10 | (!__builtin_parity(b)) << 9 | b << 1); }
  void clock(bool c, bool d) {
    if (!clk_low && !c) { held++; if (st == SEND) { st = IDLE; data_low = false; wait = 60 * US; } if (held > 60 * US) was_low = true; return; }
    held = 0;
    if (wait && --wait) return;
    switch (st) {
      case IDLE:
        if (was_low && !d) { st = TAKE; step = 0; sh = 0; wait = 40 * US; }
        else if (was_low) { was_low = false; wait = 100 * US; }
        else if (!out.empty() && out.front() > 255) { wait = (out.front() - 256) * 1000 * US; out.pop_front(); }
        else if (!out.empty() && d) { st = SEND; sh = frame(uint8_t(out.front())); step = 0; wait = 1; }
        else wait = 10 * US;
        return;
      case SEND:                                           // data changes 15 us before the clock falls
        if (step == 33) { out.pop_front(); st = IDLE; data_low = false; wait = 200 * US; return; }
        if (step % 3 == 0) { data_low = !(sh >> step / 3 & 1); wait = 15 * US; }
        else if (step % 3 == 1) { clk_low = true; wait = 40 * US; }
        else { clk_low = false; wait = 25 * US; }
        step++;
        return;
      case TAKE:                                           // ten clocks: eight bits, parity, stop; then the acknowledge
        if (step < 20) {
          if (step % 2 == 0) clk_low = true;
          else { clk_low = false; }
          if (step % 2 == 1) take = true;
          wait = 40 * US;
          step++;
        } else if (step == 20) { data_low = true; wait = 15 * US; step++; }
        else if (step == 21) { clk_low = true; wait = 40 * US; step++; }
        else if (step == 22) { clk_low = false; wait = 10 * US; step++; }
        else { data_low = false; was_low = false; st = IDLE; wait = 300 * US; got(uint8_t(sh), __builtin_parity(sh & 0x1FF) && sh >> 9 & 1); }
        return;
    }
  }
  bool take = false;
  int bad = 0;
  void level(bool d) { if (take) { sh = uint16_t(sh | d << (step / 2 - 1)); take = false; } }      // read while the clock is high
  void got(uint8_t b, bool good) {
    in.push_back(b);
    if (!good) { bad++; out.push_back(0xFE); return; }
    if (b == 0xEE) out.push_back(0xEE);                    // echo
    else { out.push_back(0xFA); if (b == 0xFF) out.push_back(0xAA); }
  }
};

struct Flash {                                             // 4 MB; make 0: Spansion S25FL032P, 1: Macronix MX25L3233F
  int make, delay = 1;
  std::vector<uint8_t> mem = std::vector<uint8_t>(1 << 22, 0xFF);
  uint8_t sr = 0, cr = 0, cmd = 0;
  bool wel = false, cs = true, ck = false;
  uint64_t t = 0, busy = 0;
  int bits = 0, dummy = 0, left = 0;                       // bits of this command; dummy clocks to go
  uint32_t addr = 0, sh = 0;
  std::vector<uint8_t> data;
  uint8_t oe = 0, o = 0, nxt_oe = 0, nxt = 0, cur = 0;
  int due = 0, obit = 0;
  uint32_t n_erase = 0, n_program = 0, ignored = 0;
  explicit Flash(int m) : make(m) {}
  bool quad() const { return make ? sr >> 6 & 1 : cr >> 1 & 1; }
  uint8_t status() const { return uint8_t(sr | (busy > t ? 1 : 0) | (wel ? 2 : 0)); }
  uint8_t next_byte() {
    static const uint8_t id[2][5] = {{0x01, 0x02, 0x15, 0x4D, 0x00}, {0xC2, 0x20, 0x16, 0xC2, 0x20}};
    switch (cmd) {
      case 0x9F: return id[make][left < 5 ? left++ : 4];
      case 0x05: return status();
      case 0x35: return make ? 0xFF : cr;
      case 0x03: case 0x0B: case 0x6B: { uint8_t b = mem[addr]; addr = (addr + 1) & 0x3FFFFF; return b; }
    }
    return 0xFF;
  }
  void clock(bool ncs, bool sck, uint8_t dq) {
    t++;
    if (due && --due == 0) { oe = nxt_oe; o = nxt; }
    if (ncs) {
      if (!cs) finish();
      cs = true; oe = nxt_oe = 0; due = 0; ck = sck;
      return;
    }
    if (cs) { cs = false; bits = 0; cmd = 0; addr = 0; data.clear(); left = 0; obit = 0; dummy = 0; ck = sck; }
    if (!quad() && !(dq & 8)) return;                      // DQ3 is HOLD# then
    if (sck && !ck) rise(dq);
    if (!sck && ck) fall();
    ck = sck;
  }
  bool reads() const { return cmd == 0x9F || cmd == 0x05 || cmd == 0x35 || cmd == 0x03 || cmd == 0x0B || (cmd == 0x6B && quad()); }
  int head() const { return cmd == 0x03 ? 32 : cmd == 0x0B || cmd == 0x6B ? 40 : cmd == 0x02 || cmd == 0xD8 || cmd == 0x20 ? 32 : 8; }
  void rise(uint8_t dq) {
    if (bits < 8) { cmd = uint8_t(cmd << 1 | (dq & 1)); bits++; if (bits == 8 && busy > t && cmd != 0x05) { ignored++; cmd = 0; } return; }
    if (bits < 32 && head() >= 32) addr = (addr << 1 | (dq & 1)) & 0x3FFFFF;
    if (bits >= head() && !reads()) {
      sh = sh << 1 | (dq & 1);
      if ((bits - head()) % 8 == 7) data.push_back(uint8_t(sh));
    }
    bits++;
  }
  void fall() {
    if (bits < head() || !reads()) return;
    if (cmd == 0x6B) {
      if (obit % 2 == 0) cur = next_byte();
      nxt = obit % 2 ? cur & 15 : cur >> 4; nxt_oe = 15;
    } else {
      if (obit % 8 == 0) cur = next_byte();
      nxt = uint8_t((cur >> (7 - obit % 8) & 1) << 1); nxt_oe = 2;
    }
    obit++;
    due = delay;
  }
  void finish() {
    if (bits % 8 && !reads()) return;
    if (cmd == 0x06) wel = true;
    else if (cmd == 0x04) wel = false;
    else if (cmd == 0x01 && wel && !data.empty()) {
      sr = data[0] & 0xFC;
      if (!make) cr = data.size() > 1 ? data[1] : 0;       // one byte clears the quad bit, says the data sheet
      wel = false; busy = t + 3000 * US;
    } else if (cmd == 0x02 && wel && bits > 32) {
      for (size_t i = 0; i < data.size(); i++) mem[(addr & ~255u) | ((addr + i) & 255)] &= data[i];
      wel = false; n_program++; busy = t + 700 * US;
    } else if ((cmd == 0xD8 || (cmd == 0x20 && make)) && wel && bits == 32) {
      uint32_t n = cmd == 0xD8 ? 65536 : 4096;
      memset(&mem[addr & ~(n - 1)], 0xFF, n);
      wel = false; n_erase++; busy = t + 8000 * US;
    }
  }
};

struct Monitor {                                           // what is on the wires, in ticks of 4 clocks from the falling edge of HS
  std::vector<uint16_t> now = std::vector<uint16_t>(525 * 477), pic = now;
  int line = 0, col = 0, frames = 0, lines = 0, vlow = 0, hlow = 0, hlow_was = 0;
  int least = 1 << 30, most = 0, least_was = 0, most_was = 0;       // clocks in a line
  bool hs = true, vs = true, lit = false, lit_was = false;          // lit: a colour outside the 640 x 480
  void clock(bool h, bool v, uint16_t rgb) {
    if (!h) hlow++;
    if (hs && !h) {
      least = col < least ? col : least; most = col > most ? col : most;
      hlow_was = hlow; hlow = 0; col = 0; line++;
      if (vs && !v) {
        lines = line; pic = now; least_was = least; most_was = most; lit_was = lit;
        frames++; line = 0; vlow = 0; least = 1 << 30; most = 0; lit = false; std::fill(now.begin(), now.end(), 0);
      }
      if (!v) vlow++;
      vs = v;
    }
    hs = h;
    if (col % 4 == 3 && line < 525 && col / 4 < 477) {
      now[size_t(line * 477 + col / 4)] = rgb;
      if (rgb && (line < 35 || line >= 515 || col / 4 < 57 + 29 - 1 || col / 4 >= 57 + 29 + 381 + 1)) lit = true;
    }
    col++;
  }
};

struct Board {
  VerilatedContext ctx;
  Vsim_board m{&ctx};
  Keyboard key;
  Flash flash;
  Monitor mon;
  uint64_t t = 0, clashes = 0;
  // the PC's serial port
  double bit = 520.8333, tin = 0, tout = 0;
  std::deque<uint8_t> in, out;
  int ibits = 0, obits = -1, framing = 0;
  uint16_t ish = 0;
  uint8_t osh = 0;
  uint32_t on[4][8] = {}, lit[4] = {};                     // the digits
  explicit Board(int make) : flash(make) {
    m.cs_n = 1; m.ui = 7; m.rxd = 1;
    for (int i = 0; i < 100; i++) tick();
  }
  void tick() {
    m.clk = 0; m.eval(); m.clk = 1; m.eval();
    t++;
    key.level(m.ps2_data);
    key.clock(m.ps2_clk, m.ps2_data);
    m.key_clk_low = key.clk_low; m.key_data_low = key.data_low;
    flash.clock(m.fcs_n, m.fsck, m.fdq);
    m.fdq_oe = flash.oe; m.fdq_o = flash.o; m.eval();
    clashes += m.clash;
    mon.clock(m.hs, m.vs, uint16_t(m.r << 8 | m.g << 4 | m.b));
    for (int i = 0; i < 4; i++) if (!(m.an >> i & 1)) { lit[i]++; for (int k = 0; k < 7; k++) on[i][k] += !(m.seg >> k & 1); }
    if (!ibits && !in.empty()) { ish = uint16_t(0x200 | in.front() << 1); in.pop_front(); ibits = 10; tin = double(t); m.rxd = 0; }
    else if (ibits && double(t) >= tin + bit) { tin += bit; if (--ibits) { ish >>= 1; m.rxd = ish & 1; } }
    if (obits < 0) { if (!m.txd) { obits = 0; tout = double(t) + 1.5 * bit; } }
    else if (double(t) >= tout) {
      tout += bit;
      if (obits == 8) { if (m.txd) out.push_back(osh); else framing++; obits = -2; }
      else { osh = uint8_t(osh >> 1 | m.txd << 7); obits++; }
    }
    if (obits == -2 && m.txd) obits = -1;
  }
  void xfer(const uint8_t *tx, uint8_t *rx, int n, int half) {
    m.cs_n = 0;
    for (int i = 0; i < half; i++) tick();
    for (int k = 0; k < n; k++) {
      int v = 0;
      for (int i = 7; i >= 0; i--) {
        m.mosi = tx[k] >> i & 1;
        for (int j = 0; j < half; j++) tick();
        v = v << 1 | m.miso;
        m.sck = 1;
        for (int j = 0; j < half; j++) tick();
        m.sck = 0;
      }
      rx[k] = uint8_t(v);
    }
    for (int i = 0; i < half; i++) tick();
    m.cs_n = 1;
    for (int i = 0; i < 2 * half; i++) tick();
  }
};

extern "C" {
Board *board_new(int make) { return new Board(make); }
void board_free(Board *b) { delete b; }
void board_run(Board *b, uint64_t n) { while (n--) b->tick(); }
void board_xfer(Board *b, const uint8_t *tx, uint8_t *rx, int n, int half) { b->xfer(tx, rx, n, half); }
void board_key(Board *b, int c) { b->key.out.push_back(c); }
int board_keys_left(Board *b) { return int(b->key.out.size()); }
int board_told(Board *b, uint8_t *o, int n) { int k = 0; while (k < n && !b->key.in.empty()) { o[k++] = b->key.in.front(); b->key.in.pop_front(); } return k; }
int board_told_bad(Board *b) { return b->key.bad; }
void board_baud(Board *b, double clocks) { b->bit = clocks; }
void board_pc_write(Board *b, const uint8_t *d, int n) { b->in.insert(b->in.end(), d, d + n); }
int board_pc_read(Board *b, uint8_t *o, int n) { int k = 0; while (k < n && !b->out.empty()) { o[k++] = b->out.front(); b->out.pop_front(); } return k; }
int board_framing(Board *b) { return b->framing; }
void board_digits(Board *b, uint32_t *o) {                  // clocks lit: four digits, seven segments each; then the time of each digit
  for (int i = 0; i < 4; i++) for (int k = 0; k < 7; k++) *o++ = b->on[i][k];
  for (int i = 0; i < 4; i++) *o++ = b->lit[i];
  memset(b->on, 0, sizeof b->on); memset(b->lit, 0, sizeof b->lit);
}
void board_picture(Board *b, uint16_t *o) { memcpy(o, b->mon.pic.data(), 525 * 477 * 2); }
void board_monitor(Board *b, int *o) {
  Monitor &m = b->mon;
  int v[] = {m.frames, m.lines, m.least_was, m.most_was, m.hlow_was, m.lit_was};
  memcpy(o, v, sizeof v);
}
uint8_t *board_flash(Board *b) { return b->flash.mem.data(); }
void board_flash_stats(Board *b, uint32_t *o) { o[0] = b->flash.n_erase; o[1] = b->flash.n_program; o[2] = b->flash.ignored; o[3] = b->flash.sr; o[4] = b->flash.cr; o[5] = uint32_t(b->clashes); }
void board_flash_quad(Board *b, int on) { if (b->flash.make) b->flash.sr = on ? 0x40 : 0; else b->flash.cr = on ? 2 : 0; }
void board_flash_delay(Board *b, int clocks) { b->flash.delay = clocks; }
uint64_t board_time(Board *b) { return b->t; }
}
