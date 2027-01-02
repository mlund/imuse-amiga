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
"""Build a DeliTracker custom module with the music of Mad Show for the Amiga.

usage: mkmadshow.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (2860 or 2861). OUTFILE is a DeliTracker custom module. By
convention its name ends in .cus.

The game's player takes over a timer of the system, and the sound interrupts. So this
script works out the notes by its rules, and the module has a small player for those.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks, u32
from gameinfo import write_info
from steps import Credits, Start, Step, build_module

MUSIC, MUSIC_CRC = "pres.co", 0x3482C4BA
PROGRAM = "mad.show"
PARTS, PART_COUNT = 0x28E, 12  # where each part is: first the samples, then the songs
SAMPLE_HEADER, SONG_HEADER = 16, 6
PERIODS, LOWEST_PERIODS = 128, struct.pack(">24H", *[5728] * 22, 5404, 5104)

# What the script in the same file sets up for each song
TITLE = {0: (3, 0), 1: (0, 12), 2: (1, 0), 3: (0, 0), 4: (6, 0), 5: (8, 0), 6: (4, 0)}
TITLE[7] = (7, -12)
LEVEL_1 = {0: (5, 0), 1: (6, 0), 2: (2, 0), 3: (8, -6), 4: (3, 0), 5: (8, 0)}
LEVEL_2 = {0: (7, -12), 1: (8, 0), 2: (5, 0), 3: (4, 0), 4: (2, 0), 5: (0, 0)}
LOW, HIGH = 6, 18  # semitones

CREDITS = Credits("Mad Show", "Mad Show", "", 1988)
LOOP, NOTE, INSTRUMENT, RELEASE = range(4)
REST, COMMAND = 0x80, 0xFF  # a byte below is more data for the last command
VOLUME, FULL_VELOCITY = 63, 64

# A tick has two halves, as the player waits before it starts a sample. The rest is what
# the interrupts take, measured in an emulator.
TIMER = 0xAD0 + 0x200 + 152
TEMPO_UNIT, REST_UNIT = 8, 256
SILENCE = "silence"


@dataclass(frozen=True)
class Song:
    """The tempo is that of the first round. Later ones are faster."""

    name: str
    part: int
    instruments: dict[int, tuple[int, int]]  # sample, and semitones
    tempo: int
    pitch: int = LOW


SONGS = (
    Song("title", 9, TITLE, 55),
    Song("level, first tune", 10, LEVEL_1, 55),
    Song("level, second tune", 11, LEVEL_2, 58),
    Song("level, first tune, high", 10, LEVEL_1, 53, HIGH),
    Song("level, second tune, high", 11, LEVEL_2, 58, HIGH),
)


@dataclass
class Sound:
    name: str
    data: bytes
    loop: int  # zero for none
    loop_end: int

    def play(self, period: int, volume: int) -> Start:
        size = (self.loop_end or len(self.data)) // 2
        if self.loop:
            loop_size = (self.loop_end - self.loop) // 2
            return Start(
                self.name, size, f"{self.name} loop", loop_size, period, volume
            )
        return Start(self.name, size, SILENCE, 1, period, volume)

    def parts(self) -> Iterator[tuple[str, bytes]]:
        yield self.name, self.data
        if self.loop:
            yield f"{self.name} loop", self.data[self.loop : self.loop_end]
        if self.loop_end:
            yield f"{self.name} end", self.data[self.loop_end :]


def read_sound(name: str, data: bytes) -> Sound:
    size, _, loop, loop_end = struct.unpack_from(">IHII", data, 2)
    return Sound(name, data[SAMPLE_HEADER:size], loop, loop_end)


def play(
    song: Song, score: bytes, sounds: list[Sound], periods: tuple
) -> Iterator[Step]:
    instruments: dict[int, tuple[Sound, int]] = {}
    playing: dict[int, int] = {}  # periods
    step, at, command = Step(0, TIMER), 0, 0
    while True:
        value = score[at]
        if REST <= value < COMMAND:
            yield step
            rest = (value - REST) * REST_UNIT // (song.tempo * TEMPO_UNIT)
            step, at = Step(rest + 1), at + 1
            continue
        if value == COMMAND:
            command, at = score[at + 1], at + 2
        kind, channel = command & 3, command >> 6
        if kind == LOOP:
            step.stops = {0, 1, 2}
            step.starts = {}
            yield step
            return
        if kind == INSTRUMENT:
            part, semitones = song.instruments[score[at]]
            instruments[channel] = sounds[part], song.pitch + semitones
            at += 1
            continue
        step.stops.add(channel)
        step.starts.pop(channel, None)
        sound, semitones = instruments[channel]
        if kind == NOTE:
            note, velocity = score[at : at + 2]
            at += 2
            if velocity:
                playing[channel] = periods[note + semitones]
                volume = velocity * VOLUME // FULL_VELOCITY
                step.starts[channel] = sound.play(playing[channel], volume)
        elif size := len(sound.data[sound.loop_end :]) // 2 if sound.loop_end else 0:
            step.starts[channel] = Start(
                f"{sound.name} end", size, SILENCE, 1, playing[channel], VOLUME
            )


def read_files(source: Path) -> tuple[bytes, tuple[int, ...]]:
    """Return the music, and the player's periods."""
    files = dict(adf_tree(next(read_disks(source))))
    if MUSIC not in files or PROGRAM not in files:
        raise GameError("not a supported game")
    music, program = files[MUSIC], files[PROGRAM]
    at = program.find(LOWEST_PERIODS)
    if zlib.crc32(music) != MUSIC_CRC or at < 0:
        raise GameError("not a supported release")
    return music, struct.unpack_from(f">{PERIODS}H", program, at)


def build(music: bytes, periods: tuple[int, ...]) -> bytes:
    places = range(PARTS, PARTS + 4 * PART_COUNT, 4)
    parts = [music[at + u32(music, at) :] for at in places]
    first_song = min(song.part for song in SONGS)
    sounds = [read_sound(f"{i}", part) for i, part in enumerate(parts[:first_song])]
    samples = {SILENCE: bytes(2)}
    for sound in sounds:
        samples.update(sound.parts())
    songs = (
        play(song, parts[song.part][SONG_HEADER:], sounds, periods) for song in SONGS
    )
    return build_module(CREDITS, songs, samples)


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
    write_info(target, source, "madshow", [song.name for song in SONGS])
    print(f"{target}: {len(module)} bytes, {len(SONGS)} songs")


if __name__ == "__main__":
    main()
