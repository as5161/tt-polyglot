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

struct Chip {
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

  explicit Chip(bool with_gate) {
    rtl.reset(new Vrtl(&ctx));
#ifdef WITH_GATE
    if (with_gate) gate.reset(new Vgate(&ctx));
#endif
    for (int i = 0; i < 12; i++) clock(0xE0, 0xFF, i >= 6);
    gate_bad = gate_cycles = 0;
  }

  template <class M> static void edge(M &m, uint8_t ui, uint8_t uio, bool rst_n) {
    m.clk = 0; m.ena = 1; m.rst_n = rst_n; m.ui_in = ui; m.uio_in = uio; m.eval();
    m.clk = 1; m.eval();
  }

  void clock(uint8_t ui, uint8_t uio, bool rst_n = true) {
    edge(*rtl, ui, uio, rst_n);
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
    clock(uint8_t(cs << 7 | sck << 6 | mosi << 5 | (in >> 16 & 31)), uint8_t(in));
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
};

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
uint64_t chip_gate_bad(Chip *c) { return c->gate_bad; }
uint64_t chip_gate_first(Chip *c) { return c->gate_first; }
uint64_t chip_gate_cycles(Chip *c) { return c->gate_cycles; }
}
