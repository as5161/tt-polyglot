"""Eight big letters on a VGA monitor: the program that draws them, for one core.

Another core runs programs/vga_sync.pga, which makes the sync pulses and, on
uo2, a signal that is high while the 640 x 480 picture is on.  screen(text) is
the source of a program that waits for that signal and puts the letters on uo3,
7 ticks for each of their points, on the same 15 MHz ticks.  The letters are in
the program itself, as 21 words of 16 points: a table that it jumps into.

SPDX-License-Identifier: Apache-2.0
"""
import re

FONT = {                                                  # 5 x 7
    "A": "01110 10001 10001 11111 10001 10001 10001", "B": "11110 10001 10001 11110 10001 10001 11110",
    "C": "01110 10001 10000 10000 10000 10001 01110", "D": "11110 10001 10001 10001 10001 10001 11110",
    "E": "11111 10000 10000 11110 10000 10000 11111", "F": "11111 10000 10000 11110 10000 10000 10000",
    "G": "01110 10001 10000 10111 10001 10001 01110", "H": "10001 10001 10001 11111 10001 10001 10001",
    "I": "01110 00100 00100 00100 00100 00100 01110", "J": "00111 00010 00010 00010 00010 10010 01100",
    "K": "10001 10010 10100 11000 10100 10010 10001", "L": "10000 10000 10000 10000 10000 10000 11111",
    "M": "10001 11011 10101 10101 10001 10001 10001", "N": "10001 11001 10101 10011 10001 10001 10001",
    "O": "01110 10001 10001 10001 10001 10001 01110", "P": "11110 10001 10001 11110 10000 10000 10000",
    "Q": "01110 10001 10001 10001 10101 10010 01101", "R": "11110 10001 10001 11110 10100 10010 10001",
    "S": "01111 10000 10000 01110 00001 00001 11110", "T": "11111 00100 00100 00100 00100 00100 00100",
    "U": "10001 10001 10001 10001 10001 10001 01110", "V": "10001 10001 10001 10001 10001 01010 00100",
    "W": "10001 10001 10001 10101 10101 11011 10001", "X": "10001 10001 01010 00100 01010 10001 10001",
    "Y": "10001 10001 01010 00100 00100 00100 00100", "Z": "11111 00001 00010 00100 01000 10000 11111",
    "0": "01110 10001 10011 10101 11001 10001 01110", "1": "00100 01100 00100 00100 00100 00100 01110",
    "2": "01110 10001 00001 00110 01000 10000 11111", "3": "11111 00010 00100 00010 00001 10001 01110",
    "4": "00010 00110 01010 10010 11111 00010 00010", "5": "11111 10000 11110 00001 00001 10001 01110",
    "6": "00110 01000 10000 11110 10001 10001 01110", "7": "11111 00001 00010 00100 01000 01000 01000",
    "8": "01110 10001 10001 01110 10001 10001 01110", "9": "01110 10001 10001 01111 00001 00010 01100",
    "-": "00000 00000 00000 11111 00000 00000 00000", "_": "00000 00000 00000 00000 00000 00000 11111",
}


def points(text):
    """Seven rows of 48 points."""
    rows = ["".join((FONT[c].split()[r] if c in FONT else "00000") + "0" for c in f"{text.upper():8.8}") for r in range(7)]
    return [r.ljust(48, "0") for r in rows]


def addresses(src):
    """`set y, label` means the address of the label: write the number."""
    at, n = {}, 0
    for line in (x.split(";")[0].strip() for x in src.split("\n")):
        if line.endswith(":"):
            at[line[:-1]] = n
        elif line and not line.startswith("."):
            n += 1
    return re.sub(r"(set [xy], )([a-z]\w*)", lambda m: f"{m[1]}{at[m[2]]:<18}; {m[2]}", src)


def screen(text, lines=14):
    table = "".join(f"    set x, 0x{int(r[i + 8:i + 16], 2):02x}\n    set xh, 0x{int(r[i:i + 8], 2):02x}\n    mov pc, y\n"
                    for r in points(text) for i in (0, 16, 32))
    return addresses(f"""; {text}: written by fpga/parts/screen.py
.program screen
.clkdiv 4                        ; the ticks of vga_sync.pga: 7 for a point
.out     uo3 1
.shift   out left
.timing after p1 p1 7 7 !q1
.timing after p2 p2b 7 7
.timing after p2b p2b 7 7 !q2
.timing after p3 p3b 7 7
.timing after p3b p3b 7 7 !dark
.wrap_target
frame:
    wait 0 gpio 9                ; VSYNC
    wait 1 gpio 9
    set y, {(480 - 7 * lines) // 2 - 1}
above:
    wait 1 gpio 10               ; the picture is on
    wait 0 gpio 10
    jmp y-- above
    set x, table
    mov isr, x                   ; ISR: where the next 16 points are
row:
    set x, {lines - 1}
    mov crc, x                   ; CRC: how many more lines of this row
line:
    wait 0 gpio 10
    wait 1 gpio 10
    set y, r1
    mov pc, isr                  ; X = the first 16 points, and back
r1:
    mov osr, x
    mov x, isr
    add x, 3
    mov isr, x
    set y, 14       [10]         ; 22 ticks of margin
p1:
    out pins, 1     [5]
    jmp y-- p1
q1:
    out pins, 1                  ; the 16th point; meanwhile the next word
    set y, r2
    mov pc, isr
r2:
    mov osr, x
p2:
    out pins, 1
    mov x, isr
    add x, 3
    mov isr, x
    set y, 13       [2]
p2b:
    out pins, 1     [5]
    jmp y-- p2b
q2:
    out pins, 1
    set y, r3
    mov pc, isr
r3:
    mov osr, x
p3:
    out pins, 1
    set y, 14       [5]
p3b:
    out pins, 1     [5]
    jmp y-- p3b
dark:
    mov pins, null
    mov x, crc
    jmp x-- again
    mov x, isr                   ; the next row
    add x, 3
    mov isr, x
    set y, end
    jmp x!=y row
.wrap
again:
    mov crc, x
    mov x, isr
    add x, -6
    mov isr, x
    jmp line
table:
{table}end:
""")
