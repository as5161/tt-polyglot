// SPDX-License-Identifier: Apache-2.0
// Reads one message a line, "name mark space mark ..." in microseconds, and prints what the
// IRremoteESP8266 library makes of it: name, protocol, bits, value or state, plain words for air conditioners.
#include <cstdio>
#include <iostream>
#include <sstream>
#include <string>
#include "IRac.h"
#include "IRsend.h"
#include "IRsend_test.h"
#include "IRutils.h"

int main() {
  IRsendTest tx(4);
  IRrecv rx(4);
  tx.begin();
  std::string line, name;
  while (getline(std::cin, line)) {
    std::istringstream in(line);
    in >> name;
    tx.reset();
    unsigned d, n = 0;
    for (; in >> d && n < 9000; n++) if (n & 1) tx.space(d); else tx.mark(d);
    if (n & 1) tx.space(60000);
    tx.makeDecodeResult();
    decode_results &r = tx.capture;
    bool ok = rx.decode(&r);
    std::cout << name << '\t' << (ok ? typeToString(r.decode_type).c_str() : "-") << '\t' << (ok ? r.bits : 0) << '\t';
    if (ok && hasACState(r.decode_type)) {
      for (unsigned i = 0; i < r.bits / 8u; i++) printf("%02X", r.state[i]), fflush(stdout);
    } else {
      std::cout << std::hex << r.value << std::dec;
    }
    std::cout << '\t' << (ok ? IRAcUtils::resultAcToString(&r).c_str() : "") << std::endl;
  }
}
