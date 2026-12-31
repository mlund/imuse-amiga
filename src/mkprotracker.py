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
"""Extract the ProTracker modules of K240 and Die Kathedrale for the Amiga.

usage: mkprotracker.py SOURCE OUT    (Python 3.10 or newer)

SOURCE is the SPS zip (1565 or 0518). OUT is a folder for K240, and a file for
Die Kathedrale, which has a single module.

The licence above covers this script, not the music.
"""

import sys
import zipfile
import zlib
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks, u32
from crunchmania import decrunch
from gameinfo import write_info

# The songs' files on the first disk
SONGS = {
    "k240": {"data1.bin": "intro 1", "data2.bin": "intro 2"},
    "kathedrale": {"mod.kathedrale-sound": "kathedrale-sound"},
}
MODULE_POINTER = 8  # in K240's unpacked files
SAMPLES, SAMPLE_BYTES = 31, 30
ORDER, ORDER_BYTES, TAG = 952, 128, 1080
PATTERNS, PATTERN_BYTES = 1084, 1024


def _unpack_k240(data: bytes) -> bytes:
    unpacked = decrunch(data)
    return unpacked[u32(unpacked, MODULE_POINTER) :]


def _read_module(module: bytes) -> bytes:
    """Return the module without what follows it."""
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
        game = next(
            (g for g, songs in SONGS.items() if songs.keys() <= files.keys()), ""
        )
        if not game:
            raise GameError("not a supported game")
        unpack = _unpack_k240 if game == "k240" else bytes
        modules = {
            song: _read_module(unpack(files[name]))
            for name, song in SONGS[game].items()
        }
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    if len(modules) == 1:
        target.parent.mkdir(parents=True, exist_ok=True)
        paths = [target]
    else:
        target.mkdir(parents=True, exist_ok=True)
        paths = [target / f"{song}.mod" for song in modules]
    for path, module in zip(paths, modules.values(), strict=True):
        path.write_bytes(module)
        print(f"{path}: {len(module)} bytes")
    write_info(target, source, game, modules)


if __name__ == "__main__":
    main()
