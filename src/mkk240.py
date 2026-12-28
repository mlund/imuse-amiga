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
"""Extract the intro music of K240 for the Amiga as ProTracker modules.

usage: mkk240.py SOURCE OUTDIR    (Python 3.10 or newer)

SOURCE is the SPS zip (1565). The game itself has no music, only effects.
"""

import sys
import zipfile
import zlib
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks, u32
from crunchmania import decrunch
from gameinfo import write_info

SONGS = {"data1.bin": "intro 1", "data2.bin": "intro 2"}  # files on the first disk
MODULE_POINTER = 8  # in the unpacked file
SAMPLES, SAMPLE_BYTES = 31, 30
ORDER, ORDER_BYTES, TAG = 952, 128, 1080
PATTERNS, PATTERN_BYTES = 1084, 1024


def _read_module(data: bytes) -> bytes:
    """Return the module in an unpacked file, without what follows it."""
    module = data[u32(data, MODULE_POINTER) :]
    if module[TAG:PATTERNS] != b"M.K.":
        raise GameError("no ProTracker module where it should be")
    size = PATTERNS + PATTERN_BYTES * (max(module[ORDER : ORDER + ORDER_BYTES]) + 1)
    for i in range(SAMPLES):
        at = 42 + SAMPLE_BYTES * i
        size += 2 * int.from_bytes(module[at : at + 2], "big")
    if len(module) < size:
        raise GameError("the module is cut short")
    return module[:size]


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        files = dict(adf_tree(next(read_disks(source))))
        modules = {
            song: _read_module(decrunch(files[name])) for name, song in SONGS.items()
        }
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError) as e:
        sys.exit(f"{source}: not K240, or damaged ({e!r})")
    target.mkdir(parents=True, exist_ok=True)
    for song, module in modules.items():
        path = target / f"{song}.mod"
        path.write_bytes(module)
        print(f"{path}: {len(module)} bytes")
    write_info(target, "k240", modules)


if __name__ == "__main__":
    main()
