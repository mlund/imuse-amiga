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
"""Extract the OctaMED modules of three Amiga games.

usage: mkoctamed.py SOURCE OUTDIR    (Python 3.10 or newer)

SOURCE is the SPS zip of a game in the README's list.

The licence above covers this script, not the music.
"""

import re
import struct
import sys
import zipfile
import zlib
from collections.abc import Iterator
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks, u32
from gameinfo import write_info

# By game: a file to know it by, and how many modules it has
GAMES = {
    "jonathan": ("3magie0", 43),
    "simlife": ("killer penguin", 8),
    "solitaire": ("solmusic", 6),
}
# SimLife keeps its modules in a file of resources, which it names by release
RESOURCES = re.compile(r"res\d")
MODULE, HEADER_BYTES = re.compile(rb"MMD[01]"), 52


def _files(source: Path) -> Iterator[tuple[str, bytes]]:
    for disk in read_disks(source):
        try:
            yield from list(adf_tree(disk))
        except GameError:  # SimLife has disks in another format, without music
            continue


def _modules(name: str, data: bytes) -> Iterator[tuple[str, bytes]]:
    """Yield the modules in a file, which has them from its start or as resources."""
    if not RESOURCES.fullmatch(name):
        if MODULE.match(data):
            yield name, _cut(data, 0)
        return
    starts = [m.start() for m in MODULE.finditer(data)]
    for i, start in enumerate(starts, 1):
        yield f"simlife {i}", _cut(data, start)


def _cut(data: bytes, start: int) -> bytes:
    size = u32(data, start + 4)
    if not HEADER_BYTES < size <= len(data) - start:
        raise GameError("a module is cut short")
    return data[start : start + size]


def _find_game(files: dict[str, bytes], modules: int) -> str:
    for game, (mark, count) in GAMES.items():
        if mark in files and modules == count:
            return game
    raise GameError("not a supported game")


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        files = dict(_files(source))
        modules = {
            song: module
            for name, data in files.items()
            for song, module in _modules(name, data)
        }
        game = _find_game(files, len(modules))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.mkdir(parents=True, exist_ok=True)
    for song, module in modules.items():
        path = target / f"{song}.{module[:4].decode().lower()}"
        path.write_bytes(module)
        print(f"{path}: {len(module)} bytes")
    write_info(target, source, game, modules)


if __name__ == "__main__":
    main()
