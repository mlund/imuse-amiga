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
"""Rip the music of Jack Nicklaus' Unlimited Golf & Course Design for the Amiga.

usage: mkgolf.py SOURCE OUTDIR    (Python 3.10 or newer)

SOURCE is the SPS zip (2007). OUTDIR gets the song as tiny.nicklaus and an Instruments
folder, as UADE and EaglePlayer want them.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks, u32
from gameinfo import write_info
from sonix import Instrument, Rip, used_slots

MUSIC = "gmusic.dat"  # the course designer's dmusic.dat has the same song


def read_parts(data: bytes) -> list[bytes]:
    """Split the file by its table: offsets, then sizes, all little-endian."""
    table = struct.unpack_from(f"<{int.from_bytes(data[:2], 'little') // 2}H", data)
    half = len(table) // 2
    parts = [
        data[start : start + size]
        for start, size in zip(table[:half], table[half:], strict=True)
        if size
    ]
    if sum(map(len, parts)) + 2 * len(table) != len(data):
        raise GameError("not a supported release")
    return parts


def rip(data: bytes) -> dict[str, bytes]:
    """Return the files of the finished rip by path."""
    # Each instrument is followed by its sample, a stub if it is synthetic.
    score, *sounds = read_parts(data)
    instruments = {}
    for slot in used_slots(score):
        number = u32(score, slot) - 1
        instrument, sample = sounds[2 * number : 2 * number + 2]
        instruments[slot] = Instrument(number, instrument, number, sample)
    out = Rip()
    out.add("nicklaus", score, instruments)
    return out.files


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        disk_files = {
            name: data for adf in read_disks(source) for name, data in adf_tree(adf)
        }
        files = rip(disk_files[MUSIC])
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    (target / "Instruments").mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (target / name).write_bytes(data)
    write_info(target, source, "nicklaus", ["tiny.nicklaus"])
    print(f"{target}: 1 song, {len(files) - 1} instrument files")


if __name__ == "__main__":
    main()
