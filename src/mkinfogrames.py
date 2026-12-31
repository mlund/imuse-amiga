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
"""Rip Infogrames' own music format from Amiga games.

usage: mkinfogrames.py SOURCE OUTDIR    (Python 3.10 or newer)

SOURCE is the SPS zip of Action Service (1949 or 1950). OUTDIR gets each song as a .dum
file, with its instruments in an .ins file of the same name, as UADE wants them.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks
from gameinfo import write_info

# By game: the songs' names here, and their files
SONGS = {"actionservice": {"action service": ("sa.hip", "sa.ins")}}

FILE_HEADER, PASSES = 16, 15
BLOCK_HEADER = 6  # size and method, which the game leaves in front of the data
RUNS, CODES = 1, 2


def unpack(data: bytes) -> bytes:
    """Undo the game's packing, which is up to a few methods on top of each other."""
    packed, size = struct.unpack_from("<2I", data)
    if packed != len(data):
        raise GameError("a packed file has the wrong size")
    block = data[FILE_HEADER:]
    for _ in range(data[PASSES]):
        unpacked = int.from_bytes(block[:4], "little")
        if block[4] == RUNS:
            block = _expand_runs(block, unpacked)
        elif block[4] == CODES:
            block = _expand_codes(block, unpacked)
        else:
            raise GameError(f"unknown packing method {block[4]}")
    if len(block) != size:
        raise GameError("a file unpacks to the wrong size")
    return block


def _expand_runs(block: bytes, size: int) -> bytes:
    mark, at, out = block[5], BLOCK_HEADER, bytearray()
    while len(out) < size:
        if block[at] == mark:
            out += block[at + 2 : at + 3] * block[at + 1]
            at += 3
        else:
            out.append(block[at])
            at += 1
    return bytes(out)


def _expand_codes(block: bytes, size: int) -> bytes:
    """Expand codes of 2 bits (0x), 5 bits (10xxx) and 10 bits (11, then the byte)."""
    short, medium = block[6:8], block[8:16]
    stream = "".join(f"{byte:08b}" for byte in block[16:])
    at, out = 0, bytearray()
    while len(out) < size:
        if stream[at] == "0":
            out.append(short[int(stream[at + 1])])
            at += 2
        elif stream[at + 1] == "0":
            out.append(medium[int(stream[at + 2 : at + 5], 2)])
            at += 5
        else:
            out.append(int(stream[at + 2 : at + 10], 2))
            at += 10
    return bytes(out)


def _find_game(files: dict[str, bytes]) -> str:
    for game, songs in SONGS.items():
        if all(name in files for names in songs.values() for name in names):
            return game
    raise GameError("not a supported game")


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        files = {
            name: data for adf in read_disks(source) for name, data in adf_tree(adf)
        }
        game = _find_game(files)
        out = {}
        for song, (score, instruments) in SONGS[game].items():
            out[f"{song}.dum"] = unpack(files[score])[BLOCK_HEADER:]
            out[f"{song}.ins"] = files[instruments]
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.mkdir(parents=True, exist_ok=True)
    for name, data in out.items():
        (target / name).write_bytes(data)
        print(f"{target / name}: {len(data)} bytes")
    write_info(target, game, [name for name in out if name.endswith(".dum")])


if __name__ == "__main__":
    main()
