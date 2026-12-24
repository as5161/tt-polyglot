"""The film's sound: every edge that is drawn ticks, everything that is right rings.

    python3 video/sound.py cues.json SECONDS out.wav

SPDX-License-Identifier: Apache-2.0
"""
import json
import sys
import wave

import numpy as np

SR = 48000
RNG = np.random.default_rng(1)
SCALE = [293.66, 349.23, 392.0, 440.0, 523.25, 587.33, 698.46, 783.99]          # D minor pentatonic
CHORDS = [(73.42, 146.83, 220.0, 293.66, 349.23), (58.27, 116.54, 174.61, 293.66, 349.23),
          (87.31, 130.81, 220.0, 261.63, 392.0), (65.41, 130.81, 196.0, 293.66, 329.63)]


def band(x, lo, hi):
    f = np.fft.rfft(x)
    w = np.fft.rfftfreq(len(x), 1 / SR)
    return np.fft.irfft(f * (1 / (1 + (lo / np.maximum(w, 1)) ** 4)) * (1 / (1 + (w / hi) ** 4)), len(x))


def tick(hz, long=0.03):
    t = np.arange(int(SR * long)) / SR
    return (0.5 * np.sin(2 * np.pi * hz * t) + 0.5 * band(RNG.standard_normal(len(t)), 1200, 5200)) * np.exp(-t / 0.0045) * np.minimum(1, t / 0.0006)


def bell(hz, long=1.6, soft=1.0):
    t = np.arange(int(SR * long)) / SR
    return (np.sin(2 * np.pi * hz * t) * np.exp(-t / 0.42) + 0.22 * np.sin(2 * np.pi * 3.93 * hz * t) * np.exp(-t / 0.07) * soft) * np.minimum(1, t / 0.003)


def pad(n):
    """Four chords, ten seconds each, that flow into one another."""
    t = np.arange(n) / SR
    out = np.zeros((n, 2))
    step, over = 10.0, 3.5
    for k in range(int(n / SR / step) + 2):
        a, b = k * step - over / 2, (k + 1) * step + over / 2
        env = np.clip((t - a) / over, 0, 1) * np.clip((b - t) / over, 0, 1)
        i = env > 0
        for j, hz in enumerate(CHORDS[k % 4]):
            for side in (0, 1):
                d = hz * (1 + (0.0011 if side else -0.0011) * (1 + j % 2))
                s = np.sin(2 * np.pi * d * t[i]) + 0.28 * np.sin(4 * np.pi * d * t[i] + 1) + 0.08 * np.sin(6 * np.pi * d * t[i] + 2)
                out[i, side] += env[i] ** 1.5 * s * (0.5 if j == 0 else 0.45) * (1 + 0.12 * np.sin(2 * np.pi * (0.07 + 0.013 * j) * t[i] + j))
    return out


def main(argv):
    with open(argv[0]) as f:
        cues = json.load(f)
    n = int(float(argv[1]) * SR)
    out = pad(n) * 0.022

    def put(t, s, gain, pan=0.0):
        a = int(t * SR)
        s = s[:max(0, n - a)]
        if len(s) and a >= 0:
            out[a:a + len(s), 0] += s * gain * (1 - pan) / 2 * 1.4
            out[a:a + len(s), 1] += s * gain * (1 + pan) / 2 * 1.4
    last = -1
    for t, what, v in cues:
        if what == "edge":
            put(t, tick(1500 if v else 1150), 0.24, 0.25)
        elif what == "far":
            if t - last > 0.035:
                put(t, tick(1900 if v else 1500), 0.075, RNG.uniform(-0.6, 0.6))
                last = t
        elif what in ("one", "zero"):
            put(t, bell(SCALE[5] if what == "one" else SCALE[2], 0.7), 0.07)
        elif what == "typing":
            for k in range(int(v * 17)):
                put(t + k / 17 + RNG.uniform(0, 0.02), tick(RNG.choice([820, 900, 1010])), 0.09, 0.4)
        elif what == "step":
            put(t, bell(SCALE[v], 1.2), 0.10, -0.4 + 0.16 * v)
        elif what == "good":
            put(t, bell(SCALE[4] + 0 * v), 0.09)
            put(t + 0.09, bell(SCALE[6]), 0.08)
        elif what == "chord":
            for j, hz in enumerate((SCALE[0], SCALE[3], SCALE[5], SCALE[7])):
                put(t + 0.07 * j, bell(hz, 2.6), 0.075, -0.5 + 0.33 * j)
        elif what == "layer":
            put(t, bell(SCALE[v] / 2, 2.2, 0.4), 0.13)
    fade = np.minimum(1, np.arange(n) / (0.8 * SR)) * np.minimum(1, (n - np.arange(n)) / (2.2 * SR))
    out *= fade[:, None]
    peak = np.abs(out).max()
    out *= 0.55 / peak
    print(f"peak {peak:.2f}, mean {20 * np.log10(np.sqrt((out ** 2).mean())):.1f} dBFS")
    with wave.open(argv[2], "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((out * 32767).astype("<i2").tobytes())


if __name__ == "__main__":
    main(sys.argv[1:])
