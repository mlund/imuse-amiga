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
"""Rip the music of Tass Times in Tonetown for the Amiga.

usage: mktasstimes.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (0390). OUTFILE gets a custom module with the two songs, played by
the game's own code. By convention its name ends in .cus.

The songs were made with Activision's The Music Studio. The game plays both with the
sounds of the first, perhaps because they take so long to compute. The second brings
others, so it follows once more with its own.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks
from gameinfo import write_info
from musicstudio import Player, Subsong, build_module

PROGRAM, ENNIO, TROY = "ad", "ennio.song", "troy.song"
CONTENTS = 0x92FB6B9B  # of these files
PLAYER = Player(
    base=0x1332C,
    blocks=((0x0, 0x4DEC), (-0x13160, -0x12344)),
    data=0x2C40,
    cleared=0x2FEC,
    cleared_end=0x4DEC,
    init=0x0,
    start=0x268,
    start_mode=1,
    state=0x2D52,
    sine=0x2E2A,
    system_calls={
        "alloc_memory": 0x30,
        "create_port": 0x10A,
        "create_request": 0x11A,
        "find_port": 0x12E,
        "put_message": 0x3E0,
        "wait_port": 0x3EE,
        "get_message": 0x3FC,
        "reply_message": 0xD70,
        "do_io": 0xFEA,
        "compare_time": 0x102C,
        "subtract_time": 0x1058,
        "create_task": 0x1154,
        "yield": 0x11CC,  # Delay
        "add_time": 0x16BA,
        "begin_io": 0x2104,
    },
    library_calls={0xC48: 0x28, 0x396: 0x44, 0x26C8: 0x30, 0x384: 0x44},
    open_audio=0x1732,
    repeats_left=0x303C,
)


def read_files(source: Path) -> dict[str, bytes]:
    files = {name.lower(): data for name, data in adf_tree(next(read_disks(source)))}
    names = (PROGRAM, ENNIO, TROY)
    if zlib.crc32(b"".join(files.get(name, b"") for name in names)) != CONTENTS:
        raise GameError("not a supported release")
    return {name: files[name] for name in names}


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        files = read_files(source)
        ennio, troy = files[ENNIO], files[TROY]
        subsongs = [Subsong(ennio, ennio), Subsong(troy, ennio), Subsong(troy, troy)]
        module = build_module(
            files[PROGRAM],
            PLAYER,
            subsongs,
            "Tass Times in Tonetown",
            "Chris French",
        )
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
        "tasstimes",
        ["ennio", "troy", "troy (own sounds)"],
        program=PROGRAM,
        code=[range(base + start, base + end) for start, end in PLAYER.blocks],
        init=base + PLAYER.init,
        start=base + PLAYER.start,
    )
    print(f"{target}: {len(module)} bytes, {len(subsongs)} songs")


if __name__ == "__main__":
    main()
