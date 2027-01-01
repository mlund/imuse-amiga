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
"""Rip the music of GBA Championship Basketball: Two-on-Two for the Amiga.

usage: mkgba.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (2948). OUTFILE gets a custom module with the title song, played
by the game's own code. By convention its name ends in .cus.

The song was made with Activision's The Music Studio. It is not a file on the disk; the
game reads it from blocks that no directory lists. The player is that of Tass Times in
Tonetown, byte for byte, so only its place in the program differs.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from dataclasses import replace
from pathlib import Path

import mktasstimes
from amigadisk import GameError, adf_tree, read_disks
from gameinfo import write_info
from musicstudio import Subsong, build_module

PROGRAM = "gba"
# Where the program looks for the song. It reads the blocks from this one downwards.
SONG_BLOCK, SONG_BYTES = 1073, 0x1146
BLOCK = 512
CONTENTS = 0x3E75BDA0  # of the program and the song
BASE = 0x12580
# The compiler put the table of frequencies elsewhere than in Tass Times.
PLAYER = replace(
    mktasstimes.PLAYER,
    base=BASE,
    blocks=(mktasstimes.PLAYER.blocks[0], (-0x123B4, -0x115A0)),
)


def read_files(source: Path) -> tuple[bytes, bytes]:
    """Return the program and the song."""
    disk = next(read_disks(source))
    program = {name.lower(): data for name, data in adf_tree(disk)}.get(PROGRAM, b"")
    first = SONG_BLOCK - (SONG_BYTES - 1) // BLOCK
    song = b"".join(
        disk[n * BLOCK : (n + 1) * BLOCK] for n in range(SONG_BLOCK, first - 1, -1)
    )[:SONG_BYTES]
    if zlib.crc32(program + song) != CONTENTS:
        raise GameError("not a supported release")
    return program, song


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        program, song = read_files(source)
        module = build_module(
            program,
            PLAYER,
            [Subsong(song, song)],
            "GBA Championship Basketball: Two-on-Two",
            "Ed Bogas",
        )
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(
        target,
        source,
        "gbabasketball",
        ["boogie"],
        program=PROGRAM,
        code=[range(BASE + start, BASE + end) for start, end in PLAYER.blocks],
        init=BASE + PLAYER.init,
        start=BASE + PLAYER.start,
    )
    print(f"{target}: {len(module)} bytes, 1 song")


if __name__ == "__main__":
    main()
