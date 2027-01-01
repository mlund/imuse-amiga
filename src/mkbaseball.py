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
"""Rip the song of GFL Championship Baseball for the Amiga.

usage: mkbaseball.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (2571). OUTFILE gets a custom module with the song, played by the
game's own code. By convention its name ends in .cus.

The game never plays its song, and Championship Baseball (2570) doesn't either. But the
disk of this reissue also has an unfinished version of the game, which does. The player
is the same as in Tass Times in Tonetown, byte for byte.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from dataclasses import replace
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks
from gameinfo import write_info
from mktasstimes import PLAYER as TASS_TIMES
from musicstudio import Subsong, build_module

PROGRAM, SONG = "baseball.beta5", "song_data"
CONTENTS = 0xE7B97D31  # of these files
PLAYER = replace(TASS_TIMES, base=0x10674, blocks=((0x0, 0x4DEC), (-0x104A8, -0xF694)))


def read_files(source: Path) -> dict[str, bytes]:
    files = {name.lower(): data for name, data in adf_tree(next(read_disks(source)))}
    names = (PROGRAM, SONG)
    if zlib.crc32(b"".join(files.get(name, b"") for name in names)) != CONTENTS:
        raise GameError("not a supported release")
    return {name: files[name] for name in names}


def build(files: dict[str, bytes]) -> bytes:
    song = files[SONG]
    return build_module(
        files[PROGRAM],
        PLAYER,
        [Subsong(song, song)],
        "Championship Baseball",
        "Ed Bogas",
    )


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        module = build(read_files(source))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    base = PLAYER.base
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(
        target,
        source,
        "baseball",
        ["Boogie"],
        program=PROGRAM,
        code=[range(base + start, base + end) for start, end in PLAYER.blocks],
        init=base + PLAYER.init,
        start=base + PLAYER.start,
    )
    print(f"{target}: {len(module)} bytes, 1 song")


if __name__ == "__main__":
    main()
