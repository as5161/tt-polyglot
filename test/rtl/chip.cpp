// The chip on a bench: tt_um_polyglot (Verilator) and everything outside its
// 24 pins that has to be fast.  Wires between pins, an SPI host that polls
// FIFOSTAT and moves words as firmware would, and a pin recorder.  With
// -DWITH_GATE the post-place-and-route netlist runs beside the RTL on the same
// inputs and every output pin is compared on every clock.
//
// Used from Python through the C functions at the end (see rtl_bench.py).
// SPDX-License-Identifier: Apache-2.0
#include <cstdint>
#include <cstring>
#include <deque>
#include <memory>
#include <vector>

#include "Vrtl.h"
#ifdef WITH_GATE
#include "Vgate.h"
#endif
#include "verilated.h"

struct Frame {
  enum Kind { MANUAL, POLL, POP, PUSH } kind = MANUAL;
  int core = 0;
  std::vector<uint8_t> tx, rx;
  uint64_t start = 0;
};

// Everything that goes into the chip, in the form the FPGA plays back
// (fpga/replay), and a digest of everything that comes out.
struct Tap {
  bool on = false;
  std::vector<uint32_t> a, b;          // SPI frames; levels of ui[4:0] and uio[7:0]
  uint64_t n = 0;                      // clocks
  uint32_t digest = 0xFFFFFFFF;
  uint32_t early = 0xFFFFFFFF;         // of the first 16 clocks, the reset; not known to the FPGA
  uint32_t level = 0, held = 0;
  uint64_t idle_from = 12;             // where the last frame ended
  std::vector<uint8_t> last;
  uint32_t count = 0;

  static uint32_t mix(uint32_t d, uint32_t out) {
    return ((d << 1) | ((d >> 31 ^ d >> 21 ^ d >> 1 ^ d) & 1)) ^ out;
  }
  void levels(uint32_t v) {            // {run - 1 [18:0], level [12:0]}
    if (held && (v != level || held == 1u << 19)) { b.push_back((held - 1) << 13 | level); held = 0; }
    level = v; held++;
  }
  void flush() {                       // {1, count, bytes} and the bytes, four to a word
    if (!count) return;
    a.push_back(0x80000000u | count << 12 | uint32_t(last.size()));
    for (size_t i = 0; i < last.size(); i += 4) {
      uint32_t w = 0;
      for (size_t k = 0; k < 4; k++) w = w << 8 | (i + k < last.size() ? last[i + k] : 0);
      a.push_back(w);
    }
    count = 0;
  }
  void frame(uint64_t start, const std::vector<uint8_t> &tx) {
    if (count && start == idle_from && tx == last && tx.size() <= 8 && count < 0x3FFFF) count++;
    else {
      flush();
      if (start > idle_from) a.push_back(uint32_t(start - idle_from));          // idle clocks
      last = tx; count = 1;
    }
    idle_from = start + 64 * tx.size() + 9;
  }
  void finish() {
    flush();
    if (held) b.push_back((held - 1) << 13 | level);
    held = 0;
  }
};

struct Chip {
  static bool tapped;
  Tap tap;
  VerilatedContext ctx;
  std::unique_ptr<Vrtl> rtl;
#ifdef WITH_GATE
  std::unique_ptr<Vgate> gate;
#endif
  uint64_t t = 0;                      // clocks since power-up
  uint32_t pout = 0, poe = 0, pins = 0;
  std::vector<uint32_t> nets;          // wired-AND groups of pins
  uint32_t netpins = 0;
  int lag = 0;                         // extra delay of the general inputs, clocks
  std::deque<uint32_t> line;
  uint32_t noise = 0;                  // pins nobody uses: they toggle at random
  uint32_t nz = 0;
  int nzwait = 0;
  uint64_t rng = 0x9E3779B97F4A7C15;

  // --- SPI master, mode 0, `half` clocks per half period
  int half = 4;
  enum { IDLE, LEAD, RISE, FALL, TRAIL, GAP } st = IDLE;
  int wait = 0;
  size_t bitn = 0;
  bool cs = true, sck = false, mosi = false;
  bool last_rise = false, manual_done = false;
  Frame f;
  std::vector<uint8_t> response;

  // --- the host program
  bool feed = false, pop = false, stream = false;
  std::deque<uint32_t> q[4];           // words for the TX FIFOs
  std::vector<uint32_t> rx[4];         // words read from the RX FIFOs
  int depth[4] = {4, 4, 4, 4};
  std::deque<Frame> todo;
  uint32_t stat = 0;
  uint64_t clean = 0, fed = 0;         // last poll that found every RX FIFO empty; last word delivered

  // --- recorder
  std::vector<int> chans;
  int every = 1;
  std::vector<uint8_t> trace;

  uint64_t gate_bad = 0, gate_first = 0, gate_cycles = 0;
  int quiet = 0;                       // clocks since CS rose
  uint64_t miso_bad = 0;               // MISO not low while nobody is reading

  explicit Chip(bool with_gate) {
    rtl.reset(new Vrtl(&ctx));
#ifdef WITH_GATE
    if (with_gate) gate.reset(new Vgate(&ctx));
#endif
    tap.on = tapped;
    for (int i = 0; i < 12; i++) { if (tap.on) tap.levels(0xFF); clock(0xE0, 0xFF, i >= 6); }
    gate_bad = gate_cycles = 0;
  }

  template <class M> static void edge(M &m, uint8_t ui, uint8_t uio, bool rst_n, Tap *tap = nullptr) {
    m.clk = 0; m.ena = 1; m.rst_n = rst_n; m.ui_in = ui; m.uio_in = uio; m.eval();
    if (tap) {
      uint32_t &d = tap->n++ >= 16 ? tap->digest : tap->early;
      d = Tap::mix(d, uint32_t(m.uo_out) << 16 | uint32_t(m.uio_out) << 8 | m.uio_oe);
    }
    m.clk = 1; m.eval();
  }

  void clock(uint8_t ui, uint8_t uio, bool rst_n = true) {
    edge(*rtl, ui, uio, rst_n, tap.on ? &tap : nullptr);
    pout = uint32_t(rtl->uo_out) << 8 | rtl->uio_out;
    poe = rtl->uio_oe;
#ifdef WITH_GATE
    if (gate) {
      edge(*gate, ui, uio, rst_n);
      gate_cycles++;
      if (gate->uo_out != rtl->uo_out || gate->uio_out != rtl->uio_out || gate->uio_oe != rtl->uio_oe)
        if (!gate_bad++) gate_first = t;
    }
#endif
    t++;
  }

  uint32_t random() {                  // xorshift64*
    rng ^= rng >> 12; rng ^= rng << 25; rng ^= rng >> 27;
    return uint32_t(rng * 0x2545F4914F6CDD1DULL >> 32);
  }

  // Levels on the pins: outputs, pull-ups, external drivers, wires.
  uint32_t levels(uint32_t em, uint32_t ev) const {
    uint32_t v = (pout & 0xFF00) | (pout & poe & 0xFF) | (~poe & 0xFF) | 0x1F0000;
    uint32_t e = em & ~netpins;
    v = (v & ~e) | (ev & e);
    for (uint32_t n : nets) {
      uint32_t d = n & (0xFF00 | poe), x = n & em;
      bool high = (pout & d) == d && (ev & x) == x;
      v = high ? v | n : v & ~n;
    }
    uint32_t z = noise & ~(em | netpins | 0xFF00 | poe);
    return (v & ~z) | (nz & z);
  }

  void start(Frame &&g) {
    f = std::move(g);
    f.rx.assign(f.tx.size(), 0);
    f.start = t;
    st = LEAD; wait = 0; bitn = 0;
  }

  void finished() {
    if (tap.on) tap.frame(f.start, f.tx);
    switch (f.kind) {
      case Frame::MANUAL: response = f.rx; manual_done = true; break;
      case Frame::POLL:
        stat = f.rx[2] << 16 | f.rx[3] << 8 | f.rx[4];
        if ((stat >> 12 & 15) == 15) clean = f.start;
        for (int c = 0; c < 4; c++) {
          if (pop && !(stat >> (12 + c) & 1)) {
            Frame g; g.kind = Frame::POP; g.core = c;
            g.tx = {0, uint8_t(0x85 + 8 * c), 0, 0, 0};
            todo.push_back(std::move(g));
          }
          if (feed && !q[c].empty() && !(stat >> c & 1)) {
            size_t k = stat >> (4 + c) & 1 ? size_t(depth[c]) : 1;   // empty FIFO: a full burst
            push(c, k);
          }
        }
        break;
      case Frame::POP: break;                                        // words were taken as they arrived
      case Frame::PUSH: {
        bool any = false;
        for (auto &x : q) any |= !x.empty();
        for (auto &x : todo) any |= x.kind == Frame::PUSH;
        if (!any) fed = t;
        break;
      }
    }
  }

  void push(int c, size_t k) {
    Frame g; g.kind = Frame::PUSH; g.core = c;
    g.tx = {0x80, uint8_t(0x85 + 8 * c)};
    for (; k && !q[c].empty(); k--, q[c].pop_front()) {
      uint32_t d = q[c].front();
      g.tx.push_back(d >> 16); g.tx.push_back(d >> 8); g.tx.push_back(d);
    }
    todo.push_back(std::move(g));
  }

  void next_job() {
    if (feed && stream)
      for (int c = 0; c < 4; c++)
        if (!q[c].empty()) push(c, q[c].size());                     // no look at the FIFO
    if (!todo.empty()) {
      Frame g = std::move(todo.front());
      todo.pop_front();
      start(std::move(g));
      return;
    }
    bool queued = false;
    for (auto &x : q) queued |= !x.empty();
    if (pop || (feed && queued)) {
      Frame g; g.kind = Frame::POLL; g.tx = {0, 0xA3, 0, 0, 0};
      start(std::move(g));
    }
  }

  void spi() {
    last_rise = false;
    if (st == IDLE) next_job();
    if (st == IDLE) return;
    if (wait) { wait--; return; }
    wait = half - 1;
    switch (st) {
      case LEAD: cs = false; sck = false; mosi = f.tx[0] >> 7; st = RISE; break;
      case RISE: {
        size_t i = bitn / 8, b = 7 - bitn % 8;
        f.rx[i] |= (pout >> 15 & 1) << b;                            // MISO as SCK rises
        sck = true; bitn++; st = FALL;
        if (bitn == 8 * f.tx.size()) {
          if (f.kind == Frame::POP && (f.rx[i - 2] & 0x80)) {        // valid word: take it, ask for another
            rx[f.core].push_back(uint32_t(f.rx[i - 2]) << 16 | f.rx[i - 1] << 8 | f.rx[i]);
            f.tx.insert(f.tx.end(), 3, 0); f.rx.insert(f.rx.end(), 3, 0);
          } else last_rise = true;
        }
        break;
      }
      case FALL:
        sck = false;
        if (bitn < 8 * f.tx.size()) { mosi = f.tx[bitn / 8] >> (7 - bitn % 8) & 1; st = RISE; }
        else st = TRAIL;
        break;
      case TRAIL: cs = true; st = GAP; break;
      case GAP: st = IDLE; wait = 0; finished(); break;
      default: break;
    }
  }

  void step(uint32_t em, uint32_t ev) {
    if (noise && --nzwait < 0) { nz = random(); nzwait = random() % 40; }
    pins = levels(em, ev);
    if (!chans.empty() && t % every == 0) {
      uint32_t b = 0;
      for (size_t i = 0; i < chans.size(); i++) b |= (pins >> chans[i] & 1) << i;
      trace.push_back(b);
      if (chans.size() > 8) trace.push_back(b >> 8);
    }
    spi();
    uint32_t in = pins;
    if (lag) {
      line.push_back(pins);
      while (int(line.size()) > lag + 1) line.pop_front();
      in = line.front();
    }
    if (tap.on) tap.levels((in >> 16 & 31) << 8 | (in & 0xFF));
    clock(uint8_t(cs << 7 | sck << 6 | mosi << 5 | (in >> 16 & 31)), uint8_t(in));
    quiet = cs ? quiet + 1 : bitn < 16 || f.tx[0] & 0x80 ? quiet : 0;  // CS high, or an address, or a write
    if (quiet > 4 && rtl->uo_out >> 7) miso_bad++;
  }

  uint64_t run(uint64_t n, uint32_t em, uint32_t ev, bool stop_change, int stop_frame) {
    uint32_t p0 = pout, e0 = poe;
    uint64_t k = 0;
    while (k < n) {
      step(em, ev);
      k++;
      if (stop_change && (pout != p0 || poe != e0)) break;
      if (stop_frame == 1 && manual_done) break;
      if (stop_frame == 2 && last_rise && f.kind == Frame::MANUAL) break;
    }
    return k;
  }

  bool busy() const { return st != IDLE || !todo.empty(); }

  // rst_n low for n clocks, whatever is going on, then high for six.  Returns the clocks of the reset
  // on which an output was not 0 or a uio pin not an input.
  int reset(int n) {
    int bad = 0;
    st = IDLE; cs = true; sck = mosi = false; wait = 0; quiet = 0; todo.clear(); manual_done = true;
    for (int i = 0; i < n; i++) { clock(0x9F, 0xFF, false); bad += pout != 0 || poe != 0; }
    for (int i = 0; i < 6; i++) clock(0x9F, 0xFF);
    return bad;
  }
};

bool Chip::tapped = false;

// Play a tap back into a chip, as the FPGA does, and return both digests; stop dead after `stop` clocks, if given.
uint64_t play(Vrtl &m, const uint32_t *a, size_t na, const uint32_t *b, size_t nb, uint64_t stop) {
  Tap t;
  size_t i = 0;
  std::vector<uint8_t> tx;
  uint32_t reps = 0;
  uint64_t wait = 0, at = 0;                                          // clocks of idling left; clock within the frame
  bool cs = true, sck = true, mosi = true, busy = false;
  for (size_t j = 0; j < nb; j++)
    for (uint32_t run = (b[j] >> 13) + 1; run; run--) {
      if (t.n >= 12) {
        if (t.n == 12) sck = mosi = false;
        if (!busy && wait) wait--;
        while (!busy && !wait && i < na) {
          uint32_t w = a[i++];
          if (w >> 31) {
            reps = w >> 12 & 0x3FFFF; tx.resize(w & 0xFFF);
            for (size_t k = 0; k < tx.size(); k++) { tx[k] = uint8_t(a[i] >> (24 - 8 * (k & 3))); if ((k & 3) == 3 || k + 1 == tx.size()) i++; }
            busy = true; at = 0;
          } else { wait = w; break; }
        }
        if (busy) {
          uint64_t bits = 8 * tx.size(), bit = at / 8 < bits ? at / 8 : bits - 1;
          if (at == 0) cs = false;
          sck = at >= 4 && at - 4 < 8 * bits && ((at - 4) & 7) < 4;
          if (at < 8 * bits) mosi = tx[bit / 8] >> (7 - bit % 8) & 1;
          if (at == 8 * bits + 4) cs = true;
          if (++at == 8 * bits + 9) { at = 0; if (!--reps) busy = false; }
        }
      }
      Chip::edge(m, uint8_t(cs << 7 | sck << 6 | mosi << 5 | (b[j] >> 8 & 31)), uint8_t(b[j]), t.n >= 6, &t);
      if (t.n == stop) return uint64_t(t.early) << 32 | t.digest;
    }
  return uint64_t(t.early) << 32 | t.digest;
}

double sc_time_stamp() { return 0; }

extern "C" {
Chip *chip_new(int gate) { return new Chip(gate != 0); }
void chip_free(Chip *c) { delete c; }
int chip_has_gate() {
#ifdef WITH_GATE
  return 1;
#else
  return 0;
#endif
}
void chip_net(Chip *c, uint32_t mask) { c->nets.push_back(mask); c->netpins |= mask; }
void chip_half(Chip *c, int h) { c->half = h; }
void chip_lag(Chip *c, int n) { c->lag = n; }
void chip_noise(Chip *c, uint32_t mask) { c->noise = mask; }
void chip_record(Chip *c, const int *ch, int n, uint64_t every) { c->chans.assign(ch, ch + n); c->every = int(every); }
uint64_t chip_run(Chip *c, uint64_t n, uint32_t em, uint32_t ev, int stop_change, int stop_frame) {
  return c->run(n, em, ev, stop_change != 0, stop_frame);
}
void chip_frame(Chip *c, const char *d, int n) {
  Frame g;
  g.tx.assign(reinterpret_cast<const uint8_t *>(d), reinterpret_cast<const uint8_t *>(d) + n);
  c->manual_done = false;
  c->todo.push_back(std::move(g));
}
int chip_frame_done(Chip *c) { return c->manual_done; }
int chip_response(Chip *c, char *b, int n) {
  int k = int(c->response.size()) < n ? int(c->response.size()) : n;
  memcpy(b, c->response.data(), k);
  return k;
}
void chip_auto(Chip *c, int feed, int pop) { c->feed = feed; c->pop = pop; }
void chip_stream(Chip *c, int on) { c->stream = on; }
void chip_queue(Chip *c, int core, uint32_t w) { c->q[core].push_back(w); c->fed = 0; }
void chip_depth(Chip *c, int core, int d) { c->depth[core] = d; }
int chip_queued(Chip *c) {
  int n = 0;
  for (auto &x : c->q) n += int(x.size());
  return n;
}
int chip_busy(Chip *c) { return c->busy(); }
int chip_rx_n(Chip *c, int core) { return int(c->rx[core].size()); }
uint32_t chip_rx(Chip *c, int core, int i) { return c->rx[core][i]; }
uint32_t chip_stat(Chip *c) { return c->stat; }
uint32_t chip_pins(Chip *c) { return c->pins; }
uint32_t chip_pout(Chip *c) { return c->pout; }
uint32_t chip_poe(Chip *c) { return c->poe; }
uint64_t chip_time(Chip *c) { return c->t; }
uint64_t chip_clean(Chip *c) { return c->clean; }
uint64_t chip_fed(Chip *c) { return c->fed; }
uint64_t chip_trace_n(Chip *c) { return c->trace.size(); }
void chip_trace(Chip *c, char *b, uint64_t off, uint64_t n) { memcpy(b, c->trace.data() + off, n); }
void chip_tap(int on) { Chip::tapped = on != 0; }
int chip_tap_end(Chip *c) { c->tap.finish(); return int(c->tap.a.size()); }
int chip_tap_n(Chip *c, int which) { return int((which ? c->tap.b : c->tap.a).size()); }
void chip_tap_words(Chip *c, int which, char *b) {
  auto &v = which ? c->tap.b : c->tap.a;
  memcpy(b, v.data(), 4 * v.size());
}
uint32_t chip_tap_digest(Chip *c) { return c->tap.digest; }
uint64_t chip_tap_clocks(Chip *c) { return c->tap.n; }
Vrtl *play_new() { static VerilatedContext ctx; return new Vrtl(&ctx); }
uint64_t play_run(Vrtl *m, const char *a, int na, const char *b, int nb, uint64_t stop) {
  return play(*m, reinterpret_cast<const uint32_t *>(a), na, reinterpret_cast<const uint32_t *>(b), nb, stop);
}
uint64_t chip_gate_bad(Chip *c) { return c->gate_bad; }
uint64_t chip_miso_bad(Chip *c) { return c->miso_bad; }
int chip_reset(Chip *c, int n) { return c->reset(n); }
uint64_t chip_gate_first(Chip *c) { return c->gate_first; }
uint64_t chip_gate_cycles(Chip *c) { return c->gate_cycles; }
}
