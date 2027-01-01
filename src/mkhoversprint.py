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
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
"""Rip the music of Hoversprint (Codemasters) for UADE.

usage: mkhoversprint.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (2109). OUTFILE is a DeliTracker custom module. By convention its
name ends in .cus.

The player is mixed with the title program and its pictures. The format is simple, so
this script works out the notes, and the module has a small player for those.

The licence above is for this script only. The music and samples stay with their owners.
"""

import struct
import sys
import zipfile
import zlib
from collections.abc import Iterator
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks
from custom import PAL_CLOCK
from gameinfo import write_info
from steps import CHANNELS, Credits, Start, Step, build_module

TITLE, SONG = "Hoversprint", "title"
SCORE, SOUNDS = "hover2.mus", "hover2.set"
CONTENTS = 0xF636D93C  # CRC of these files
FRAME = round(PAL_CLOCK / 50)
ROWS = 2  # where they are in the score, after the speed
ROW_SIZE = 2 * CHANNELS
THE_END = b"\xff\xff"

# In the set of sounds: the recordings, their lengths, and where each really starts
RECORDINGS, LENGTHS, PARTS = 0x162, 0xEBC0, 0xEBE0
SOUND_COUNT = 7
GAP = 4  # bytes between recordings
LOOPED = 2  # the only sound that repeats; the game has this number in its code

PERIODS = (204, 216, 229, 242, 257, 272, 288, 305, 323, 343, 363, 384)
SILENCE = "silence"


def read_sounds(data: bytes) -> list[bytes]:
    sounds, at = [], RECORDINGS
    for number in range(SOUND_COUNT):
        length = struct.unpack_from(">H", data, LENGTHS + 2 * number)[0]
        skipped, shorter = struct.unpack_from(">HH", data, PARTS + 4 * number)
        # The sound chip ignores the lowest bit of an address
        start = at + skipped & ~1
        sounds.append(data[start : start + 2 * (shorter or length)])
        at += 2 * length + GAP
    return sounds


def read_steps(score: bytes, sounds: list[bytes]) -> Iterator[Step]:
    """Yield the notes. The game starts over at the end, but the module stops."""
    speed = score[0]
    step = Step(speed, FRAME - 1)
    for at in range(ROWS, len(score), ROW_SIZE):
        row = score[at : at + ROW_SIZE]
        if THE_END in (row[i : i + 2] for i in range(0, len(row), 2)):
            break
        for channel in range(CHANNELS):
            loudness, tone = row[2 * channel : 2 * channel + 2]
            if loudness:
                step.stops.add(channel)
                step.starts[channel] = _read_note(loudness, tone, sounds)
        if step.stops:
            yield step
            step = Step(0)
        step.wait += speed
    step.stops = set(range(CHANNELS))
    yield step


def _read_note(loudness: int, tone: int, sounds: list[bytes]) -> Start:
    period = PERIODS[(tone & 15) - 1]
    octave = loudness >> 6
    period = 2 * period if octave == 0 else period // 2 if octave >= 2 else period
    sound = tone >> 4
    name, length = f"sound {sound}", len(sounds[sound]) // 2
    loop = (name, length) if sound == LOOPED else (SILENCE, 1)
    return Start(name, length, *loop, period, (loudness & 63) + 1)


def read_files(source: Path) -> tuple[bytes, bytes]:
    files = dict(adf_tree(next(read_disks(source))))
    score, sounds = files.get(SCORE, b""), files.get(SOUNDS, b"")
    if zlib.crc32(score + sounds) != CONTENTS:
        raise GameError("not a supported release")
    return score, sounds


def build(score: bytes, data: bytes) -> bytes:
    sounds = read_sounds(data)
    samples = {f"sound {number}": sound for number, sound in enumerate(sounds)}
    samples[SILENCE] = bytes(2)
    credits = Credits(TITLE, TITLE, "P. Webb", 1992)
    return build_module(credits, [read_steps(score, sounds)], samples)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        module = build(*read_files(source))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, source, "hoversprint", [SONG])
    print(f"{target}: {len(module)} bytes, 1 song")


if __name__ == "__main__":
    main()
