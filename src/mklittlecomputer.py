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
"""Rip the music of Little Computer People for the Amiga.

usage: mklittlecomputer.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (0912 or 0913; both give the same music). OUTFILE gets a custom
module with the 17 songs, played by the game's own code. By convention its name ends
in .cus.

The songs were made with Activision's The Music Studio.

The game plays every song with the sounds of Bebop, perhaps because they take so long
to compute. Five songs bring others and use them, so these follow once more, with their
own sounds.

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
from musicstudio import Player, Subsong, build_module, read_title

PROGRAM = "pet"
# In the order of the program's own two lists
SONGS = "requiem.org branden.org intro.org fifties.org modem.org numero.org prelude.org"
SONGS += " bebop.song calypso.song bossa.song canon.song country2.song fivefour.song"
SONGS += " folk.song harmony.song invasion.song leadvocal.song"
# These use instruments of their own, which the game ignores.
OWN_SOUNDS = "numero.org calypso.song country2.song fivefour.song leadvocal.song"
# The game takes the instruments from here, whatever the song.
INSTRUMENT_SONG = "calcsong"
CONTENTS = 0x195F8D7C  # of the songs
BASES = {
    0x48B4ECD0: 0x1E274,
    0xB211FB8C: 0x1E2D8,
}  # of the player, by the program's checksum

PLAYER = Player(
    base=0,  # differs by release
    blocks=((0x0, 0x5AC4),),
    data=0x2B40,
    cleared=0x2EFC,
    cleared_end=0x4CA8,
    init=0x0,
    start=0x210,
    start_mode=0,
    state=0x2C50,
    sine=0x2D3A,
    system_calls={
        "alloc_memory": 0x30,
        "put_message": 0x388,
        "wait_port": 0x396,
        "get_message": 0x3A4,
        "create_port": 0xC62,
        "create_request": 0xC90,
        "find_port": 0xCA8,
        "reply_message": 0xD18,
        "do_io": 0xF92,
        "compare_time": 0xFD4,
        "subtract_time": 0x1000,
        "create_task": 0x10FC,
        "yield": 0x1174,  # Delay
        "add_time": 0x16A2,
        "begin_io": 0x1FF2,
    },
    library_calls={0xBF0: 0x28, 0x33E: 0x44, 0x25C8: 0x30, 0x32C: 0x44},
)


def read_files(source: Path) -> dict[str, bytes]:
    files = {name.lower(): data for name, data in adf_tree(next(read_disks(source)))}
    files = {name.rpartition("/")[2]: data for name, data in files.items()}
    names = [PROGRAM, INSTRUMENT_SONG, *SONGS.split()]
    if missing := set(names) - files.keys():
        raise GameError(f"missing or damaged: {', '.join(sorted(missing))}")
    contents = zlib.crc32(b"".join(files[name] for name in names[1:]))
    if zlib.crc32(files[PROGRAM]) not in BASES or contents != CONTENTS:
        raise GameError("not a supported release")
    return {name: files[name] for name in names}


def choose_subsongs(files: dict[str, bytes]) -> list[Subsong]:
    subsongs = [Subsong(files[name], files[INSTRUMENT_SONG]) for name in SONGS.split()]
    subsongs += [Subsong(files[name], files[name]) for name in OWN_SOUNDS.split()]
    return subsongs


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        files = read_files(source)
        base = BASES[zlib.crc32(files[PROGRAM])]
        module = build_module(
            files[PROGRAM],
            replace(PLAYER, base=base),
            choose_subsongs(files),
            "Little Computer People",
            "Ed Bogas",
        )
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    titles = [read_title(files[name]) for name in SONGS.split()]
    titles += [f"{read_title(files[name])} (own sounds)" for name in OWN_SOUNDS.split()]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(
        target,
        source,
        "littlecomputer",
        titles,
        program=PROGRAM,
        code=range(base, base + PLAYER.blocks[0][1]),
        init=base + PLAYER.init,
        start=base + PLAYER.start,
    )
    print(f"{target}: {len(module)} bytes, {len(titles)} songs")


if __name__ == "__main__":
    main()
