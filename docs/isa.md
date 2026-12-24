# Polyglot instruction set

Polyglot has **four identical cores** (`AW=8`), each with its own **256 x 24-bit** instruction bank (`0x400 + 0x100*core`), giving 1,024 instructions total.
Each core is a tiny processor whose only job is to move bits between pins and
FIFOs at exactly the right clock cycle.

## Execution model (the timing contract)

- Each core advances on a **tick**, produced by its own clock divider: 16 bits
  of whole clocks and 8 bits of fraction (`CLKDIV`; 0 or 1 = every system clock).
- **Every instruction takes exactly `1 + delay` ticks**, where `delay` (0..31)
  is encoded in the instruction, unless it **stalls**.
- Only five things can stall, and while stalled nothing changes except the
  side-set pins: `WAIT` (condition false), blocking `PULL` on an empty TX FIFO,
  blocking `PUSH` on a full RX FIFO, `OUT` with autopull on an empty FIFO, and
  `IN` with autopush into a full FIFO.
- **Side-set** pins are written on every tick the instruction is presented,
  including while it stalls. Side-set wins over a main-op write to the same pin.
- The fetch is pipelined but invisible: a taken jump costs nothing extra.
- Inputs pass a 2-flop synchroniser (2 cycles of fixed latency). Pin writes
  appear on the pads one cycle after the instruction executes. So an instruction
  N clocks after one that makes an edge sees the pads as they were N - 3 clocks after it.

These rules are formally proven on the RTL (see [verification.md](verification.md)).

## Architectural state per core

| state | width | notes |
|---|---|---|
| `PC` | 8 | 256-word bank; `JMP` and wrap are in-page (128-word pages); `MOV`/`OUT` to `PC` and host `PC` writes are absolute |
| `X`, `Y` | 16 | scratch / counters |
| `ISR` + count | 16 + 0..16 | input shift register; pushes are **right-justified** |
| `OSR` + count | 16 + 0..16 | output shift register; count 16 = empty |
| `CRC` | 32 | serial CRC engine: 16-bit (`CRC_WIDE=0`, `crc[15:0]`) or 32-bit (`CRC_WIDE=1`, `crc[31:0]`), programmable polynomial |
| `LCU` | 6 | line-code unit state: `lc_prev` (1b), `lc_half` (1b), `lc_err` (1b sticky), `lc_run` (3b); reset on reset or `CTRL.RESTART` |
| TX / RX FIFO | 4 x 16 each | host-facing |

Shared between cores: 8 event **flags** (host-visible), a 16-bit free-running
**TIME** counter and the pins.

## Pin space

All pin operands index a 32-entry pin space (indices wrap modulo 32):

| index | pins | direction |
|---|---|---|
| 0..7 | `uio[7:0]` | bidirectional (output enable = `PINDIRS`) |
| 8..14 | `uo[6:0]` | output only (reads return the driven value) |
| 15 | `uo[7]` | host MISO (read-only) |
| 16..20 | `ui[4:0]` | input |
| 21..23 | `ui[7:5]` | host SPI (read-only) |
| 24..31 | none | read 0 |

Each core has independent bases for `OUT` (`OUT_BASE`, `OUT_COUNT` 0..16),
`SET` (`SET_BASE`, `SET_COUNT` 0..8), `IN` (`IN_BASE`) and side-set
(`SIDE_BASE`, 1..3 pins), plus a `JMP_PIN`. When several cores write the same
pin in one cycle, the highest-numbered core wins.

Bit `i` of a value drives pin `BASE + i`. `OUT` and `MOV` to `pins` or `pindirs` use the
`OUT` window, `SET` uses the `SET` window. A write covers the whole window: `out pins, 1`
with `OUT_COUNT` 3 also writes 0 to the other two.

**After reset** every `uo` pin is 0 and every `uio` pin is an input, until a program
changes that: an output that idles high (a chip select, a UART line) is low before the
first instruction. Set the idle levels there and wait the protocol's idle time before the first
transfer. For a push-pull `uio` that idles high write `set pins, 1` before `set pindirs, 1`.

**Open-drain mode** (`OD` config bit): every value write to a pin becomes a
direction write. 0 drives low, 1 releases. This is how I2C, SMBus and 1-Wire
work, with no extra instructions.

## Encoding

```
 23    20 19 18  16 15   11 10                 0
+--------+--+------+-------+--------------------+
| opcode |SE| side | delay |      operands      |
+--------+--+------+-------+--------------------+
```

`SE` = side-set enable for this instruction (so side-set is optional per
instruction with no loss of delay bits). `side` = values for up to 3 side pins.

| op | mnemonic | operands `[10:0]` |
|---|---|---|
| 0 | `JMP cond, addr` | `[10:7]` cond, `[6:0]` address in the current 128-word page |
| 1 | `WAIT pol src idx` | `[10]` polarity, `[9:8]` source, `[4:0]` index |
| 2 | `IN src, n` | `[10:8]` source, `[3:0]` bit count (0 = 16) |
| 3 | `OUT dst, n` | `[10:8]` destination, `[3:0]` bit count |
| 4 | `PUSH` / `PULL` | `[10]` 1 = pull, `[9]` iffull/ifempty, `[8]` block |
| 5 | `MOV dst, op src` | `[10:8]` dst, `[7:6]` op, `[3:0]` src |
| 6 | `FLAG set/clr n` | `[10:9]` 0 = set, 1 = clear, `[2:0]` flag |
| 7 | `SET dst, imm8` | `[10:8]` dst, `[7:0]` immediate |
| 8 | `ADD x/y, simm8` | `[10]` 0 = X, 1 = Y, `[7:0]` signed immediate |
| 9..15 | `NOP` | reserved; execute as no-operation (verified) |

### JMP conditions

| code | syntax | jump if |
|---|---|---|
| 0 | *(none)* | always |
| 1 | `!x` | X == 0 |
| 2 | `x--` | X != 0, **then** X = X - 1 (always decrements) |
| 3 | `!y` | Y == 0 |
| 4 | `y--` | Y != 0, then Y = Y - 1 |
| 5 | `x!=y` | X != Y |
| 6 | `pin` | `JMP_PIN` high |
| 7 | `!osre` | OSR not empty (count < pull threshold) |
| 8 | `!pin` | `JMP_PIN` low |
| 9 | `txne` | TX FIFO not empty |
| 10 | `rxnf` | RX FIFO not full |
| 11..15 | - | never |

### WAIT sources

| src | syntax | waits until |
|---|---|---|
| 0 | `wait p gpio n` | absolute pin `n` == p |
| 1 | `wait p pin n` | pin `IN_BASE + n` == p |
| 2 | `wait p flag n` | flag `n` == p; **auto-clears** the flag when `p` = 1 |
| 3 | `wait 1 match` / `wait 0 match` | `(pins[IN_BASE..+15] & Y) == X` (or `!=`) |

`wait match` is Polyglot-specific: it waits for an arbitrary **multi-pin
pattern** in one instruction, for example USB SE0, an I2C bus-idle condition, or a
parallel-bus strobe with a specific address.

### IN sources / OUT destinations

| code | IN source | OUT destination |
|---|---|---|
| 0 | `pins` (from `IN_BASE`) | `pins` (from `OUT_BASE`, `OUT_COUNT` pins) |
| 1 | `x` | `x` |
| 2 | `y` | `y` |
| 3 | `null` (zeros) | `null` (discard) |
| 4 | `isr` | `pindirs` |
| 5 | `osr` | `pc` (computed jump) |
| 6 | `crc` | `isr` (sets ISR count = n) |
| 7 | `time` | - |

`IN`: shift `n` bits into ISR (direction from `IN_DIR`). With autopush, when
the count reaches `PUSH_THRESH` the ISR is pushed in the same instruction
(stall if RX is full: the pin is sampled only when the host has made room).
What the host gets is right-justified: an 8-bit UART byte arrives as `0x00XX` whichever way
it was shifted in. Shifting left, bits left over from before are pushed too: start with
`mov isr, null` if the count is not a full word. Shifting right, only the `n` bits counted since the last
push are there, so to send a register use `in x, 16` and `push`, not `mov isr, x`.

`OUT`: shift `n` bits out of OSR. With autopull, an empty OSR is refilled from
the TX FIFO *in the same instruction*, so streams never lose a bit time. Without autopull
an empty OSR never stalls: it gives zeros.

### PUSH / PULL

`push [iffull] [block|noblock]`, `pull [ifempty] [block|noblock]` (default
`block`). Non-blocking pull from an empty FIFO copies `X` into OSR.
Non-blocking push into a full FIFO drops the data.

`pull` takes the next word and drops whatever was left in the OSR, with autopull on too: that is how
to skip the unused bits of a last word. `pull ifempty` does nothing unless the OSR has
been shifted out (count at the `.shift` threshold), and `push iffull` nothing unless the ISR
is full; both work without autopull and autopush.

### MOV

Destinations: `pins` (0), `x` (1), `y` (2), `crc` (3), `pindirs` (4), `pc` (5), `isr` (6), `osr` (7).
Sources (`a[3:0]`): `pins` (0), `x` (1), `y` (2), `null` (3), `crc` (`crc[15:0]`, 4), `time` (5), `isr` (6), `osr` (7), `status` (8, `{flags[7:0], 2'b0, rx_level[2:0], tx_level[2:0]}`), `crc_hi` (`crc[31:16]`, 9).
Operations (`a[7:6]`, prefix on the source): `!`/`~` invert, `::` bit-reverse, `><` byte-swap.

- `mov crc, src`: when `CRC_WIDE = 1`, replicates the 16-bit result into both halves (`{v, v}`, so `mov crc, !null` initializes `0xFFFFFFFF` in one tick); when `CRC_WIDE = 0`, zero-extends (`{16'h0, v}`).
- `mov osr, src`: the OSR is full afterwards (count 0, 16 bits to go), so `jmp !osre` can count 16 shifts.
- `mov isr, src`: clears `isr_cnt` to 0 and **re-arms the RX LCU** (`lc_prev <= rin[0]`, `lc_half <= 0`, `lc_err <= 0`, `lc_run <= 0`).
- `mov pins, !pins` with `IN_BASE = OUT_BASE` toggles a set of pins in one instruction.

### SET

Destinations: `pins` (0), `x` (1), `y` (2), `crc` (3, zero-extended to 32 bits `{24'h0, imm8}`), `pindirs` (4),
`xh` (5) / `yh` (6) (load the high byte, keep the low byte). `set x` and `set y` clear the
high byte, so a 16-bit constant is `set x, low` and then `set xh, high`.

- `set pins, imm8` also **re-arms the TX LCU** (`lc_prev <= imm8[0]`, `lc_half <= 0`, `lc_run <= 0`; `lc_err` is untouched).

### CRC engine (16-bit and 32-bit)

Each core has a 32-bit CRC register (`crc[31:0]`) controlled by `SHIFTCTRL`:

- `CRC_WIDE = 0`: 16-bit mode using `POLY[15:0]`; taps `c[0]` (reflected) or `c[15]` (MSB-first) and zeroes `crc[31:16]` on each step.
- `CRC_WIDE = 1`: 32-bit mode using `{POLY_HI, POLY}`; taps `c[0]` (reflected) or `c[31]` (MSB-first).
- Fed automatically by every **1-bit** `OUT` (`CRC_SRC[0]`) and/or `IN` (`CRC_SRC[1]`) shift. When the LCU is active, CRC taps the **raw unencoded TX bit** (only when not emitting a stuff bit or first biphase half) or the **decoded RX bit** (only when not suppressing a stuff bit or first biphase half).
- Computes CRC-32 (Ethernet 10BASE-T, USB-PD), CRC-16/MODBUS, CRC-16/USB, CRC-CCITT, CRC-8 (SMBus PEC, 1-Wire), and CRC-5/USB at line rate for free.
- An MSB-first CRC of fewer than 16 bits is written shifted to the top, and is found in the top bits:
  a CRC of `n` bits uses `poly << (16 - n)` (x^6 + x + 1 is `.crc 0x0C00`). Polynomial 1 reflected, or `0x8000` MSB-first, is a parity bit.
- Read `crc[15:0]` via `IN crc` / `MOV` src `4` / host `0xB4+c`, and `crc[31:16]` via `MOV` src `9` / host `0xBC+c`.

### Universal PHY Line Coding Unit (LCU)

Enabled whenever `LC_MODE != 0`, `LC_STUFF != 0`, or `LC_DIFF != 0` (`SHIFTCTRL[23:20]` and `PINCTRL2[14:12]`).
The LCU intercepts **only** 1-bit pin shifts (`IN pins, 1` and `OUT pins, 1`, i.e. `f3 == 0` and `a[3:0] == 1`). All multi-bit or non-pin `IN`/`OUT` instructions bypass it. In the two biphase modes a bit takes **two** such
shifts, one for each half, each as long as you make it. Thomas: a 1 is high, then low. IEEE 802.3: a 1 is low, then high.

| `LC_MODE` | mode | TX (`OUT pins, 1`) | RX (`IN pins, 1`) |
|---|---|---|---|
| `0` | NRZ (+ optional stuff) | If `LC_STUFF != 0` and `lc_run >= LC_STUFF`, drives stuff bit `~lc_prev` (`lc_run <= 1`) without shifting OSR or feeding CRC; else drives raw bit and tracks same-level run (`1..7`). | If `lc_run >= LC_STUFF`, suppresses shift/CRC, sets `lc_err |= (wire == lc_prev)`, resets `lc_run <= 1`; else shifts raw wire bit and tracks run. |
| `1` | NRZI (+ optional stuff) | `raw == LC_POL` toggles `~lc_prev` (`lc_run <= 0`); `raw != LC_POL` holds `lc_prev` (`lc_run++`). If `LC_STUFF != 0` and `lc_run >= LC_STUFF`, forces toggle `~lc_prev` (`lc_run <= 0`) without shifting OSR or feeding CRC. (`LC_POL=0`, `LC_STUFF=6` = USB NRZI.) | If `lc_run >= LC_STUFF`, suppresses shift/CRC, sets `lc_err |= (wire == lc_prev)`, resets `lc_run <= 0`; else decodes `(wire == lc_prev) ^ LC_POL` and updates `lc_run`. |
| `2` | Manchester (two shifts a bit) | Half 0 drives `raw ^ LC_POL` (holds OSR/CRC); half 1 drives `~(raw ^ LC_POL)` (shifts OSR, feeds CRC). `LC_POL=0`: Thomas; `LC_POL=1`: IEEE 802.3. | Half 0 latches `lc_prev <= wire` (no shift); half 1 decodes `lc_prev ^ LC_POL` and sets `lc_err |= (wire == lc_prev)` if mid-bit transition is missing. |
| `3` | BMC (two shifts a bit) | Half 0 toggles `~lc_prev` (holds OSR/CRC); half 1 toggles again if `raw != LC_POL`, else holds `lc_prev` (shifts OSR, feeds CRC). (`LC_POL=0`: USB-PD / S/PDIF.) | Half 0 checks boundary toggle (`lc_err |= (wire == lc_prev)`, no shift); half 1 decodes `(wire != lc_prev) ^ LC_POL`. |

- **Differential drive (`LC_DIFF = 1`)**: `OUT pins, 1` drives `{!tw, tw}` on `OUT_BASE` and `OUT_BASE + 1` (masked by `OUT_COUNT`).
- **Stall behavior**: during a TX stuff bit (`lc_stf_due`), autopull empty-FIFO stalls are suppressed so the stuff bit still emits on schedule; if an RX autopush stalls on a full FIFO, all LCU state is held unchanged.
- **Error flag**: `lc_err` is sticky and visible to the host at `STAT[6]`; clear it via `MOV isr, ...`, `CTRL.RESTART`, or reset.

## Assembler syntax

One file is one program for one core, 128 words at most: `JMP` and wrap stay in a 128-word page
(two programs fit a core's bank). `;` starts a comment.

```
.program name
.define  NAME value
.clkdiv  N                    ; clocks per tick; 4.5 or 390.625 use the fraction (1/256)
.out     base count           ; OUT and MOV to pins, 0..16 pins (base: a number or uo0, uio3, ui1)
.set     base count           ; SET pins, 0..8
.side    base count [pindirs] ; side-set, 1..3 pins (or their directions)
.in      base                 ; IN pins, WAIT PIN, WAIT MATCH, MOV from pins
.jmp_pin pin                  ; JMP PIN and .dpll
.opendrain                    ; a written 0 drives low, 1 releases
.shift   out|in left|right [autopull|autopush] [threshold]    ; threshold: bits per word, default 16
.fifo_join none|tx|rx         ; 4 + 4 words, or 8 in one direction
.crc     poly [reflect] [in] [out] [wide]    ; which 1-bit shifts feed it
.linecode nrz|nrzi|manchester|bmc [thomas|ieee | pol 0|1] [stuff N] [diff]
.dpll    off|falling|rising|both    ; an edge on .jmp_pin restarts the divider
.timing  ...                  ; a timing contract: see timing.md
.origin  N                    ; where in the bank (default 0)
.wrap_target / .wrap          ; the loop that costs nothing
label:   instr [args] [side v] [[delay]]
```

`./pg asm prog.pga` prints the listing and checks the contracts; `./pg run prog.pga --push 0x48,0x69 --cycles 3000 --vcd
out.vcd` runs the program on the cycle-accurate model. (`pgasm` in the comments and in CI is the assembler itself,
`python3 -m polyglot.asm` with `tools/` on the path.)
