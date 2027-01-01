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
"""Rip the title music of Superstar Ice Hockey (Mindscape) for UADE.

usage: mksuperstar.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (0088). OUTFILE is a DeliTracker custom module. By convention its
name ends in .cus.

The player is part of the title program, which needs the system. So this script works
out the notes by its rules, and the module has a small player for those.

The bass is silent in the game: its wave is a flat line, likely because the program
works out the slope in whole numbers. The songs are as the game plays them, and the two
with a bass follow again with a triangle.

The licence above is for this script only. The music and samples stay with their owners.
"""

import struct
import sys
import zipfile
import zlib
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

from amigadisk import GameError, adf_tree, read_disks
from amigahunk import load_executable
from custom import PAL_CLOCK
from gameinfo import write_info
from steps import CHANNELS, VOLUME, Credits, Start, Step, build_module

TITLE = "Superstar Ice Hockey"
PROGRAM, PING = "title", "ping_paddle"
CONTENTS = 0x82C75BF7  # CRC of these files
FRAME = round(PAL_CLOCK / 60)  # the program counts NTSC frames

# Where things are in the program
LENGTHS, PERIODS, FADES = 0x3524, 0x3532, 0x354C


class Song(NamedTuple):
    """Where the notes and their durations are, for each channel."""

    name: str
    notes: tuple[int, ...]
    durations: tuple[int, ...]


# In the program's order. It plays the last one first, and never the first one.
SONGS = (
    Song(
        "unused",
        (0x3554, 0x3554, 0x38EA, 0x3C70),
        (0x371F, 0x371F, 0x3AAD, 0x4051),
    ),
    Song(
        "credits",
        (0x4432, 0x4432, 0x44A6, 0x44DE),
        (0x446C, 0x446C, 0x44C2, 0x4562),
    ),
    Song(
        "title",
        (0x45E6, 0x45E6, 0x4648, 0x46DC),
        (0x4617, 0x4617, 0x4692, 0x4712),
    ),
)
TICKS = 4  # frames in one unit of duration
LOUDEST = 63
FADE_START = 3  # frames before a note ends
DRUM_CHANNEL, DRUM_LENGTH = 3, 0x400  # length in words, by the program

# The program makes its waves in one block: a saw, a flat line, a square and the ping
TABLE, WAVE, OCTAVES = 0x3F8, 512, 7
SAW, BASS, SQUARE, DRUM = (i * TABLE for i in range(4))
SLOPE = 0.75  # our guess: it lets the wave just fill the range
WAVES = (("saw", SAW), ("saw", SAW), ("square", SQUARE), ("bass", BASS))
TURNS = (0, 170, 342)  # where the program turns the bass up, down and up again


def make_triangle() -> bytes:
    wave, level = bytearray(), 0.0
    for i in range(WAVE):
        wave.append(int(level) & 255)
        level += -SLOPE if TURNS[1] <= i < TURNS[2] else SLOPE
    return bytes(wave)


def make_waves(ping: bytes, bass: bytes) -> bytes:
    """Return the block. In each table, the next octaves follow the lowest."""
    block = bytearray()
    for wave in (
        bytes((i // 2 - 128) & 255 for i in range(WAVE)),
        bass,
        b"\x4b" * (WAVE // 2) + b"\xb5" * (WAVE // 2),
    ):
        for octave in range(OCTAVES):
            block += wave[:: 1 << octave]
    size = struct.unpack_from(">I", ping)[0]
    return bytes(block) + ping[6 : 6 + size]


class Performance:
    """Plays a song as the game does, to find out which notes start and stop when."""

    def __init__(self, program: bytes, waves: bytes, song: Song, prefix: str) -> None:
        self.program = program
        self.waves = waves
        self.song = song
        self.prefix = prefix  # of its samples
        self.samples: dict[str, bytes] = {}
        self.step = Step(1, FRAME - 1)

    def steps(self) -> Iterator[Step]:
        place, left = [0] * CHANNELS, [0] * CHANNELS
        while True:
            for channel in range(CHANNELS):
                if left[channel] <= 0:
                    self.step.stops.add(channel)
                    at = place[channel]
                    left[channel] = (
                        TICKS * self.program[self.song.durations[channel] + at]
                    )
                    if not left[channel]:  # the first channel to end stops them all
                        self.step.stops = set(range(CHANNELS))
                        self.step.starts.clear()
                        self.step.writes.clear()
                        yield self.step
                        return
                    place[channel] += 1
                    self._start(channel, self.program[self.song.notes[channel] + at])
                elif left[channel] <= FADE_START:
                    loudness = self._word(FADES + 2 * channel) * (left[channel] - 1)
                    self.step.writes.append((VOLUME + 16 * channel, loudness // 3))
                left[channel] -= 1
            if self.step.stops or self.step.starts or self.step.writes:
                yield self.step
                self.step = Step(0)
            self.step.wait += 1

    def _word(self, at: int) -> int:
        return struct.unpack_from(">H", self.program, at)[0]

    def _start(self, channel: int, note: int) -> None:
        octave, tone = note >> 4, note & 15
        if not tone:
            return
        length = self._word(LENGTHS + 2 * octave)
        if channel == DRUM_CHANNEL and not octave:
            # Past the end is whatever the memory had. Here, it's silence.
            name, at, length = "ping", DRUM, DRUM_LENGTH
        else:
            # These lengths are twice the wave, so that the next octaves sound as well
            wave, table = WAVES[channel]
            name = f"{wave} {octave}"
            at = table + 2 * WAVE - (2 * WAVE >> octave)
        name = self.prefix + name
        self.samples[name] = self.waves[at : at + 2 * length].ljust(2 * length, b"\0")
        period = self._word(PERIODS + 2 * tone)
        self.step.starts[channel] = Start(name, length, name, length, period, LOUDEST)


def read_files(source: Path) -> tuple[bytes, bytes]:
    files = dict(adf_tree(next(read_disks(source))))
    program, ping = files.get(PROGRAM, b""), files.get(PING, b"")
    if zlib.crc32(program + ping) != CONTENTS:
        raise GameError("not a supported release")
    return bytes(load_executable(program, 0)[0]), ping


def build(program: bytes, ping: bytes) -> tuple[bytes, list[str]]:
    """Return the module and the titles of its songs."""
    songs, corrected, samples = {}, {}, {}
    for bass, prefix, titles in (
        (bytes(WAVE), "", songs),
        (make_triangle(), "corrected ", corrected),
    ):
        waves = make_waves(ping, bass)
        for song in SONGS:
            performance = Performance(program, waves, song, prefix)
            steps = list(performance.steps())
            if not prefix:
                titles[song.name] = steps
            elif any(name.startswith(f"{prefix}bass") for name in performance.samples):
                titles[f"{song.name} (with bass)"] = steps
            samples |= performance.samples
    songs |= corrected
    module = build_module(
        Credits(TITLE, TITLE, "unknown", 1988), list(songs.values()), samples
    )
    return module, list(songs)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        module, songs = build(*read_files(source))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, source, "superstarhockey", songs)
    print(f"{target}: {len(module)} bytes, {len(songs)} songs")


if __name__ == "__main__":
    main()
