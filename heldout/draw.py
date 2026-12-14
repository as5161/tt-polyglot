#!/usr/bin/env python3
"""Draw the held-out protocols from a drand round (see POOL.md).

    python3 heldout/draw.py <round> <randomness-hex>
"""
import hashlib
import sys

POOL = 16
DRAW = 4


def draw(seed):
    out, k = [], 0
    while len(out) < DRAW:
        i = int(hashlib.sha256((seed + str(k)).encode()).hexdigest(), 16) % POOL
        if i not in out:
            out.append(i)
        k += 1
    return out


if __name__ == "__main__":
    rnd, seed = sys.argv[1], sys.argv[2].strip().lower()
    assert len(seed) == 64 and all(c in "0123456789abcdef" for c in seed), "randomness must be 64 hex digits"
    print(f"drand round {rnd}: randomness {seed}")
    print("drawn pool indices:", draw(seed))
