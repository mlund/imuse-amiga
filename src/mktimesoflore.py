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
"""Extract the music of Times of Lore (1988, Origin) as ProTracker modules.

usage: mktimesoflore.py TIMES_OF_LORE.zip OUT    (Python 3.10 or newer)

The zip is the SPS release 2777, and OUT is a folder. The game keeps its songs as
Soundtracker modules without samples, which many of them share. Players have to guess
what the commands of such old modules mean, and often guess wrong, so these are written
with ProTracker's commands instead.

The licence above covers this script, not the music.
"""

import re
import struct
import sys
import zipfile
from collections.abc import Iterator
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks, u32
from bytekiller import unpack
from gameinfo import write_info

# The programs, the music each loads, and our names for the songs in it
PROGRAMS = [
    ("am-start", "m_tune1", ["title"]),
    ("am-start", "m_tune2", [f"story {page}" for page in range(1, 9)]),
    ("am-end", "m_tune3", ["ending 1", "ending 2"]),
]
PROGRAM_HEADER = 28
# lea samples(pc),a0; move.l music(pc),a1; move.l a1,a5; add.l #song,a1; bsr start
START_SONG = re.compile(rb"\x41\xfa(..)\x22\x7a..\x2a\x49\xd3\xfc(....)\x61\x00", re.S)
LIST_END = 0xFFFFFFFF

TITLE_BYTES = 20
INSTRUMENT = struct.Struct(">22sHHHH")  # name, length, volume, loop start and length
OLD_INSTRUMENTS = 15
INSTRUMENTS = 31
ORDERS = 130  # with the number of them, and a byte players ignore
PATTERN = 1024
NO_RESTART = 127
NO_LOOP = 1
NOTE = 4
ROW = 4 * NOTE

# Commands
NOTHING, OLD_SLIDE_ON, SLIDE, OLD_SLIDE, SPEED = 0x0, 0xE, 0xA, 0xD, 0xF
VOLUME = 0xC
SAME_COMMANDS = {NOTHING, 0x1, 0x2, VOLUME}
# Two notes of the title bend and fade in the same row, but ProTracker has room for one
# command. They bend; the row after, by pattern, row and channel, sets the faded volume.
FADED = {"title": {(25, 14, 3): 17, (25, 24, 3): 7}}


def _find_songs(program: bytes) -> Iterator[tuple[int, list[int]]]:
    """Yield where each song and its samples are in the music, in playing order."""
    for start in START_SONG.finditer(program):
        entry = start.start() + 2 + int.from_bytes(start[1], "big", signed=True)
        samples = []
        while (sample := u32(program, entry)) != LIST_END:
            samples.append(sample)
            entry += 4
        yield int.from_bytes(start[2], "big"), samples


def _convert_command(note: bytes) -> bytes:
    """Give a note's command the number it has in ProTracker."""
    instrument, command, value = note[2] & 0xF0, note[2] & 0x0F, note[3]
    if command in (OLD_SLIDE, OLD_SLIDE_ON):
        command = SLIDE
    elif command == SPEED:
        value &= 0x0F  # all that the game reads
    elif command not in SAME_COMMANDS:
        raise GameError(f"unexpected command {command:X}")
    return note[:2] + bytes([instrument | command, value])


def _build_module(title: str, music: bytes, song: int, samples: list[int]) -> bytes:
    """Join a song and its samples."""
    at = song + TITLE_BYTES
    headers, sounds = [], []
    for number in range(INSTRUMENTS):
        if number >= len(samples):
            headers.append(INSTRUMENT.pack(b"", 0, 0, 0, NO_LOOP))
            continue
        name, length, volume, loop, loop_length = INSTRUMENT.unpack_from(
            music, at + number * INSTRUMENT.size
        )
        sample = samples[number]
        if loop:  # in bytes; the game plays nothing before it
            sample, length = sample + loop, loop_length
        headers.append(INSTRUMENT.pack(name, length, volume, 0, loop_length))
        sounds.append(music[sample : sample + 2 * length])
    at += OLD_INSTRUMENTS * INSTRUMENT.size
    orders = music[at : at + ORDERS]
    count = max(orders[2:]) + 1
    notes = music[at + ORDERS : at + ORDERS + count * PATTERN]
    if len(notes) != count * PATTERN:
        raise GameError("a song is cut short")
    notes = bytearray(
        b"".join(
            _convert_command(notes[n : n + NOTE]) for n in range(0, len(notes), NOTE)
        )
    )
    for (pattern, row, channel), volume in FADED.get(title, {}).items():
        note = pattern * PATTERN + row * ROW + channel * NOTE
        if any(notes[note : note + NOTE]):
            raise GameError("the title song is not the expected one")
        notes[note + 2 : note + NOTE] = VOLUME, volume
    return b"".join(
        [
            title.encode("ascii").ljust(TITLE_BYTES, b"\0"),
            *headers,
            bytes([orders[0], NO_RESTART]),
            orders[2:],
            b"M.K.",
            notes,
            *sounds,
        ]
    )


def build_modules(source: Path) -> dict[str, bytes]:
    """Return the modules by name."""
    files = {
        path.rsplit("/", 1)[-1].lower(): data
        for disk in read_disks(source)
        for path, data in adf_tree(disk)
    }
    modules = {}
    for program, tune, names in PROGRAMS:
        if program not in files or tune not in files:
            raise GameError("this is not Times of Lore")
        songs = list(_find_songs(unpack(files[program])[PROGRAM_HEADER:]))
        # The opening program starts the title song, then those of the story
        songs = songs[:1] if tune == "m_tune1" else songs[-len(names) :]
        music = unpack(files[tune])
        for name, (song, samples) in zip(names, songs, strict=True):
            modules[name] = _build_module(name, music, song, samples)
    return modules


def main() -> None:
    """Write the modules."""
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        modules = build_modules(source)
        target.mkdir(parents=True, exist_ok=True)
        for name, module in modules.items():
            (target / f"{name}.mod").write_bytes(module)
        write_info(target, source, "timesoflore", modules)
    except (GameError, OSError, zipfile.BadZipFile) as e:
        sys.exit(f"{source}: {e}")
    print(f"{target}: {len(modules)} songs")


if __name__ == "__main__":
    main()
