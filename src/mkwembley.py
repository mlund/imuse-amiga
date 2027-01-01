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
"""Extract the music of Wembley International Soccer for the Amiga.

usage: mkwembley.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (1704). OUTFILE is a module that UADE plays. By convention its
name starts with P41A.

It is a tracker module, packed by The Player 4.1. The game keeps it in one file with its
sound effects and the code for both, so it needs no more than cutting out.

The licence above covers this script, not the music.
"""

import sys
import zipfile
import zlib
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks
from gameinfo import write_info

MUSIC = "music.bin"
CONTENTS = 0x78C9135B  # its CRC
MODULE_START = 0x2B32  # to the end


def read_music(source: Path) -> bytes:
    for disk in read_disks(source):
        music = dict(adf_tree(disk)).get(MUSIC, b"")
        if zlib.crc32(music) == CONTENTS:
            return music
    raise GameError("not a supported release")


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        module = read_music(source)[MODULE_START:]
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, source, "wembley", ["theme"])
    print(f"{target}: {len(module)} bytes, 1 song")


if __name__ == "__main__":
    main()
