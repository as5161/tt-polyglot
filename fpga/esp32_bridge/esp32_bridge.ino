// ESP32 <-> Basys 3 SPI bridge (mode 0, bit-banged, MSB first).
// Host protocol: 2-byte big-endian length, then <length> payload bytes.
// Bridge clocks the payload out over SPI with CS low for the whole frame,
// then echoes the bytes read from MISO back to the host.
#include <SPI.h>

static const int PIN_CS   = 5;   // D5  -> Basys 3 JA1 (J1)
static const int PIN_MOSI = 23;  // D23 -> Basys 3 JA2 (L2)
static const int PIN_MISO = 19;  // D19 -> Basys 3 JA3 (J2)
static const int PIN_SCK  = 18;  // D18 -> Basys 3 JA4 (G2)

uint8_t buf[1024];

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
