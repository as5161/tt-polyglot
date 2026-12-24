// test/rtl/chip.cpp for the browser: the same chip and bench, with 64-bit
// arguments passed as doubles because JavaScript numbers are doubles.
// SPDX-License-Identifier: Apache-2.0
#include "../test/rtl/chip.cpp"
#include <emscripten.h>

extern "C" {
EMSCRIPTEN_KEEPALIVE double w_run(Chip *c, double n, uint32_t em, uint32_t ev, int change, int frame) {
  return double(chip_run(c, uint64_t(n), em, ev, change, frame));
}
EMSCRIPTEN_KEEPALIVE void w_record(Chip *c, const int *ch, int n, double every) { chip_record(c, ch, n, uint64_t(every)); }
EMSCRIPTEN_KEEPALIVE double w_time(Chip *c) { return double(chip_time(c)); }
EMSCRIPTEN_KEEPALIVE double w_clean(Chip *c) { return double(chip_clean(c)); }
EMSCRIPTEN_KEEPALIVE double w_fed(Chip *c) { return double(chip_fed(c)); }
EMSCRIPTEN_KEEPALIVE double w_miso_bad(Chip *c) { return double(chip_miso_bad(c)); }
EMSCRIPTEN_KEEPALIVE double w_trace_n(Chip *c) { return double(chip_trace_n(c)); }
EMSCRIPTEN_KEEPALIVE const uint8_t *w_trace(Chip *c, double off) { return c->trace.data() + uint64_t(off); }
}
