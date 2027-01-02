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
"""Extract the packed tracker modules of five Amiga games.

usage: mkpackedmods.py SOURCE OUT    (Python 3.10 or newer)

SOURCE is the SPS zip of MegaTraveller 1 (1498), Poker Nights - Teresa Personally
(2911), Ryder Cup - Johnnie Walker (1617), When Two Worlds War (1771, or 1772 for AGA)
or XP8 (0607).

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import powerpacker
import propack
from amigadisk import GameError, adf_tree, read_disks, u32
from amigahunk import load_executable
from gameinfo import write_info
from mkprotracker import read_module

POWERPACKER_TAG, PROPACK_TAG = b"PEPE", b"RNC\1"  # Poker Nights has its own

# In a MED module: where it says where the song and its blocks are; places in the song
MED_SONG, MED_BLOCKS = 8, 16
MED_BLOCK_COUNT, MED_SPEED = 504, 769

RYDER_NOTES = {103: 19, 105: 21, 115: 31, 117: 33}


def u16(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset : offset + 2], "big")


def _unpack_xp8(packed: bytes) -> bytes:
    """Unpack XP8's own format: blocks with bytes, runs of one, and copies."""
    at = u16(packed, 0)
    sizes = struct.unpack_from(f">{at // 2 - 1}H", packed, 2)
    out = bytearray()
    for size in sizes:
        block = iter(packed[at : at + size])
        at += size
        while kind := next(block):
            if kind & 0x80:
                low = next(block)
                distance, count = (kind & 0x7F) << 4 | low >> 4, (low & 15) + 3
                if low & 15 == 15:
                    low = next(block)
                    distance, count = distance << 3 | low >> 5, (low & 31) + 4
                if not 0 < distance <= len(out):
                    raise GameError("damaged data")
                for _ in range(count):  # a copy may run into itself
                    out.append(out[-distance])
            elif kind & 0x40:
                out += bytes(next(block) for _ in range(kind & 0x3F))
            else:
                out += bytes([next(block)]) * kind
    return bytes(out)


def _join_megatraveller(program: bytes) -> bytes:
    """Make one module of its parts, which are in three hunks of the program."""
    count = u32(program, 8)
    sizes = [(u32(program, 20 + 4 * i) & 0x3FFFFFFF) * 4 for i in range(count)]
    starts = [sum(sizes[:i]) for i in range(count + 1)]
    image, pointers = load_executable(program, 0)
    head = image.index(b"MMD0")
    parts = [
        range(head, starts[5]),
        range(starts[4], head),
        range(starts[3], starts[4]),
        range(starts[2], starts[3]),  # the samples
    ]
    places = {old: new for new, old in enumerate(at for part in parts for at in part)}
    module = bytearray(image[at] for part in parts for at in part)
    for at, target in pointers.items():
        if at in places:
            struct.pack_into(">I", module, places[at], places[target])
    struct.pack_into(">I", module, 4, len(module))
    # The game's player ignores the speed of 8, and keeps to 6
    module[u32(module, MED_SONG) + MED_SPEED] = 6
    return bytes(module)


def _unpack_ryder(packed: bytes) -> bytes:
    """Unpack the module, and move four notes to where the game plays them.

    They are out of range. Players bring them back by octaves, but not all by as many.
    """
    module = bytearray(propack.unpack_huffman(packed, PROPACK_TAG))
    song, blocks = u32(module, MED_SONG), u32(module, MED_BLOCKS)
    for at in range(blocks, blocks + 4 * u16(module, song + MED_BLOCK_COUNT), 4):
        block = u32(module, at)
        notes = u16(module, block) * (u16(module, block + 2) + 1)
        for note in range(block + 8, block + 8 + 4 * notes, 4):
            module[note] = RYDER_NOTES.get(module[note], module[note])
    return bytes(module)


@dataclass(frozen=True)
class Song:
    name: str
    file: str
    packed: int  # CRC of the file
    unpack: Callable[[bytes], bytes]


SONGS = {
    "megatraveller1": Song("title", "startup.exe", 0x24B7D1D5, _join_megatraveller),
    "pokernights": Song(
        "for teresa",
        "pok14.fck",
        0x4DC0C280,
        lambda data: read_module(powerpacker.unpack(data, POWERPACKER_TAG)),
    ),
    "rydercup": Song("jingle", "jingle", 0x10917DF0, _unpack_ryder),
    # NoisePacker 3 data, behind a player
    "whentwoworldswar": Song(
        "title", "titlemusic.mus", 0x28B7F682, lambda data: data[0x6BA:]
    ),
    "xp8": Song(
        "title", "cryosp.bid", 0xC023D321, lambda data: read_module(_unpack_xp8(data))
    ),
}


def _read_song(source: Path) -> tuple[str, str, bytes]:
    """Return which game it is, and the name and module of its song."""
    for disk in read_disks(source):
        try:
            files = {name.rpartition("/")[2]: data for name, data in adf_tree(disk)}
        except GameError:
            continue
        for game, song in SONGS.items():
            data = files.get(song.file, b"")
            if data and zlib.crc32(data) == song.packed:
                return game, song.name, song.unpack(data)
    raise GameError("not a supported game")


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        game, name, module = _read_song(source)
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, ValueError, struct.error, StopIteration) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    print(f"{target}: {len(module)} bytes, CRC {zlib.crc32(module):08x}")
    write_info(target, source, game, {name: module})


if __name__ == "__main__":
    main()
