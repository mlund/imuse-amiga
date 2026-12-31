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
"""Rip the music of First Person Pinball for the Amiga.

usage: mkpinball.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (0418). OUTFILE gets all songs, and its name should end in
.dw so that players know it.

The game keeps its music and David Whittaker's player together in a file of its own,
which is just what UADE and EaglePlayer want, so it is copied as it is.

The licence above covers this script, not the music.
"""

import sys
import zipfile
import zlib
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks
from gameinfo import write_info

MODULE = "rrpbcode"
SIZE = 97842


def read_module(source: Path) -> bytes:
    """Return the game's music file."""
    for disk in read_disks(source):
        for name, data in adf_tree(disk):
            if name == MODULE:
                # The game loads this much, so anything else is another version.
                if len(data) != SIZE:
                    raise GameError("not a supported release")
                return data
    raise GameError("no music found")


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        module = read_module(source)
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, source, "pinball", [target.name])
    print(f"{target}: 4 songs")


if __name__ == "__main__":
    main()
