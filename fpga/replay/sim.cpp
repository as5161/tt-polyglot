// replay_core on a simulated board: Python talks to its UART (replay.py --sim).
// SPDX-License-Identifier: Apache-2.0
#include <cstdint>
#include <deque>

#include "Vreplay_core.h"
#include "verilated.h"

double sc_time_stamp() { return 0; }

struct Board {
  VerilatedContext ctx;
  Vreplay_core m{&ctx};
  int div;
  std::deque<uint8_t> in, out;
  int ibit = 0, icnt = 0, obit = 0, ocnt = 0;
  uint8_t ish = 0, osh = 0;
  explicit Board(int d) : div(d) { m.rx = 1; for (int i = 0; i < 100; i++) tick(); }
  void tick() {
    if (ibit == 0 && !in.empty()) { ish = in.front(); in.pop_front(); ibit = 10; icnt = div; m.rx = 0; }
    else if (ibit && --icnt == 0) {
      icnt = div;
      if (--ibit == 0) m.rx = 1;
      else m.rx = ibit == 1 ? 1 : ish >> (9 - ibit) & 1;
    }
    m.clk = 0; m.eval(); m.clk = 1; m.eval();
    if (obit == 0) { if (!m.tx) { obit = 9; ocnt = div + div / 2; } }
    else if (--ocnt == 0) {
      ocnt = div;
      if (--obit == 0) out.push_back(osh);
      else osh = uint8_t(osh >> 1 | m.tx << 7);
    }
  }
};

extern "C" {
Board *board_new(int div) { return new Board(div); }
void board_write(Board *b, const char *d, int n) { b->in.insert(b->in.end(), d, d + n); }
int board_read(Board *b, char *d, int n, uint64_t most) {      // run until n bytes have come back
  while (int(b->out.size()) < n && most--) b->tick();
  int k = 0;
  while (k < n && !b->out.empty()) { d[k++] = char(b->out.front()); b->out.pop_front(); }
  return k;
}
int board_waiting(Board *b, int ticks) { while (ticks--) b->tick(); return int(b->out.size()); }
}
