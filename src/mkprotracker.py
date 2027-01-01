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
"""Extract the ProTracker modules of six Amiga games.

usage: mkprotracker.py SOURCE OUT    (Python 3.10 or newer)

SOURCE is the SPS zip of Cattivik (2752), Crown (1090), Detroit (1861, or 2215 in
German), K240 (1565), Die Kathedrale (0518) or Nathan Never (2667). OUT is a folder, but
a file for Die Kathedrale, which has a single module.

The licence above covers this script, not the music.
"""

import sys
import zipfile
import zlib
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks, u32
from crunchmania import decrunch
from gameinfo import write_info
from imploder import explode_with_library
from propack import unpack

# The songs' files on the first disk
SONGS = {
    "k240": {"data1.bin": "intro 1", "data2.bin": "intro 2"},
    "kathedrale": {"mod.kathedrale-sound": "kathedrale-sound"},
}
# Crown's disks have no files: the disk, and where on it the module is
CROWN = {
    "intro-musik": (0, 0x4A975),
    "england": (0, 0x5D8E7),
    "viking": (0, 0x704B7),
    "russia": (1, 0x431C5),
    "japan": (1, 0x55B3F),
    "arabia": (1, 0x69721),
}
TITLE_BYTES = 20
CATTIVIK = [f"catti.{song}" for song in (1, 2, 3, 4, 5, "blues", "bonus", "end")]
# Nathan Never's songs for the levels are files, by disk. The rest are in programs.
NEVER_PROGRAMS = {
    "metallica": "nathan-track",
    "masterofpuppets": "never-atmo2",
    "blackdeathavenger": "atmo-level1",
    "vietvodao": "nevertunnel",
    "bequick": "never failure",
    "postatomic": "never-ending",
}
NEVER_LEVELS = {
    2: {
        "music01": "lev1-area1.1",
        "music06": "lev1-area1.1 (2)",  # another song with the same name
        "music02": "lev1-area2",
        "music03": "lev1-area4",
        "music04": "lev1-area5",
        "music05": "lev1-area6",
    },
    1: {
        "music01": "lev2-area1",
        "music02": "lev2-area3",
        "music03": "lev2-area4",
        "music04": "lev2-area5",
    },
}
DETROIT = "mod.intro", "mod.detroit"  # one on each disk
DETROIT_PACKED = b"LZWH"
MODULE_POINTER = 8  # in K240's unpacked files
SAMPLES, SAMPLE_BYTES = 31, 30
ORDER, ORDER_BYTES, TAG = 952, 128, 1080
TAGS = b"M.K.", b"FLT4"  # the second is Startrekker's, for the same format
PATTERNS, PATTERN_BYTES = 1084, 1024


def _unpack_k240(data: bytes) -> bytes:
    unpacked = decrunch(data)
    return unpacked[u32(unpacked, MODULE_POINTER) :]


def _find_modules(source: Path) -> tuple[str, dict[str, bytes]]:
    """Return which game it is, and its modules by song."""
    disks = list(read_disks(source))
    if len(disks) == 2:
        found = {song: disks[disk][at:] for song, (disk, at) in CROWN.items()}
        if all(
            module[:TITLE_BYTES].rstrip(b"\0") == song.encode()
            for song, module in found.items()
        ):
            return "crown", found
    files = dict(adf_tree(disks[0]))
    if DETROIT[0] in files:
        files |= adf_tree(disks[1])
        intro, tunes = (unpack(files[name], DETROIT_PACKED) for name in DETROIT)
        # The game loads the second over the first, which has the rest of it.
        return "detroit", {"intro": intro, "detroit": tunes + intro[len(tunes) :]}
    if CATTIVIK[0] in files:
        files |= adf_tree(disks[1])
        return "cattivik", {name: files[name] for name in CATTIVIK}
    if NEVER_PROGRAMS.keys() <= files.keys():
        return "nathannever", _find_never_modules(disks, files)
    game = next((g for g, songs in SONGS.items() if songs.keys() <= files.keys()), "")
    if not game:
        raise GameError("not a supported game")
    unpacker = _unpack_k240 if game == "k240" else bytes
    return game, {song: unpacker(files[name]) for name, song in SONGS[game].items()}


def _find_never_modules(
    disks: list[bytes], files: dict[str, bytes]
) -> dict[str, bytes]:
    modules = {}
    for name, song in NEVER_PROGRAMS.items():
        image, _ = explode_with_library(files[name], files["explode.library"], 0)
        modules[song] = bytes(image[image.index(b"M.K.") - TAG :])
    for disk, songs in NEVER_LEVELS.items():
        files = dict(adf_tree(disks[disk]))
        modules |= {song: files[name] for name, song in songs.items()}
    return modules


def read_module(module: bytes) -> bytes:
    """Return the module without what follows it."""
    if module[TAG:PATTERNS] not in TAGS:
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
        game, found = _find_modules(source)
        modules = {song: read_module(module) for song, module in found.items()}
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, ValueError) as e:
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
