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
"""Extract the packed tracker modules of eight Amiga games.

usage: mkpackedmods.py SOURCE OUT    (Python 3.10 or newer)

SOURCE is the SPS zip of Final Command (2668), MegaTraveller 1 (1498), Ooze - Als die
Geister Muerbe Wurden (1255), Poker Nights - Teresa Personally (2911), Ryder Cup -
Johnnie Walker (1617), Tilt (1745), When Two Worlds War (1771, or 1772 for AGA) or XP8
(0607).
OUT is a module, and for Tilt, which has two, a folder.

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

FINAL_COMMAND_SIZES = 64  # bytes, with how long each sample is
FINAL_COMMAND_STEPS = (-34, -21, -13, -8, -5, -3, -2, -1, 0, 1, 2, 3, 5, 8, 13, 21)

# Bits up to the first 0, bits that follow, and the first difference they stand for
OOZE_CODES = ((1, 2, 0), (2, 3, 4), (3, 5, 12), (4, 6, 44))
OOZE_LONG = 108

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


def _unpack_final_command(patterns: bytes, samples: bytes) -> bytes:
    """Undo the runs in the one file, and the steps of four bits in the other."""
    size, source = u32(patterns, 0), iter(patterns[4:])
    out = bytearray()
    while len(out) < size:
        if (count := next(source)) < 0x80:
            out += bytes(next(source) for _ in range(count))
        else:
            out += bytes([next(source)]) * (0x100 - count)
    value = samples[FINAL_COMMAND_SIZES]
    out.append(value)
    for byte in samples[FINAL_COMMAND_SIZES + 1 :]:
        for step in (byte >> 4, byte & 15):
            value = value + FINAL_COMMAND_STEPS[step] & 0xFF
            out.append(value)
    return bytes(out)


def _unpack_tilt(data: bytes) -> bytes:
    """Undo a mask and a rotation, which both count down to the end of the file."""
    out = bytearray()
    for left, byte in zip(range(len(data), 0, -1), data, strict=True):
        plain, turn = byte ^ left & 0xFF, left & 7
        out.append((plain << turn | plain >> 8 - turn) & 0xFF)
    return bytes(out)


def _unpack_ooze(packed: bytes) -> bytes:
    """Unpack Ooze's own format: how much each byte differs, from the last to the first.

    Common differences have short codes. They go away from 0 if they are positive.
    """
    end, size = u32(packed, 0) & 0xFFFFFF, u32(packed, 4)
    differences = packed[end - 256 : end]
    at = end - 256 - 2
    out = bytearray((packed[at + 1], packed[at]))
    bits = have = 0
    while len(out) < size:
        while have < 32 and at > 8:  # the longest code has 21
            at -= 2
            bits |= u16(packed, at) << have
            have += 16
        code, used = OOZE_LONG + (bits >> 4 & 0x7F), 11
        for prefix, width, first in OOZE_CODES:
            if not bits >> prefix - 1 & 1:
                code = first + (bits >> prefix & (1 << width) - 1)
                used = prefix + width
                break
        if code == OOZE_LONG + 0x7E:  # the difference itself follows
            difference, used = bits >> 11 & 0x3FF, 21
        else:
            if code == OOZE_LONG + 0x7F:
                code, used = 0xE0 + (bits >> 11 & 0x1F), 16
            difference = differences[code]
        bits >>= used
        have -= used
        last = out[-1]
        out.append((last + (difference if last & 0x80 else -difference)) & 0xFF)
    return bytes(reversed(out))


@dataclass(frozen=True)
class Song:
    name: str
    files: dict[str, int]  # name and CRC
    unpack: Callable[..., bytes]


SONGS = {
    "finalcommand": [
        Song(
            "title",
            {"pattern.comp": 0x2A1F7144, "samples.comp": 0x3F7B92EA},
            lambda *data: read_module(_unpack_final_command(*data)),
        )
    ],
    "megatraveller1": [Song("title", {"startup.exe": 0x24B7D1D5}, _join_megatraveller)],
    "ooze": [Song("intro", {"sound": 0xD806C825}, _unpack_ooze)],
    "pokernights": [
        Song(
            "for teresa",
            {"pok14.fck": 0x4DC0C280},
            lambda data: read_module(powerpacker.unpack(data, POWERPACKER_TAG)),
        )
    ],
    "rydercup": [Song("jingle", {"jingle": 0x10917DF0}, _unpack_ryder)],
    "tilt": [
        Song(
            "rollnoise",
            {"001": 0x79033060},
            lambda data: read_module(_unpack_tilt(data)),
        ),
        Song(
            "tilt2", {"002": 0xA9AD3DFF}, lambda data: read_module(_unpack_tilt(data))
        ),
    ],
    # NoisePacker 3 data, behind a player
    "whentwoworldswar": [
        Song("title", {"titlemusic.mus": 0x28B7F682}, lambda data: data[0x6BA:])
    ],
    "xp8": [
        Song(
            "title",
            {"cryosp.bid": 0xC023D321},
            lambda data: read_module(_unpack_xp8(data)),
        )
    ],
}


def _read_songs(source: Path) -> tuple[str, dict[str, bytes]]:
    """Return which game it is, and its songs."""
    for disk in read_disks(source):
        try:  # Tilt has files of the same name in two folders
            files = {(name, zlib.crc32(data)): data for name, data in adf_tree(disk)}
        except GameError:
            continue
        for game, songs in SONGS.items():
            if all(song.files.items() <= files.keys() for song in songs):
                return game, {
                    song.name: song.unpack(
                        *(files[file] for file in song.files.items())
                    )
                    for song in songs
                }
    raise GameError("not a supported game")


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        game, songs = _read_songs(source)
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, ValueError, struct.error, StopIteration) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    (target if len(songs) > 1 else target.parent).mkdir(parents=True, exist_ok=True)
    for name, song in songs.items():
        path = target / f"{name}.mod" if len(songs) > 1 else target
        path.write_bytes(song)
        print(f"{path}: {len(song)} bytes, CRC {zlib.crc32(song):08x}")
    write_info(target, source, game, songs)


if __name__ == "__main__":
    main()
