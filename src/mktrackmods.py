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
"""Extract the ProTracker and Soundtracker modules of eleven more Amiga games.

usage: mktrackmods.py SOURCE OUT    (Python 3.10 or newer)

SOURCE is the SPS zip of DarkSpyre (0111), Eishockey Manager (2062, or 0472), Euro
Soccer (2905), European Soccer Challenge (2906), Gulp! (2632), Helicopter Mission
(0491), Hopp oder Top (2686), Lords of the Realm (1566), Snapperazzi (2534), Star Trash
(0695) or Trained Assassin (2792).
OUT is a file, but a folder for the five that have more than one song.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import bytekiller
import imploder
import packice
import powerpacker
import propack
from amigadisk import (
    GameError,
    adf_tree,
    ipf_blocks,
    join_odd_even,
    read_disks,
    read_images,
    u32,
)
from gameinfo import write_info
from mkprotracker import read_module


def _join_longs(data: bytes) -> bytes:
    """Undo a split of each long by itself into its odd bits, then its even bits."""
    return b"".join(join_odd_even(data[i : i + 4]) for i in range(0, len(data), 4))


def _is_sum_right(block: bytes, data: bytes) -> bool:
    total = sum(word for (word,) in struct.iter_unpack(">I", data))
    return total & 0xFFFFFFFF == u32(_join_longs(block[:12]), 8)


def _is_xor_right(block: bytes, _: bytes) -> bool:
    xor = 0
    for (word,) in struct.iter_unpack(">H", block[6:]):  # the first is the checksum
        xor ^= word
    return not xor


@dataclass(frozen=True)
class Layout:
    """How a game's first disk is laid out. It isn't AmigaDOS's way."""

    block: int  # bytes
    data: slice
    join: Callable[[bytes], bytes]
    module: int  # where it is, once the blocks are joined
    size: int
    contents: int  # CRC of the module
    sides: tuple[slice, ...] = (slice(None),)  # tracks to join, one after the other
    is_right: Callable[[bytes, bytes], bool] | None = None  # None: no known checksum
    packed: int | None = None  # where the ByteKiller data with the module is


ODD, EVEN = slice(1, None, 2), slice(0, None, 2)
LAYOUTS = {
    "darkspyre": Layout(
        5128,
        slice(8, None),
        join_odd_even,
        0x145F8,
        35366,
        0xAB040A1C,
        (ODD,),
        _is_xor_right,
    ),
    "trainedassassin": Layout(
        6088,
        slice(8, None),
        join_odd_even,
        0x29900,
        56588,
        0x49EC7D0E,
        is_right=_is_xor_right,
    ),
    "europeansoccer": Layout(
        6156,
        slice(12, None),
        _join_longs,
        0x2CDA,
        76178,
        0x19E91D3C,
        is_right=_is_sum_right,
    ),
    "startrash": Layout(
        5892, slice(2, 5886), _join_longs, 0x40A4C, 76316, 0x06CB7031, (EVEN, ODD)
    ),
    "eurosoccer": Layout(
        540, slice(28, None), join_odd_even, 0x137A, 141862, 0xD9D842DF, packed=0xBCE00
    ),
}

# Where the modules are in a file, once it is unpacked
FILES = {
    "helicoptermission": {
        "title.mod": ("title", 0),
        "hiscore.mod": ("highscore", 0),
        "misscomp.mod": ("mission complete", 0),
    },
    "snapperazzi": {
        "level_1.mod": ("page3", 0),
        "level_2.mod": ("rockstar", 0),
        "level_3.mod": ("spooks", 0),
        "level_4.mod": ("alien", 0),
        "level_5.mod": ("royal", 0),
        "level_6.mod": ("fairy", 0),
        "level_7.mod": ("mental", 0),
        "subgame.mod": ("sub", 0),
    },
    "eishockeymanager": {"229": ("ice", 0)},
    "lordsoftherealm": {"mod.title": ("title", 0), "mod.lords": ("lords", 0)},
    "hoppodertop": {
        "a": ("h.o.t title new", 60228),
        "g": ("h.o.t. 3xmusic iii", 137086),
    },
}
# Gulp!'s songs have their patterns in one file, NAME.pat, and samples in another
GULP = {
    "lab": "laboratory",
    "sea": "sea",
    "toy": "toys",
    "aln": "alien",
    "spc": "space",
    "suces": "success",
}
GULP_TAG = b"PAC\1"  # its ProPack files
RENAMED_TAG = b"DXS9"  # Hopp oder Top's PowerPacker files
PROPACK_TAG = b"RNC\2"  # which Lords of the Realm leaves out

# Lords of the Realm has 20 pieces in one module, each from a position of its own
PIECE_POSITIONS = 5
SONG_LENGTH, PATTERNS, PATTERN_SIZE = 950, 1084, 1024
JUMP = 0xB


def _unpack(data: bytes) -> bytes:
    if data[:4] == packice.LATER:
        return packice.unpack(data)
    if data[:4] == GULP_TAG:
        return propack.unpack_huffman(data, GULP_TAG)
    if data[:4] == RENAMED_TAG:
        return powerpacker.unpack(data, RENAMED_TAG)
    if u32(data, 4) + propack.HEADER_BYTES - len(PROPACK_TAG) == len(data):
        return propack.unpack(PROPACK_TAG + data, PROPACK_TAG)
    return imploder.unpack(data)


def _read_tracks(image: bytes) -> tuple[str, bytes] | None:
    """Return which game it is, and its module."""
    blocks = list(ipf_blocks(image))
    for game, layout in LAYOUTS.items():
        tracks: dict[int, bytes] = {}
        for track, block in blocks:
            if len(block) == layout.block:
                data = layout.join(block[layout.data])
                if layout.is_right and not layout.is_right(block, data):
                    break  # another game's
                tracks[track] = tracks.get(track, b"") + data
        joined = b"".join(
            tracks.get(track, b"")
            for side in layout.sides
            for track in range(168)[side]
        )
        try:
            if layout.packed is not None:
                joined = _unpack_bytekiller(joined[layout.packed :])
        except (GameError, struct.error):
            continue
        module = joined[layout.module :][: layout.size]
        if zlib.crc32(module) == layout.contents:
            return game, module
    return None


def _unpack_bytekiller(data: bytes) -> bytes:
    """Unpack data with its sizes first, where others have them last."""
    size, packed_size, checksum = struct.unpack_from(">3I", data)
    words = data[12 : 12 + packed_size]
    return bytekiller.unpack(words + struct.pack(">2I", checksum, size))


def _split(module: bytes) -> dict[str, bytes]:
    """Return each piece as a module, as a player would only find the first."""
    table = range(SONG_LENGTH + 2, SONG_LENGTH + 130)
    listed = module[table.start : table.stop]
    samples = module[PATTERNS + PATTERN_SIZE * (max(listed) + 1) :]
    pieces = {}
    for start in range(0, module[SONG_LENGTH], PIECE_POSITIONS):
        positions, patterns = [], {}
        for number in listed[start : start + PIECE_POSITIONS]:
            at = PATTERNS + PATTERN_SIZE * number
            pattern = bytearray(module[at : at + PATTERN_SIZE])
            jumps = [at for at in range(2, PATTERN_SIZE, 4) if pattern[at] & 15 == JUMP]
            for at in jumps:
                pattern[at + 1] -= start
            patterns.setdefault(number, pattern)
            positions.append(list(patterns).index(number))
            if jumps:
                break
        head = bytearray(module[:PATTERNS])
        head[SONG_LENGTH] = len(positions)
        head[table.start : table.stop] = bytes(positions).ljust(len(table), b"\0")
        name = f"lords {start // PIECE_POSITIONS + 1:02}"
        pieces[name] = b"".join((head, *patterns.values(), samples))
    return pieces


def _find_modules(source: Path) -> tuple[str, dict[str, bytes]]:
    """Return which game it is, and its modules by song."""
    if found := _read_tracks(next(read_images(source))):
        game, module = found
        return game, {game: module}
    files: dict[str, bytes] = {}
    for disk in read_disks(source):
        files |= adf_tree(disk)
    for game, songs in FILES.items():
        if songs.keys() <= files.keys():
            modules = {
                song: _unpack(files[name])[at:] for name, (song, at) in songs.items()
            }
            if game == "lordsoftherealm":
                modules |= _split(modules.pop("lords"))
            return game, modules
    if "suces.pat" in files:
        return "gulp", {
            song: _unpack(files[f"{name}.pat"]) + _unpack(files[f"{name}.sam"])
            for name, song in GULP.items()
        }
    raise GameError("not a supported game")


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        game, found = _find_modules(source)
        modules = {
            song: module if game in LAYOUTS else read_module(module)
            for song, module in found.items()
        }
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    if len(modules) == 1:
        target.parent.mkdir(parents=True, exist_ok=True)
        paths = [target]
    else:
        target.mkdir(parents=True, exist_ok=True)
        paths = [target / f"{song}.mod" for song in modules]
    for path, module in zip(paths, modules.values(), strict=True):
        path.write_bytes(module)
        print(f"{path}: {len(module)} bytes, CRC {zlib.crc32(module):08x}")
    write_info(target, source, game, modules)


if __name__ == "__main__":
    main()
