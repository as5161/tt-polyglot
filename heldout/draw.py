#!/usr/bin/env python3
"""Draw the held-out protocols from a drand round (see POOL.md).

    python3 heldout/draw.py <round> <randomness-hex> [--pool N] [--draw N]

Round 1 (POOL.md): 4 of 16.  Round 2 (POOL2.md): --pool 24.
Round 3 (POOL3.md): --pool 36 --draw 18.
"""
import hashlib
import sys

POOL = 16
DRAW = 4


def draw(seed, pool=POOL, n=DRAW):
    out, k = [], 0
    while len(out) < n:
        i = int(hashlib.sha256((seed + str(k)).encode()).hexdigest(), 16) % pool
        if i not in out:
            out.append(i)
        k += 1
    return out


if __name__ == "__main__":
    pool, n = POOL, DRAW
    if "--pool" in sys.argv:
        pool = int(sys.argv[sys.argv.index("--pool") + 1])
    if "--draw" in sys.argv:
        n = int(sys.argv[sys.argv.index("--draw") + 1])
    rnd, seed = sys.argv[1], sys.argv[2].strip().lower()
    assert len(seed) == 64 and all(c in "0123456789abcdef" for c in seed), "randomness must be 64 hex digits"
    print(f"drand round {rnd}: randomness {seed}")
    print("drawn pool indices:", draw(seed, pool, n))
