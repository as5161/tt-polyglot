// ESP32 <-> Basys 3 SPI bridge (mode 0, bit-banged, MSB first).
// Host protocol: 2-byte big-endian length, then <length> payload bytes.
// Bridge clocks the payload out over SPI with CS low for the whole frame,
// then echoes the bytes read from MISO back to the host.
//
// Length 0xFFFF: record a FIFO, because a PC is too slow to catch the edges of an infrared
// remote control.  Four numbers of two bytes follow: the address of the FIFO, the milliseconds
// to wait for its first word, the milliseconds without a word that end the recording, and the
// length of an SPI frame to send first; then that frame.  The answer: the number of words
// (two bytes) and the words (three bytes each).
#include <SPI.h>

static const int PIN_CS   = 5;   // D5  -> Basys 3 JA1 (J1)
static const int PIN_MOSI = 23;  // D23 -> Basys 3 JA2 (L2)
static const int PIN_MISO = 19;  // D19 -> Basys 3 JA3 (J2)
static const int PIN_SCK  = 18;  // D18 -> Basys 3 JA4 (G2)

uint8_t buf[1024];
static const uint16_t MOST = 3000;
uint8_t words[3 * MOST];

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

void record() {
  uint8_t a[8];
  if (Serial.readBytes(a, 8) != 8) return;
  uint32_t wait = (uint32_t)a[2] << 8 | a[3], quiet = (uint32_t)a[4] << 8 | a[5];
  uint16_t first = (uint16_t)a[6] << 8 | a[7], n = 0;
  if (first > sizeof(buf) || Serial.readBytes(buf, first) != first) return;
  if (first) {
    digitalWrite(PIN_CS, LOW);
    delayMicroseconds(1);
    for (uint16_t i = 0; i < first; i++) spi_xfer(buf[i]);
    digitalWrite(PIN_CS, HIGH);
  }
  uint32_t last = millis(), limit = wait;
  while (n < MOST && millis() - last < limit) {
    digitalWrite(PIN_CS, LOW);
    delayMicroseconds(1);
    spi_xfer(a[0] & 0x7F);
    spi_xfer(a[1]);
    for (int i = 0; i < 8 && n < MOST; i++) {
      for (int k = 0; k < 3; k++) words[3 * n + k] = spi_xfer(0);
      if (!(words[3 * n] & 0x80)) break;                // the FIFO is empty
      n++;
      last = millis();
      limit = quiet;
    }
    digitalWrite(PIN_CS, HIGH);
    delayMicroseconds(2);
  }
  uint8_t h[2] = {(uint8_t)(n >> 8), (uint8_t)n};
  Serial.write(h, 2);
  Serial.write(words, 3 * (size_t)n);
}

void setup() {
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
  if (len == 0 || len > sizeof(buf)) {
    while (Serial.available()) Serial.read();  // drain so one bad frame can't desync
    return;
  }

  size_t got = Serial.readBytes(buf, len);
  if (got != len) {
    while (Serial.available()) Serial.read();
    return;
  }

  digitalWrite(PIN_CS, LOW);
  delayMicroseconds(1);
  for (uint16_t i = 0; i < len; i++) {
    buf[i] = spi_xfer(buf[i]);
  }
  digitalWrite(PIN_CS, HIGH);

  Serial.write(buf, len);
}
