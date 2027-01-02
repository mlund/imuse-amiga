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
"""Extract the music of Donk! - The Samurai Duck! as tracker modules.

usage: mkdonk.py SOURCE OUTDIR    (Python 3.10 or newer)

SOURCE is the SPS zip (0647). OUTDIR gets ProTracker modules.

The disks are in the PDOS format, and have no directory that the scripts can read: the
program has the place of each song. All but the title's are packed.

The licence above covers this script, not the music.
"""

import sys
import zipfile
import zlib
from pathlib import Path

from amigadisk import GameError, read_images
from gameinfo import write_info
from lazpack import unpack
from pdos import read_disk

TITLE_SIZE = 93774  # the one that isn't packed
# Name: disk, start, size on the disk and CRC of the module
SONGS = {
    "title": (1, 0x22060, 93774, 0x25F7AED7),
    "level 1": (2, 0x6BA00, 19058, 0x2823D889),
    "level 2": (2, 0x70600, 23024, 0x6A08433F),
    "level 3": (2, 0x76000, 18448, 0x8013B5B7),
    "level 4": (3, 0x5DE00, 22718, 0x66EEA01D),
    "level 5": (3, 0x63800, 26745, 0x90437CDB),
    "level 6": (3, 0x6A200, 22890, 0xE06C920E),
    "level 7": (3, 0x6FC00, 25529, 0xEDEA232C),
    "other 1": (2, 0x60C00, 29614, 0x36605713),
    "other 2": (2, 0x68000, 14438, 0xD834F8E4),
    "emergency": (2, 0x59600, 17108, 0x27B54CB2),
    "map": (2, 0x5DA00, 12738, 0x761050E9),
    "hurry up": (3, 0xB0E00, 17770, 0x5F537483),
}


def read_songs(source: Path) -> dict[str, bytes]:
    disks = [read_disk(ipf) for ipf in read_images(source)]
    songs = {}
    for name, (disk, start, size, crc) in SONGS.items():
        data = disks[disk - 1][start : start + size]
        song = data if size == TITLE_SIZE else unpack(data)
        if zlib.crc32(song) != crc:
            raise GameError("not a supported release")
        songs[name] = song
    return songs


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        songs = read_songs(source)
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, ValueError) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.mkdir(parents=True, exist_ok=True)
    for name, song in songs.items():
        (target / f"{name}.mod").write_bytes(song)
    write_info(target, source, "donk", songs)
    print(f"{target}: {len(songs)} songs")


if __name__ == "__main__":
    main()
