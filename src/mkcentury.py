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
"""Build a DeliTracker custom module with the music of Century.

usage: mkcentury.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (0640). OUTFILE is a DeliTracker custom module. By convention its
name ends in .cus.

The songs look like tracker modules, but the game has a player of its own for them. It
is tied up with the rest of the program, so this script works out the notes by its
rules. Some of those are mistakes, and a tracker would play the songs differently:

- A volume in the song comes a tick after its note, which starts with the sample's.
- The commands for a new speed or position also set the volume.
- The title plays one position more than it lists.
- Samples play from the start of their files, whose headers make a click.

The licence above covers this script only, not the game's music in OUTFILE.
"""

import struct
import sys
import zipfile
import zlib
from collections.abc import Iterator
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks
from gameinfo import write_info
from steps import CHANNELS, VOLUME, Credits, Start, Step, build_module

SONGS = {"titletheme": 0x42A9C530, "lowtheme": 0xB0093492}

# Places in a song
LENGTHS, VOLUMES, POSITIONS = 0x0C, 0x2C, 0x6E
SAMPLES = 17
PATTERNS = 0xC8  # with the size before, and a tag after
ROWS, ROW_SIZE = 64, 16

FRAME = 14209  # the timer's value for a screen of 313 lines
TICKS = 6  # in a row, until a song sets its own
SETS_VOLUME, NEXT_POSITION, SPEED = 0xC, 0xD, 0xF


def find_steps(name: str, song: bytes) -> Iterator[Step]:
    lengths = struct.unpack_from(f">{SAMPLES}H", song, LENGTHS)
    volumes = struct.unpack_from(f">{SAMPLES}H", song, VOLUMES)
    count, *positions = struct.unpack_from(">20H", song, POSITIONS)
    if name == "titletheme":
        count += 1  # in the other song that would be a pattern it doesn't have
    ticks, wait, timer = TICKS, 0, FRAME
    for pattern in positions[:count]:
        for row in range(ROWS):
            at = PATTERNS + (pattern * ROWS + row) * ROW_SIZE
            starts, writes, leave = {}, [], False
            for channel in range(CHANNELS):
                period, rest = struct.unpack_from(">HH", song, at + 4 * channel)
                sample, command, value = rest >> 12, rest >> 8 & 15, rest & 0xFF
                if period:
                    label, words = f"{name} {sample}", lengths[sample] // 2
                    volume = volumes[sample]
                    starts[channel] = Start(label, words, label, 1, period, volume)
                if command & SETS_VOLUME:
                    writes.append((VOLUME + 16 * channel, value))
                leave |= command == NEXT_POSITION
                if command == SPEED:
                    ticks = value & 15
            yield Step(wait, timer, starts=starts)
            yield Step(1, writes=writes)
            wait, timer = ticks - 1, 0
            if leave:
                break
    yield Step(wait)


def find_samples(name: str, song: bytes) -> Iterator[tuple[str, bytes]]:
    at = PATTERNS + struct.unpack_from(">I", song, PATTERNS - 4)[0] + 4
    lengths = struct.unpack_from(f">{SAMPLES}H", song, LENGTHS)
    for number, length in enumerate(lengths[1:], 1):
        if length:
            yield f"{name} {number}", song[at : at + length]
            at += length


def build(files: dict[str, bytes]) -> bytes:
    songs, samples = [], {}
    for name, crc in SONGS.items():
        song = files.get(name, b"")
        if zlib.crc32(song) != crc:
            raise GameError("not a supported release")
        songs.append(find_steps(name, song))
        samples |= find_samples(name, song)
    return build_module(Credits("Century", "Century", "unknown", 1991), songs, samples)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        module = build(dict(adf_tree(next(read_disks(source)))))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, source, "century", SONGS)
    print(f"{target}: {len(module)} bytes, {len(SONGS)} songs")


if __name__ == "__main__":
    main()
