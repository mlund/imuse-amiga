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
"""Build a DeliTracker custom module with the music of Challenge Golf for the Amiga.

usage: mkchallengegolf.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (1015). OUTFILE is a DeliTracker custom module. By convention its
name ends in .cus.

The game's player is mixed with the code for its title screen. So this script works out
the notes by its rules, and the module has a small player for those.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from collections.abc import Iterator
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks
from amigahunk import load_executable
from gameinfo import write_info
from steps import CHANNELS, DEFAULT_TIMER, Credits, Start, Step, build_module

FILES = {"data": 0xC30C04E2, "golf": 0x8C6C3F74}
CREDITS = Credits("Challenge Golf", "Challenge Golf", "", 1991)

# A row has a note for each channel, the last channel first: a period, the sample, and
# sometimes one of these codes. They set how many frames a row lasts, less one.
SPEEDS = {0x23: 4, 0x27: 4, 0x2B: 3, 0x2F: 3, 0x43: 2}
NOTE, END = struct.Struct(">HBB"), 0xFFF
ROW = NOTE.size * CHANNELS
REPEAT = 0x800  # the song fades out when it starts again from here
LOUDEST = 64

SAMPLES, SAMPLE, FIRST_SAMPLE = (
    0x1C396,
    struct.Struct(">I2H"),
    9,
)  # it's for effects too
USED_SAMPLES = (1, 2, 3)
SILENCE = "silence"


def read_samples(program: bytes) -> dict[int, bytes]:
    image, _ = load_executable(program, 0)
    samples = {}
    for number in USED_SAMPLES:
        at = SAMPLES + SAMPLE.size * (number + FIRST_SAMPLE)
        start, _, length = SAMPLE.unpack_from(image, at)
        samples[number] = bytes(image[start : start + 2 * length])
    return samples


def _rows(score: bytes) -> Iterator[tuple[list[tuple[int, int, int]], int]]:
    """Yield the notes of each row, and how loud they are."""
    at, volume = 0, LOUDEST
    repeated = False
    while volume:
        if int.from_bytes(score[at : at + 2], "big") == END:
            at, repeated = REPEAT, True
        row = [NOTE.unpack_from(score, at + NOTE.size * i) for i in range(CHANNELS)]
        volume -= repeated
        yield row, volume
        at += ROW


def play(score: bytes, samples: dict[int, bytes]) -> Iterator[Step]:
    wait, timer, speed, before = 0, DEFAULT_TIMER, 0, LOUDEST
    for row, volume in _rows(score):
        notes = {CHANNELS - 1 - i: note for i, note in enumerate(row) if any(note)}
        for *_, code in row:
            speed = SPEEDS.get(code, speed)
        yield Step(wait, timer, stops=set(notes))  # a frame early
        starts = {}
        for channel, (period, sample, _) in notes.items():
            data = samples[sample >> 4]
            size = len(data) // 2
            starts[channel] = Start(f"{sample >> 4}", size, SILENCE, 1, period, volume)
        step = Step(1, starts=starts)
        if volume != before:
            step.writes = [(0xA8 + 16 * i, volume) for i in range(CHANNELS)]
        yield step
        wait, timer, before = speed, 0, volume
    yield Step(wait, stops=set(range(CHANNELS)))


def build(score: bytes, program: bytes) -> bytes:
    samples = read_samples(program)
    named = {f"{number}": data for number, data in samples.items()}
    return build_module(CREDITS, [play(score, samples)], {SILENCE: bytes(2), **named})


def read_files(source: Path) -> list[bytes]:
    files = dict(adf_tree(next(read_disks(source))))
    if any(zlib.crc32(files.get(name, b"")) != crc for name, crc in FILES.items()):
        raise GameError("not a supported release")
    return [files[name] for name in FILES]


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        module = build(*read_files(source))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, source, "challengegolf", ["title"])
    print(f"{target}: {len(module)} bytes")


if __name__ == "__main__":
    main()
