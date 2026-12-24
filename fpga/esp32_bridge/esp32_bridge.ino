// An ESP32 between the PC and the Basys 3, and a few real parts for the chip to talk to.
//
// The bridge.  The PC sends a length (two bytes, high byte first) and that many
// bytes; they go out over SPI (mode 0, bit-banged) in one frame, and the bytes
// that came back go to the PC.
//
// Length 0xFFFF: empty a FIFO, because a PC is too slow to catch the edges of an
// infrared remote control.  Four numbers of two bytes follow: the address of the
// FIFO, the milliseconds to wait for its first word, the milliseconds without a
// word that end the recording, and the length of an SPI frame to send first (plus
// 0x8000: play the pattern of 'P' then); then that frame.  The answer: the number
// of words (two bytes) and the words (three bytes each).
//
// Length 0xFFFE: the parts, for fpga/parts/esp32.py.  A letter, the number of bytes
// that follow (two bytes) and those bytes; the answer has a length and bytes too.
//
//   P  times[2]...                 a pattern for D27: low, high, low ... in us
//   A  fifo[2] quiet[2] words[2].. put words into a TX FIFO as it has room, and say what D33 did:
//                                  its first level and the times between its edges, in 0.1 us (four bytes each)
//   U  baud[4] parity              start the UART: TX on D25, RX on D26
//   u  count[2] bytes...           send bytes, then wait for count of them
//   I  address bytes...            be an I2C device on D21 (SDA), D22 (SCL) that answers with these bytes
//   i                              what it has been told since
//   M  kHz[2] address count bytes  be the I2C master: write bytes, then read count; the answer starts with the error code
//   C  kbit[2] mode                start the CAN controller on D4 alone (open-drain); mode 1: hear itself, no acknowledge needed
//   c  id[2] flags length bytes    send one frame, once; the answer: 1 if it was acknowledged
//   r  ms[2]                       the next frame that comes: id[2] flags length bytes
//   s                              the controller's counters
//   X                              let go of every pin above
//
// Needs the Arduino core for the ESP32 (2 or 3) and nothing else.
// SPDX-License-Identifier: Apache-2.0
#include <Arduino.h>
#include <Wire.h>
#include "driver/gpio.h"
#include "driver/twai.h"
#include "esp_rom_gpio.h"
#include "esp_timer.h"
#include "soc/gpio_sig_map.h"

static const int PIN_CS   = 5;   // D5  -> Basys 3 JA1 (J1)
static const int PIN_MOSI = 23;  // D23 -> Basys 3 JA2 (L2)
static const int PIN_MISO = 19;  // D19 -> Basys 3 JA3 (J2)
static const int PIN_SCK  = 18;  // D18 -> Basys 3 JA4 (G2)
static const int PIN_PLAY = 27;  // D27 -> JA10 (ui3)
static const int PIN_HEAR = 33;  // D33 <- JC3  (uo2)
static const int PIN_TX   = 25;  // D25 -> JA7  (ui0)
static const int PIN_RX   = 26;  // D26 <- JC1  (uo0)
static const int PIN_SDA  = 21;  // D21 -- JB8  (uio5)
static const int PIN_SCL  = 22;  // D22 -- JB7  (uio4)
static const gpio_num_t PIN_CAN = GPIO_NUM_4;    // D4 -- JB10 (uio7)
// D13, D14 and D15 are the ESP32's own JTAG port (TCK, TMS, TDO): JB1, JB2 and JB4.  No code here.

static const uint16_t R_FIFOSTAT = 0x00A3;       // bit n: the TX FIFO of core n is full

uint8_t buf[2100];
static const uint16_t MOST = 3000;
uint8_t words[3 * MOST];

static uint16_t u16(const uint8_t *b) { return (uint16_t)(b[0] << 8 | b[1]); }

// ---------------------------------------------------------------- SPI

uint8_t spi_xfer(uint8_t out) {
  uint8_t in = 0;
  for (int i = 7; i >= 0; i--) {
    digitalWrite(PIN_MOSI, (out >> i) & 1);
    delayMicroseconds(1);
    in = (in << 1) | digitalRead(PIN_MISO);
    digitalWrite(PIN_SCK, HIGH);
    delayMicroseconds(1);
    digitalWrite(PIN_SCK, LOW);
  }
  return in;
}

void spi_begin() {
  digitalWrite(PIN_CS, LOW);
  delayMicroseconds(1);
}

void spi_end() {
  digitalWrite(PIN_CS, HIGH);
  delayMicroseconds(2);
}

void spi_frame(uint8_t *b, uint16_t n) {         // in place
  spi_begin();
  for (uint16_t i = 0; i < n; i++) b[i] = spi_xfer(b[i]);
  spi_end();
}

bool tx_full(int core) {
  uint8_t f[5] = {R_FIFOSTAT >> 8, R_FIFOSTAT & 0xFF, 0, 0, 0};
  spi_frame(f, 5);
  return f[4] >> core & 1;
}

// ---------------------------------------------------------------- a pattern on one pin, the edges of another

uint16_t plan[1000];
uint16_t plan_n = 0;
volatile uint16_t plan_i = 0;
int64_t plan_due;
esp_timer_handle_t plan_timer = NULL;

void plan_step(void *) {                         // woken 40 us early; the rest is waited out here
  while (esp_timer_get_time() < plan_due) {}
  uint16_t i = plan_i;
  digitalWrite(PIN_PLAY, i < plan_n && !(i & 1) ? LOW : HIGH);
  if (i >= plan_n) return;
  plan_due += plan[i];
  plan_i = i + 1;
  int64_t left = plan_due - esp_timer_get_time() - 40;
  esp_timer_start_once(plan_timer, left > 0 ? left : 0);
}

void play() {
  if (!plan_timer) {
    esp_timer_create_args_t a = {};
    a.callback = plan_step;
    a.name = "play";
    if (esp_timer_create(&a, &plan_timer) != ESP_OK) return;
  }
  esp_timer_stop(plan_timer);
  plan_i = 0;
  plan_due = esp_timer_get_time() + 1000;
  esp_timer_start_once(plan_timer, 900);
}

static const uint16_t EDGES = 2000;
volatile uint32_t edge[EDGES];
volatile uint16_t edges = 0;

void IRAM_ATTR on_edge() {
  uint16_t i = edges;
  if (i >= EDGES) return;
  edge[i] = ESP.getCycleCount();
  edges = i + 1;
}

uint16_t answer(uint16_t n, uint8_t *out) {      // 'A'
  uint16_t fifo = u16(buf), quiet = u16(buf + 2);
  int core = (fifo - 0x80) >> 3;
  edges = 0;
  pinMode(PIN_HEAR, INPUT);
  out[0] = digitalRead(PIN_HEAR);
  attachInterrupt(digitalPinToInterrupt(PIN_HEAR), on_edge, CHANGE);
  uint32_t last = millis();
  uint16_t seen = 0, at = 4;
  while (at < n || millis() - last < quiet) {
    if (at < n && !tx_full(core)) {
      uint8_t f[5] = {(uint8_t)(0x80 | fifo >> 8), (uint8_t)fifo, 0, buf[at], buf[at + 1]};
      spi_frame(f, 5);
      at += 2;
      last = millis();
    }
    if (edges != seen) { seen = edges; last = millis(); }
    if (millis() - last > 3000) break;           // the FIFO stays full
  }
  detachInterrupt(digitalPinToInterrupt(PIN_HEAR));
  uint16_t k = 1;
  uint32_t mhz = getCpuFrequencyMhz();
  for (uint16_t i = 1; i < edges; i++) {
    uint32_t d = (uint32_t)((uint64_t)(edge[i] - edge[i - 1]) * 10 / mhz);
    out[k++] = d >> 24; out[k++] = d >> 16; out[k++] = d >> 8; out[k++] = d;
  }
  return k;
}

void record() {                                  // 0xFFFF
  uint8_t a[8];
  if (Serial.readBytes(a, 8) != 8) return;
  uint32_t wait = u16(a + 2), quiet = u16(a + 4);
  uint16_t first = u16(a + 6) & 0x7FFF, n = 0;
  if (first > sizeof(buf) || Serial.readBytes(buf, first) != first) return;
  if (first) spi_frame(buf, first);
  if (a[6] & 0x80) play();
  uint32_t last = millis(), limit = wait;
  while (n < MOST && millis() - last < limit) {
    spi_begin();
    spi_xfer(a[0] & 0x7F);
    spi_xfer(a[1]);
    for (int i = 0; i < 8 && n < MOST; i++) {
      for (int k = 0; k < 3; k++) words[3 * n + k] = spi_xfer(0);
      if (!(words[3 * n] & 0x80)) break;                // the FIFO is empty
      n++;
      last = millis();
      limit = quiet;
    }
    spi_end();
  }
  uint8_t h[2] = {(uint8_t)(n >> 8), (uint8_t)n};
  Serial.write(h, 2);
  Serial.write(words, 3 * (size_t)n);
}

// ---------------------------------------------------------------- the ESP32's own UART, I2C and CAN controllers

HardwareSerial &Peer = Serial2;
TwoWire &Bus = Wire1;
bool peer_on = false, bus_on = false, can_on = false;
uint8_t told[128];
volatile uint8_t told_n = 0;

void on_receive(int) {
  while (Bus.available()) {
    uint8_t b = Bus.read();
    if (told_n < sizeof(told)) { told[told_n] = b; told_n = told_n + 1; }
  }
}
void on_request() {}                             // the answer is in the transmit buffer already

void let_go() {                                  // 'X'
  if (peer_on) Peer.end();
  if (bus_on) Bus.end();
  if (can_on) { twai_stop(); twai_driver_uninstall(); }
  peer_on = bus_on = can_on = false;
  if (plan_timer) esp_timer_stop(plan_timer);
  const int pins[] = {PIN_PLAY, PIN_TX, PIN_RX, PIN_SDA, PIN_SCL, PIN_CAN};
  for (int p : pins) { gpio_reset_pin((gpio_num_t)p); pinMode(p, INPUT); }
}

static const twai_timing_config_t T50 = TWAI_TIMING_CONFIG_50KBITS(), T125 = TWAI_TIMING_CONFIG_125KBITS(),
                                  T500 = TWAI_TIMING_CONFIG_500KBITS();

uint8_t can_begin(uint16_t kbit, bool alone) {
  const twai_timing_config_t *t = kbit == 50 ? &T50 : kbit == 125 ? &T125 : &T500;
  twai_general_config_t g = TWAI_GENERAL_CONFIG_DEFAULT(PIN_CAN, PIN_CAN, alone ? TWAI_MODE_NO_ACK : TWAI_MODE_NORMAL);
  twai_filter_config_t f = TWAI_FILTER_CONFIG_ACCEPT_ALL();
  g.rx_queue_len = 32;
  if (twai_driver_install(&g, t, &f) != ESP_OK) return 0;
  can_on = true;
  // one pin for both directions: it pulls low for a 0 and lets go for a 1, as a CAN bus needs it
  gpio_set_level(PIN_CAN, 1);
  gpio_set_direction(PIN_CAN, GPIO_MODE_INPUT_OUTPUT_OD);
  gpio_set_pull_mode(PIN_CAN, GPIO_PULLUP_ONLY);
  esp_rom_gpio_connect_out_signal(PIN_CAN, TWAI_TX_IDX, false, false);
  delay(2);
  if (!gpio_get_level(PIN_CAN)) return 2;        // somebody holds the line down
  return twai_start() == ESP_OK;
}

uint16_t part(char op, uint16_t n, uint8_t *out) {      // what to do for a letter; arguments in buf, n of them
  switch (op) {
    case 'P':
      plan_n = n / 2 < 1000 ? n / 2 : 1000;
      for (uint16_t i = 0; i < plan_n; i++) plan[i] = u16(buf + 2 * i);
      digitalWrite(PIN_PLAY, HIGH);
      pinMode(PIN_PLAY, OUTPUT);
      digitalWrite(PIN_PLAY, HIGH);
      return 0;
    case 'A':
      return answer(n, out);
    case 'U': {
      if (peer_on) Peer.end();
      uint32_t baud = (uint32_t)u16(buf) << 16 | u16(buf + 2);
      Peer.setRxBufferSize(1024);
      Peer.begin(baud, buf[4] == 'E' ? SERIAL_8E1 : buf[4] == 'O' ? SERIAL_8O1 : SERIAL_8N1, PIN_RX, PIN_TX);
      peer_on = true;
      delay(5);
      while (Peer.available()) Peer.read();
      return 0;
    }
    case 'u': {
      uint16_t want = u16(buf), k = 0;
      if (n > 2) { Peer.write(buf + 2, n - 2); Peer.flush(); }
      for (uint32_t t = millis(); k < want && millis() - t < 300;)
        if (Peer.available()) out[k++] = Peer.read();
      return k;
    }
    case 'I':
      if (bus_on) Bus.end();
      told_n = 0;
      Bus.onReceive(on_receive);
      Bus.onRequest(on_request);
      bus_on = Bus.begin(buf[0], PIN_SDA, PIN_SCL, (uint32_t)100000);
      out[0] = bus_on;
      if (n > 1) Bus.slaveWrite(buf + 1, n - 1);
      return 1;
    case 'i': {
      uint16_t k = told_n;
      memcpy(out, (const void *)told, k);
      told_n = 0;
      return k;
    }
    case 'M': {
      if (bus_on) Bus.end();
      bus_on = Bus.begin(PIN_SDA, PIN_SCL, (uint32_t)u16(buf) * 1000);
      uint16_t k = 1;
      out[0] = 0;
      if (n > 4) {
        Bus.beginTransmission(buf[2]);
        Bus.write(buf + 4, n - 4);
        out[0] = Bus.endTransmission();
      }
      if (buf[3]) {
        Bus.requestFrom((int)buf[2], (int)buf[3]);
        while (Bus.available()) out[k++] = Bus.read();
      }
      return k;
    }
    case 'C':
      if (can_on) { twai_stop(); twai_driver_uninstall(); can_on = false; }
      out[0] = can_begin(u16(buf), buf[2]);
      return 1;
    case 'c': {
      twai_message_t m = {};
      twai_status_info_t s;
      m.identifier = u16(buf);
      m.rtr = buf[2] & 1;
      m.self = buf[2] >> 1 & 1;
      m.ss = 1;                                  // once: no second try
      m.data_length_code = buf[3];
      for (int i = 0; i < 8 && 4 + i < n; i++) m.data[i] = buf[4 + i];
      twai_get_status_info(&s);
      uint32_t failed = s.tx_failed_count;
      out[0] = twai_transmit(&m, pdMS_TO_TICKS(100)) == ESP_OK;
      for (uint32_t t = millis(); out[0] && millis() - t < 200;) {
        twai_get_status_info(&s);
        if (!s.msgs_to_tx) break;
      }
      if (s.msgs_to_tx || s.tx_failed_count != failed || s.state != TWAI_STATE_RUNNING) out[0] = 0;
      return 1;
    }
    case 'r': {
      twai_message_t m;
      if (twai_receive(&m, pdMS_TO_TICKS(u16(buf))) != ESP_OK) return 0;
      out[0] = m.identifier >> 8; out[1] = m.identifier; out[2] = m.rtr | m.extd << 1; out[3] = m.data_length_code;
      uint8_t k = m.rtr ? 0 : m.data_length_code > 8 ? 8 : m.data_length_code;
      memcpy(out + 4, m.data, k);
      return 4 + k;
    }
    case 's': {
      twai_status_info_t s;
      if (!can_on || twai_get_status_info(&s) != ESP_OK) return 0;
      const uint32_t v[] = {(uint32_t)s.state, s.tx_error_counter, s.rx_error_counter, s.tx_failed_count, s.arb_lost_count, s.bus_error_count,
                            (uint32_t)gpio_get_level(PIN_CAN)};
      uint16_t k = 0;
      for (uint32_t x : v) { out[k++] = x >> 8; out[k++] = x; }
      return k;
    }
    case 'X':
      let_go();
      return 0;
  }
  return 0;
}

void setup() {
  Serial.setRxBufferSize(4096);
  Serial.begin(115200);
  Serial.setTimeout(1000);
  pinMode(PIN_CS, OUTPUT);
  pinMode(PIN_MOSI, OUTPUT);
  pinMode(PIN_SCK, OUTPUT);
  pinMode(PIN_MISO, INPUT);
  digitalWrite(PIN_CS, HIGH);
  digitalWrite(PIN_SCK, LOW);
}

void loop() {
  if (Serial.available() < 2) return;
  uint8_t hi = Serial.read();   // explicit order: C++ does not define it for a|b
  uint8_t lo = Serial.read();
  uint16_t len = ((uint16_t)hi << 8) | lo;

  if (len == 0xFFFF) {
    record();
    return;
  }
  if (len == 0xFFFE) {
    uint8_t h[3];
    if (Serial.readBytes(h, 3) != 3) return;
    uint16_t n = u16(h + 1);
    if (n > sizeof(buf) || Serial.readBytes(buf, n) != n) return;
    n = part((char)h[0], n, words);
    uint8_t a[2] = {(uint8_t)(n >> 8), (uint8_t)n};
    Serial.write(a, 2);
    Serial.write(words, n);
    return;
  }
  if (len == 0 || len > sizeof(buf)) {
    while (Serial.available()) Serial.read();  // drain so one bad frame can't desync
    return;
  }

  size_t got = Serial.readBytes(buf, len);
  if (got != len) {
    while (Serial.available()) Serial.read();
    return;
  }
  spi_frame(buf, len);
  Serial.write(buf, len);
}
