#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
#
# SPDX-License-Identifier: MIT
#
# Copyright (c) 2026 Mikael Lund
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
"""Rip the music of Star Wars (Amiga, 1988).

usage: mkstarwars.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (0403, 2926 or the compilation 0939). OUTFILE is a DeliTracker
custom module. By convention its name ends in .cus.

The song is a Sonix score, but the game has a player of its own for it. That plays the
tune with a sampled trumpet and the bass with half a sine wave. It is tied up with the
rest of the program, so this script works out the notes by its rules.

The licence above covers this script only, not the game's music in OUTFILE.
"""

import math
import struct
import sys
import zipfile
import zlib
from collections.abc import Iterator
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks
from gameinfo import write_info
from smus import REST, read_score
from steps import Credits, Start, Step, build_module

SCORE, TRUMPET = "starwars.smus", "trumpet"
CONTENTS = 0x6ED543F5  # CRC of both
SKIPPED = 8  # the settings that open each voice, and a rest

FRAME = 313 * 227 // 5 - 1  # timer for a screen frame on a PAL Amiga
WHOLE = 1792
ELAPSED, GAP = 16, 32  # a note loses this much each frame, and is cut when this close

CLOCK = 3579546
PITCHES = (880, 830, 784, 740, 698, 659, 622, 587, 554, 523, 493, 466)  # A down to A#

# The trumpet has a recording per octave, the highest first. The game starts reading
# them a little early.
TRUMPET_TOP, TRUMPET_VOLUME = 117, 25
RECORDINGS, ATTACK, LOOP, CYCLE, OCTAVES = 60, 712, 8, 16, 5
BASS_TOP, BASS_VOLUME, WAVE = 57, 64, 120


def play_trumpet(note: int) -> Start:
    octave, semitone = divmod(TRUMPET_TOP - note, 12)
    period = CLOCK // (PITCHES[semitone] * CYCLE)
    attack, loop = ATTACK << octave, LOOP << octave
    name = f"trumpet {octave}"
    return Start(name, attack // 2, f"{name} loop", loop // 2, period, TRUMPET_VOLUME)


def play_bass(note: int) -> Start:
    octave, semitone = divmod(BASS_TOP - note, 12)
    period = CLOCK // ((PITCHES[semitone] >> octave + 2) * WAVE)
    return Start("bass", WAVE // 2, "bass", WAVE // 2, period, BASS_VOLUME)


def find_notes(track: bytes) -> Iterator[tuple[int, int, int]]:
    """Yield the frame each note starts and ends, and which it is. Last is a rest."""
    left, frame = 1 - ELAPSED, 0
    for event, value in zip(track[::2], track[1::2], strict=True):
        length = WHOLE >> (value & 7)
        if value & 8:
            length = (3 * length + 1) // 2
        if value & 0x30 == 0x10:
            length = 2 * length // 3
        left += length
        frames = math.ceil(left / ELAPSED)
        gap = max(0, math.ceil((left - GAP + 1) / ELAPSED))
        yield frame, frame + gap, event
        left -= frames * ELAPSED
        frame += frames
    yield frame, frame, REST


def find_steps(score: bytes) -> Iterator[Step]:
    steps: dict[int, Step] = {}
    ends = []
    tracks = [track[SKIPPED:] for track in read_score(score)[2]]
    for channel, (track, play) in enumerate(
        zip(tracks, (play_trumpet, play_bass), strict=True)
    ):
        for start, end, note in find_notes(track):
            if note < REST:
                steps.setdefault(start, Step(0)).starts[channel] = play(note)
            steps.setdefault(end, Step(0)).stops.add(channel)
        ends.append(end)
    now = 0
    for frame, step in sorted(steps.items()):
        if frame > min(ends):  # the first voice to run out ends the song
            break
        step.wait, now = frame - now, frame
        yield step


def build(score: bytes, trumpet: bytes) -> bytes:
    samples, at = {}, RECORDINGS
    for octave in range(OCTAVES):
        for part, size in (("", ATTACK), (" loop", LOOP)):
            samples[f"trumpet {octave}{part}"] = trumpet[at : at + (size << octave)]
            at += size << octave
    wave = (16384 * math.sin(math.pi * i / WAVE) // 129 for i in range(WAVE))
    samples["bass"] = bytes(map(int, wave))
    steps = list(find_steps(score))
    steps[0].timer = FRAME
    credits = Credits("Star Wars", "Star Wars", "John Williams (composer)", 1988)
    return build_module(credits, [steps], samples)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        files = dict(adf_tree(next(read_disks(source))))
        score, trumpet = files.get(SCORE, b""), files.get(TRUMPET, b"")
        if zlib.crc32(score + trumpet) != CONTENTS:
            raise GameError("not a supported release")
        module = build(score, trumpet)
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, source, "starwars", ["Star Wars"])
    print(f"{target}: {len(module)} bytes")


if __name__ == "__main__":
    main()
