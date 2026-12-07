#!/usr/bin/env python3
"""Generate a deterministic, original procedural ambience WAV for a video job."""
from __future__ import annotations

import argparse
import math
import random
import struct
import wave
from pathlib import Path


def generate(path: Path, duration: float, base_frequency: float, mood: str, seed: int) -> None:
    sample_rate = 48000
    frames = int(duration * sample_rate)
    rng = random.Random(seed)
    noise_state = 0.0
    mood_gain = {
        "ambient": (0.060, 0.030, 0.014),
        "cinematic": (0.075, 0.038, 0.024),
        "mysterious": (0.052, 0.040, 0.018),
        "uplifting": (0.065, 0.034, 0.030),
        "calm": (0.045, 0.026, 0.012),
    }.get(mood, (0.060, 0.030, 0.014))
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as output:
        output.setnchannels(2)
        output.setsampwidth(2)
        output.setframerate(sample_rate)
        for index in range(frames):
            t = index / sample_rate
            fade_in = min(1.0, t / 0.45)
            fade_out = min(1.0, max(0.0, (duration - t) / 0.65))
            envelope = max(0.0, min(fade_in, fade_out))
            breath = 0.86 + 0.14 * math.sin(2.0 * math.pi * 0.13 * t)
            root, fifth, octave = mood_gain
            drone = (
                root * math.sin(2.0 * math.pi * base_frequency * t)
                + fifth * math.sin(2.0 * math.pi * base_frequency * 1.5 * t + 0.35)
                + octave * math.sin(2.0 * math.pi * base_frequency * 2.0 * t + 0.9)
            )
            noise_state = noise_state * 0.994 + rng.uniform(-1.0, 1.0) * 0.006
            air = 0.08 * noise_state
            shimmer = 0.006 * math.sin(2.0 * math.pi * 220.0 * t) * math.sin(2.0 * math.pi * 0.23 * t)
            pulse = 0.008 * math.sin(2.0 * math.pi * (base_frequency * 3.0) * t) * max(0.0, math.sin(2.0 * math.pi * 0.09 * t))
            mono = (drone + air + shimmer + pulse) * envelope * breath
            left = max(-0.92, min(0.92, mono * 0.985))
            right = max(-0.92, min(0.92, mono * (1.015 + 0.01 * math.sin(2.0 * math.pi * 0.07 * t))))
            output.writeframesraw(struct.pack("<hh", int(left * 32767), int(right * 32767)))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    parser.add_argument("--duration", type=float, required=True)
    parser.add_argument("--base-frequency", type=float, default=55.0)
    parser.add_argument("--mood", default="ambient")
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args()
    if not 0 < args.duration <= 15:
        parser.error("duration must be greater than zero and no more than 15 seconds")
    if not 20 <= args.base_frequency <= 400:
        parser.error("base frequency must be between 20 and 400 Hz")
    generate(Path(args.output), args.duration, args.base_frequency, args.mood, args.seed)
    print("Generated original ambience: %s (%.3f seconds)" % (args.output, args.duration))


if __name__ == "__main__":
    main()
