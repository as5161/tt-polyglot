// An ESP32 with the sketch of fpga/esp32_bridge, in front of the simulated
// Basys 3 (basys3_top with the chip's RTL).  The sketch is compiled as it is: this
// file has the few Arduino and IDF functions that it calls, and models of what is
// hardware in the real one: the UART, the I2C and CAN controllers, the two JTAG
// ports, timers and pin interrupts.  Every call takes about the time that it takes
// there.  esp32.py --sim writes to the serial port and reads it.
// SPDX-License-Identifier: Apache-2.0
#include <cstdint>
#include <cstring>
#include <deque>
#include <functional>
#include <vector>

#include "Vsim_bench.h"
#include "verilated.h"

double sc_time_stamp() { return 0; }

// ---------------------------------------------------------------- time and pins

static const int US = 60;                                  // clocks of the board
static VerilatedContext ctx;
static Vsim_bench *m;
static uint64_t now_ = 0, clashes = 0;
static uint32_t rng = 1;
static uint32_t rnd(uint32_t n) { rng ^= rng << 13; rng ^= rng >> 17; rng ^= rng << 5; return rng % n; }
static uint8_t level_[40], out_[40];                       // what the sketch wrote; is it an output
static int rise = 3 * US, link_us = 5;                     // a line with only the ESP32's own pull-up is slow
enum { SCL = 4, SDA = 5, CAN = 7 };                        // bits of JB
static uint8_t pulls = 0;                                  // lines that the ESP32 pulls low
static uint64_t cut = 0;                                   // GPIOs whose wire is missing
static bool wired(int g) { return !(cut >> g & 1); }
static uint64_t let[8];

struct Tap {                                               // one processor's JTAG port
  enum S { TLR, RTI, SELD, CAPD, SHD, E1D, PD, E2D, UPD, SELI, CAPI, SHI, E1I, PI_, E2I, UPI } st = TLR;
  uint32_t dr = 0; int len = 32; uint8_t ir = 0x1E, irs = 0; bool q = false;
  void rise(bool tms, bool tdi) {
    static const uint8_t next[16][2] = {{RTI, TLR}, {RTI, SELD}, {CAPD, SELI}, {SHD, E1D}, {SHD, E1D}, {PD, UPD}, {PD, E2D}, {SHD, UPD}, {RTI, SELD},
                                        {CAPI, TLR}, {SHI, E1I}, {SHI, E1I}, {PI_, UPI}, {PI_, E2I}, {SHI, UPI}, {RTI, SELD}};
    if (st == CAPD) { bool id = ir == 0x1E; dr = id ? 0x120034E5 : 0; len = id ? 32 : 1; }
    if (st == SHD) dr = dr >> 1 | uint32_t(tdi) << (len - 1);
    if (st == CAPI) irs = 1;
    if (st == SHI) irs = uint8_t(irs >> 1 | tdi << 4);
    if (st == UPI) ir = irs;
    st = S(next[st][tms]);
    if (st == TLR) ir = 0x1E;
  }
  void fall() { q = st == SHD ? dr & 1 : irs & 1; }
  bool shifting() const { return st == SHD || st == SHI; }
};
static Tap tap[2];
static bool tck = false;

struct Uart {                                              // the ESP32's UART2 on D25 and D26
  bool on = false, line = true;
  double bit = 520, tin = 0, tout = 0;
  int parity = -1, ibits = 0, obits = -1, errors = 0;      // -1 none, 0 even, 1 odd
  uint32_t sh = 0, osh = 0;
  std::deque<uint8_t> tx, rx;
  void clock(bool in) {
    if (!on) { line = true; return; }
    int data = parity < 0 ? 8 : 9;
    if (!ibits && !tx.empty()) {
      uint8_t b = tx.front(); tx.pop_front();
      sh = uint32_t(b) << 1 | (parity < 0 ? 0x200u : uint32_t(__builtin_parity(b) ^ parity) << 9 | 0x400u);
      ibits = data + 2; tin = double(now_); line = false;
    } else if (ibits && double(now_) >= tin + bit) { tin += bit; if (--ibits) { sh >>= 1; line = sh & 1; } }
    if (obits == -2) { if (in) obits = -1; }
    else if (obits < 0) { if (!in) { obits = 0; osh = 0; tout = double(now_) + 1.5 * bit; } }
    else if (double(now_) >= tout) {
      tout += bit;
      if (obits < data) osh |= uint32_t(in) << obits++;
      else { if (in && (parity < 0 || __builtin_parity(osh) == parity)) rx.push_back(uint8_t(osh)); else errors++; obits = -2; }
    }
  }
};
static Uart uart2;

struct I2cSlave {
  bool on = false, scl = true, sda = true, busy = false, reading = false, mine = false, low = false, any = false;
  uint8_t addr = 0, sh = 0, cur = 0;
  int n = 0, first = 0, due = 0;
  bool nxt = false;
  std::deque<uint8_t> tx;
  std::vector<uint8_t> rx;
  std::function<void()> stop;
  void later(bool pull) { nxt = pull; due = 20; }          // a third of a microsecond after SCL
  void done() { if (any && stop) stop(); any = false; }
  void clock(bool c, bool d) {
    if (due && --due == 0) low = nxt;
    if (!on) return;
    if (scl && c && sda && !d) { done(); busy = true; n = 0; first = 1; mine = false; later(false); }                   // START
    else if (scl && c && !sda && d) { busy = false; later(false); done(); }                                             // STOP
    else if (busy && !scl && c) {
      if (n < 8) sh = uint8_t(sh << 1 | d);
      else if (reading && mine && !first) { if (d) mine = false; }                                                     // no more, says the master
      n++;
    } else if (busy && scl && !c) {
      if (n == 9) { n = 0; if (first == 2) first = 0; }
      if (n == 8 && first == 1) { mine = sh >> 1 == addr; reading = sh & 1; later(mine); if (mine) any = true; first = 2; }
      else if (n == 8 && mine && !reading) { rx.push_back(sh); later(true); }
      else if (n == 8) later(false);
      else if (mine && reading && !first) {
        if (n == 0) { cur = tx.empty() ? 0xFF : tx.front(); if (!tx.empty()) tx.pop_front(); }
        later(!(cur >> (7 - n) & 1));
      } else later(false);
    }
    scl = c; sda = d;
  }
};
static I2cSlave slave;

struct Message { uint32_t id; bool rtr; uint8_t dlc; uint8_t data[8]; bool self; };
struct CanNode {                                           // CAN 2.0A, one sample at 80 % of the bit, as the ESP32 has it
  bool on = false, ack_needed = true, low = false, last = true;
  int bit = 1200, at = 0;
  enum { WAIT, IDLE, RX, TX } st = WAIT;
  int quiet = 0;
  std::vector<bool> tx;                                    // the frame up to the CRC, stuffed
  size_t pos = 0;
  std::deque<Message> queue, in;
  int run = 0; bool prev = true;
  std::vector<bool> bits; int tail = 0; bool good = false;
  uint32_t failed = 0, lost = 0, errors = 0, tec = 0, rec = 0;
  static uint16_t crc(const std::vector<bool> &b, size_t n) {
    uint16_t c = 0;
    for (size_t i = 0; i < n; i++) { bool f = b[i] ^ (c >> 14 & 1); c = uint16_t(c << 1 & 0x7FFF); if (f) c ^= 0x4599; }
    return c;
  }
  static std::vector<bool> frame(const Message &g) {
    std::vector<bool> b{false}, s;
    auto put = [&](uint32_t v, int n) { while (n--) b.push_back(v >> n & 1); };
    put(g.id, 11); put(g.rtr, 1); put(0, 2); put(g.dlc, 4);
    for (int i = 0; !g.rtr && i < g.dlc && i < 8; i++) put(g.data[i], 8);
    put(crc(b, b.size()), 15);
    int run = 0; bool p = true;
    for (bool x : b) {
      if (run == 5) { s.push_back(!p); p = !p; run = 1; }
      run = x == p ? run + 1 : 1; p = x; s.push_back(x);
    }
    if (run == 5) s.push_back(!p);
    return s;
  }
  void give_up(uint32_t &why) { why++; queue.pop_front(); failed++; st = WAIT; quiet = 0; low = false; }
  void clock(bool v) {
    if (!on) { low = false; return; }
    if (last && !v) {                                      // an edge: into step with it
      if (st == IDLE) { at = 0; st = RX; bits.clear(); run = 0; prev = true; tail = 0; good = false; }
      else if (st == RX && at > 2) { int sjw = 3 * bit / 20; if (at < bit * 4 / 5) at -= at < sjw ? at : sjw; else at += bit - at < sjw ? bit - at : sjw; }
    }
    last = v;
    if (at == bit * 4 / 5) sample(v);
    if (++at >= bit) { at = 0; begin(); }
  }
  void begin() {                                           // the level for the next bit
    if (st == IDLE && !queue.empty()) { st = TX; tx = frame(queue.front()); pos = 0; }
    if (st == TX) low = pos < tx.size() && !tx[pos];
    else if (st == RX) low = tail == 2 && good;
  }
  void sample(bool v) {
    if (st == WAIT) { quiet = v ? quiet + 1 : 0; if (quiet >= 11) st = IDLE; return; }
    if (st == TX) {
      size_t n = tx.size();
      if (pos < n && v != tx[pos]) { if (v) { give_up(errors); tec += 8; } else give_up(lost); return; }
      if (pos == n + 1 && v && ack_needed) { give_up(errors); tec += 8; return; }
      if (pos != n + 1 && pos >= n && !v) { give_up(errors); return; }
      if (++pos == n + 13) {                               // delimiter, ACK, delimiter, 7 of EOF, 3 between frames
        if (queue.front().self) in.push_back(queue.front());
        queue.pop_front(); st = IDLE; if (tec) tec--;
      }
      return;
    }
    if (st != RX) return;
    if (!tail) {
      if (run == 5) { if (v == prev) { errors++; rec++; st = WAIT; quiet = 0; return; } run = 1; prev = v; if (whole()) tail = 1; return; }
      run = v == prev ? run + 1 : 1; prev = v; bits.push_back(v);
      if (whole() && run != 5) tail = 1;
      return;
    }
    if (tail == 1) { good = v && crc(bits, bits.size() - 15) == value(bits.size() - 15, 15); if (!good) { errors++; rec++; st = WAIT; quiet = 0; return; } }
    if (tail >= 3 && tail < 10 && !v) { errors++; st = WAIT; quiet = 0; return; }
    if (++tail == 13) {
      Message g{value(1, 11), bits[12], uint8_t(value(15, 4)), {}, false};
      for (int i = 0; !g.rtr && i < g.dlc && i < 8; i++) g.data[i] = uint8_t(value(size_t(19 + 8 * i), 8));
      in.push_back(g); st = IDLE;
    }
  }
  uint32_t value(size_t a, int n) const { uint32_t v = 0; for (int i = 0; i < n; i++) v = v << 1 | bits[a + size_t(i)]; return v; }
  bool whole() const {
    if (bits.size() < 19) return false;
    uint32_t dlc = value(15, 4);
    return bits.size() == 19 + (bits[12] ? 0 : 8 * (dlc < 8 ? dlc : 8)) + 15;
  }
};
static CanNode can;

static std::deque<uint8_t> from_pc, to_pc;
static bool inside = false;                                // in an interrupt or a timer's function
static void (*hear_isr)() = nullptr;
static bool heard = true;
static std::deque<uint64_t> hear_due;
struct Timer { void (*f)(void *) = nullptr; void *arg = nullptr; uint64_t due = 0; };
static Timer *timer = nullptr;

static bool pin(int g) {
  switch (g) {
    case 19: return m->miso;
    case 21: return wired(g) ? m->jb >> SDA & 1 : !(pulls >> SDA & 1 || slave.low);
    case 22: return wired(g) ? m->jb >> SCL & 1 : !(pulls >> SCL & 1);
    case 4: return wired(g) ? m->jb >> CAN & 1 : !can.low;
    case 26: return !wired(g) || m->uo & 1;
    case 33: return wired(g) && m->uo >> 2 & 1;
    default: return out_[g] ? level_[g] : true;
  }
}

static void lines() {                                      // who pulls what, and how fast it comes up again
  uint8_t esp = uint8_t(pulls | slave.low << SDA | can.low << CAN), low, high = 0;
  if (!wired(21)) esp &= uint8_t(~(1 << SDA));
  if (!wired(22)) esp &= uint8_t(~(1 << SCL));
  if (!wired(4)) esp &= uint8_t(~(1 << CAN));
  low = esp;
  for (int i : {SCL, SDA, CAN}) {
    if (m->fpga_low >> i & 1 || esp >> i & 1) let[i] = now_;
    else if (now_ - let[i] < uint64_t(rise)) low |= uint8_t(1 << i);
  }
  if (tap[0].shifting() && wired(15)) (tap[0].q ? high : low) |= 8;      // TDO, only while something is shifted
  m->low = low; m->high = high;
  m->eval();
}

static void tick() {
  m->cs_n = level_[5]; m->mosi = level_[23]; m->sck = level_[18];
  m->ui = uint8_t((uart2.line || !wired(25)) | 6 | (out_[27] && wired(27) ? level_[27] : 1) << 3);
  m->clk = 0; lines(); m->clk = 1; m->eval(); lines();
  now_++;
  clashes += m->clash;
  bool c = !wired(13) || m->jb & 1, tms = !wired(14) || m->jb >> 1 & 1;
  if (c && !tck) { bool q1 = tap[1].q; tap[1].rise(tms, false); tap[0].rise(tms, q1); }        // the second processor comes first in the chain; TDI is not wired
  if (!c && tck) { tap[0].fall(); tap[1].fall(); }
  tck = c;
  uart2.clock(pin(26));
  slave.clock(pin(22), pin(21));
  can.clock(pin(4));
  bool h = pin(33);
  if (h != heard) { heard = h; if (hear_isr) hear_due.push_back(now_ + 100 + rnd(60)); }
  if (inside) return;
  inside = true;
  if (!hear_due.empty() && now_ >= hear_due.front()) { hear_due.pop_front(); if (hear_isr) hear_isr(); }
  if (timer && timer->due && now_ >= timer->due) { timer->due = 0; timer->f(timer->arg); }
  inside = false;
}
static void spend(uint64_t n) { while (n--) tick(); }

// ---------------------------------------------------------------- Arduino and IDF, as much as the sketch uses

#define HIGH 1
#define LOW 0
#define INPUT 1
#define OUTPUT 3
#define CHANGE 3
#define IRAM_ATTR
#define SERIAL_8N1 0
#define SERIAL_8E1 1
#define SERIAL_8O1 2
#define pdMS_TO_TICKS(x) (x)
#define digitalPinToInterrupt(x) (x)
typedef int esp_err_t;
static const esp_err_t ESP_OK = 0, ESP_FAIL = -1;

static void pinMode(int g, int mode) { out_[g] = mode == OUTPUT; }
static void digitalWrite(int g, int v) { level_[g] = uint8_t(v); spend(6); }
static int digitalRead(int g) { spend(6); return pin(g); }
static void delayMicroseconds(uint32_t us) { spend(us * US); }
static void delay(uint32_t ms) { spend(uint64_t(ms) * 1000 * US); }
static uint32_t millis() { spend(20); return uint32_t(now_ / (1000 * US)); }
static uint32_t getCpuFrequencyMhz() { return 240; }
static void attachInterrupt(int, void (*f)(), int) { hear_isr = f; heard = m->uo >> 2 & 1; }
static void detachInterrupt(int) { hear_isr = nullptr; hear_due.clear(); }
static struct { uint32_t getCycleCount() { return uint32_t(now_ * 4); } } ESP;

struct HardwareSerial {
  int n;
  std::deque<uint8_t> &rx() { return n ? uart2.rx : from_pc; }
  void begin(uint32_t) {}
  void begin(uint32_t baud, int cfg, int, int) { uart2 = Uart(); uart2.bit = 60e6 / baud; uart2.parity = cfg == SERIAL_8N1 ? -1 : cfg == SERIAL_8E1 ? 0 : 1; uart2.on = true; }
  void end() { uart2.on = false; }
  void setTimeout(int) {}
  void setRxBufferSize(int) {}
  int available() { spend(12); return int(rx().size()); }
  int read() { spend(uint64_t(n ? 12 : link_us * US)); if (rx().empty()) return -1; int b = rx().front(); rx().pop_front(); return b; }
  size_t readBytes(uint8_t *b, size_t k) {
    size_t i = 0;
    for (uint64_t end = now_ + 1000ull * 1000 * US; i < k && now_ < end;) { if (rx().empty()) spend(600); else b[i++] = uint8_t(read()); }
    return i;
  }
  size_t write(const uint8_t *b, size_t k) { auto &q = n ? uart2.tx : to_pc; q.insert(q.end(), b, b + k); spend(60); return k; }
  void flush() { while (n && (!uart2.tx.empty() || uart2.ibits)) spend(60); }
};
static HardwareSerial Serial{0}, Serial2{2};

struct TwoWire {
  void (*heard_)(int) = nullptr;
  std::deque<uint8_t> r;
  std::vector<uint8_t> w;
  uint8_t to = 0;
  int quarter = 150;
  bool begin(uint8_t addr, int, int, uint32_t) {
    slave = I2cSlave(); slave.on = true; slave.addr = addr;
    slave.stop = [this] { r.assign(slave.rx.begin(), slave.rx.end()); slave.rx.clear(); if (heard_ && !r.empty()) heard_(int(r.size())); };
    return true;
  }
  bool begin(int, int, uint32_t hz) { slave = I2cSlave(); quarter = int(60000000 / hz / 4); return true; }
  void end() { slave = I2cSlave(); }
  void onReceive(void (*f)(int)) { heard_ = f; }
  void onRequest(void (*)()) {}
  size_t slaveWrite(const uint8_t *b, size_t n) { slave.tx.assign(b, b + n); return n; }
  int available() { return int(r.size()); }
  int read() { int b = r.front(); r.pop_front(); return b; }
  // the master, in blocking calls as in the Arduino core
  void scl(bool v) { if (v) pulls &= uint8_t(~(1 << SCL)); else pulls |= uint8_t(1 << SCL); }
  void sda(bool v) { if (v) pulls &= uint8_t(~(1 << SDA)); else pulls |= uint8_t(1 << SDA); }
  bool up() { scl(true); for (int i = 0; i < 50 * 1000 * US; i += 10) { spend(10); if (m->jb >> SCL & 1) return true; } return false; }       // the target may stretch
  bool start() { sda(true); spend(quarter); if (!up()) return false; spend(quarter); sda(false); spend(quarter); scl(false); spend(quarter); return true; }
  void stop() { sda(false); spend(quarter); up(); spend(quarter); sda(true); spend(2 * quarter); }
  int byte(uint8_t b, bool ack) {                          // nine bits; the last one, the acknowledge, is bit 0
    int v = 0;
    for (int i = 8; i >= 0; i--) {
      sda(i ? b >> (i - 1) & 1 : !ack);
      spend(quarter); if (!up()) return -1;
      spend(quarter); v = v << 1 | (m->jb >> SDA & 1); spend(quarter);
      scl(false); spend(quarter);
    }
    return v;
  }
  void beginTransmission(uint8_t a) { to = a; w.clear(); }
  size_t write(const uint8_t *b, size_t n) { w.insert(w.end(), b, b + n); return n; }
  uint8_t endTransmission() {
    if (!start()) return 5;
    int v = byte(uint8_t(to << 1), false);
    if (v < 0 || v & 1) { stop(); return v < 0 ? 5 : 2; }
    for (uint8_t b : w) { v = byte(b, false); if (v < 0 || v & 1) { stop(); return v < 0 ? 5 : 3; } }
    stop();
    return 0;
  }
  size_t requestFrom(int a, int n) {
    r.clear();
    if (!start()) return 0;
    int v = byte(uint8_t(a << 1 | 1), false);
    if (v < 0 || v & 1) { stop(); return 0; }
    for (int i = 0; i < n; i++) { v = byte(0xFF, i + 1 < n); if (v < 0) break; r.push_back(uint8_t(v >> 1)); }
    stop();
    return r.size();
  }
};
static TwoWire Wire1;

typedef Timer *esp_timer_handle_t;
struct esp_timer_create_args_t { void (*callback)(void *); void *arg; int dispatch_method; const char *name; bool skip_unhandled_events; };
static int64_t esp_timer_get_time() { spend(20); return int64_t(now_ / US); }
static esp_err_t esp_timer_create(const esp_timer_create_args_t *a, esp_timer_handle_t *h) { *h = timer = new Timer; timer->f = a->callback; timer->arg = a->arg; return ESP_OK; }
static esp_err_t esp_timer_start_once(esp_timer_handle_t h, uint64_t us) { h->due = now_ + us * US + 600 + rnd(900); return ESP_OK; }      // woken 10 to 25 us late
static esp_err_t esp_timer_stop(esp_timer_handle_t h) { h->due = 0; return ESP_OK; }

enum gpio_num_t { GPIO_NUM_4 = 4 };
enum { GPIO_MODE_INPUT_OUTPUT_OD, GPIO_PULLUP_ONLY, TWAI_TX_IDX };
static void gpio_set_level(gpio_num_t, int) {}
static void gpio_set_direction(gpio_num_t, int) {}
static void gpio_set_pull_mode(gpio_num_t, int) {}
static void gpio_reset_pin(gpio_num_t g) { out_[g] = 0; }
static int gpio_get_level(gpio_num_t g) { spend(6); return pin(g); }
static void esp_rom_gpio_connect_out_signal(int, int, bool, bool) {}

enum twai_mode_t { TWAI_MODE_NORMAL, TWAI_MODE_NO_ACK };
enum twai_state_t { TWAI_STATE_STOPPED, TWAI_STATE_RUNNING, TWAI_STATE_BUS_OFF };
struct twai_timing_config_t { int kbit; };
struct twai_filter_config_t { int all; };
struct twai_general_config_t { twai_mode_t mode; int rx_queue_len; };
struct twai_message_t { uint32_t extd, rtr, ss, self, identifier; uint8_t data_length_code; uint8_t data[8]; };
struct twai_status_info_t { twai_state_t state; uint32_t msgs_to_tx, tx_error_counter, rx_error_counter, tx_failed_count, arb_lost_count, bus_error_count; };
#define TWAI_TIMING_CONFIG_50KBITS() {50}
#define TWAI_TIMING_CONFIG_125KBITS() {125}
#define TWAI_TIMING_CONFIG_500KBITS() {500}
#define TWAI_FILTER_CONFIG_ACCEPT_ALL() {1}
#define TWAI_GENERAL_CONFIG_DEFAULT(tx, rx, mode) {mode, 5}
static esp_err_t twai_driver_install(const twai_general_config_t *g, const twai_timing_config_t *t, const twai_filter_config_t *) {
  can = CanNode(); can.bit = 60000 / t->kbit; can.ack_needed = g->mode == TWAI_MODE_NORMAL; return ESP_OK;
}
static esp_err_t twai_driver_uninstall() { can.on = false; return ESP_OK; }
static esp_err_t twai_start() { can.on = true; return ESP_OK; }
static esp_err_t twai_stop() { can.on = false; can.low = false; return ESP_OK; }
static esp_err_t twai_transmit(const twai_message_t *g, int) {
  Message x{g->identifier, bool(g->rtr), g->data_length_code, {}, bool(g->self)};
  memcpy(x.data, g->data, 8);
  can.queue.push_back(x);
  return ESP_OK;
}
static esp_err_t twai_receive(twai_message_t *g, int ms) {
  for (uint64_t end = now_ + uint64_t(ms) * 1000 * US; can.in.empty(); spend(600)) if (now_ >= end) return ESP_FAIL;
  Message x = can.in.front(); can.in.pop_front();
  *g = twai_message_t(); g->identifier = x.id; g->rtr = x.rtr; g->data_length_code = x.dlc; memcpy(g->data, x.data, 8);
  return ESP_OK;
}
static esp_err_t twai_get_status_info(twai_status_info_t *s) {
  spend(60);
  *s = {can.on ? TWAI_STATE_RUNNING : TWAI_STATE_STOPPED, uint32_t(can.queue.size()), can.tec, can.rec, can.failed, can.lost, can.errors};
  return ESP_OK;
}

#include "../esp32_bridge/esp32_bridge.ino"

extern "C" {
void esp_new(int rise_clocks, int link) {
  rise = rise_clocks; link_us = link;
  m = new Vsim_bench{&ctx};
  level_[5] = 1;
  for (int i = 0; i < 100; i++) tick();
  setup();
}
void esp_write(const uint8_t *b, int n) { from_pc.insert(from_pc.end(), b, b + n); }
int esp_read(uint8_t *b, int n, uint64_t most) {           // the sketch runs until n bytes have come, or for `most` clocks
  for (uint64_t end = now_ + most; int(to_pc.size()) < n && now_ < end;) loop();
  int k = 0;
  while (k < n && !to_pc.empty()) { b[k++] = to_pc.front(); to_pc.pop_front(); }
  return k;
}
void esp_cut(uint64_t gpios) { cut = gpios; }
void esp_run(uint64_t clocks) { for (uint64_t end = now_ + clocks; now_ < end;) loop(); }
uint64_t esp_time() { return now_; }
void esp_stats(uint32_t *o) { o[0] = uint32_t(clashes); o[1] = uint32_t(uart2.errors); o[2] = can.errors; }
}
