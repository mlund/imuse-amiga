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
"""Convert the Soundtracker songs of three games to ProTracker modules.

usage: mksoundtracker.py SOURCE OUT    (Python 3.10 or newer)

SOURCE is the SPS zip of Championship Cricket (1632), ProSoccer 2190 (1563) or Sixiang
(2757). OUT is a module, or a folder for Championship Cricket, which has two songs.

Soundtracker came before ProTracker and counts where a sample repeats in bytes, not
words, so that players are often wrong about its songs. Each game also stores its song
in its own way.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

from amigadisk import GameError, adf_tree, read_disks
from gameinfo import write_info

TITLE_BYTES = 20
INSTRUMENT = struct.Struct(">22sHHHH")  # name, length, volume, loop start and length
OLD_INSTRUMENTS, INSTRUMENTS = 15, 31
ORDERS = TITLE_BYTES + OLD_INSTRUMENTS * INSTRUMENT.size  # count, a tempo, 128 patterns
OLD_PATTERNS = ORDERS + 130
ORDER_LIST = 128
PATTERN = 1024
NO_RESTART = 127
ORDERS_AT = TITLE_BYTES + INSTRUMENTS * INSTRUMENT.size + 2  # in our modules
PATTERNS = ORDERS_AT + ORDER_LIST + 4
NO_LOOP = 1
NOTE = 4
VOLUME = 0xC  # the same in both; no other command is used
TEMPO = 0xF

CRICKET_SONGS = "cricket1", "fanfare"
# The game counts to 10,300 between ticks, which takes an A500 this long. In ProTracker
# 125 is the usual speed
CRICKET_TEMPO = 130
SIXIANG_SONG = 0x1E77C  # in the program

# ProSoccer: 15 instruments, the number of positions, 100 positions, the patterns
SOCCER_INSTRUMENT = struct.Struct(
    ">IHHIHH"
)  # start, length, volume, loop, its length, ?
SOCCER_NO_LOOP = 2
SOCCER_COUNT = 240
SOCCER_ORDERS = 244
SOCCER_PATTERNS = 444


class Instrument(NamedTuple):
    """An instrument, with lengths in words."""

    name: bytes
    volume: int
    loop: int
    loop_length: int
    sample: bytes


def _build_module(
    title: str, instruments: list[Instrument], orders: list[int], patterns: bytes
) -> bytes:
    """Put the parts together as ProTracker has them."""
    patterns = patterns[: (max(orders) + 1) * PATTERN]
    if len(patterns) != (max(orders) + 1) * PATTERN:
        raise GameError("the song is cut short")
    if any(
        patterns[i + 2] & 0x0F not in (0, VOLUME) for i in range(0, len(patterns), NOTE)
    ):
        raise GameError("unexpected command")
    headers = [
        INSTRUMENT.pack(x.name, len(x.sample) // 2, x.volume, x.loop, x.loop_length)
        for x in instruments
    ]
    headers += [INSTRUMENT.pack(b"", 0, 0, 0, NO_LOOP)] * (INSTRUMENTS - len(headers))
    return b"".join(
        [
            title.encode("ascii").ljust(TITLE_BYTES, b"\0"),
            *headers,
            bytes([len(orders), NO_RESTART]),
            bytes(orders).ljust(ORDER_LIST, b"\0"),
            b"M.K.",
            patterns,
            *(x.sample for x in instruments),
        ]
    )


def _convert(
    title: str, song: bytes, find_sample: Callable[[bytes, int], bytes]
) -> bytes:
    """Convert a song in Soundtracker's own layout."""
    instruments = []
    for number in range(OLD_INSTRUMENTS):
        name, length, volume, loop, loop_length = INSTRUMENT.unpack_from(
            song, TITLE_BYTES + number * INSTRUMENT.size
        )
        name = name.split(b"\0")[0]
        sample = find_sample(name, 2 * length) if name else b""
        if loop:  # the player plays nothing but the loop
            sample = sample[loop : loop + 2 * loop_length]
        loop_length = max(loop_length, NO_LOOP)
        instruments.append(Instrument(name, volume, 0, loop_length, sample))
    orders = list(song[ORDERS + 2 : ORDERS + 2 + song[ORDERS]])
    return _build_module(title, instruments, orders, song[OLD_PATTERNS:])


def _convert_cricket(files: dict[str, bytes]) -> dict[str, bytes]:
    """The samples are files of their own."""

    def find_sample(name: bytes, size: int) -> bytes:
        # The sizes in the songs are right only for these
        return files[name.decode("ascii")][:size].ljust(size, b"\0")

    modules = {}
    for name in CRICKET_SONGS:
        module = bytearray(_convert(name, files[name], find_sample))
        if module[PATTERNS + 2] & 0x0F or module[ORDERS_AT]:
            raise GameError("the song has another start than expected")
        module[PATTERNS + 2] |= TEMPO
        module[PATTERNS + 3] = CRICKET_TEMPO
        modules[name] = bytes(module)
    return modules


def _convert_sixiang(files: dict[str, bytes]) -> dict[str, bytes]:
    song = files["program"][SIXIANG_SONG:]
    count = max(song[ORDERS + 2 : ORDERS + 2 + ORDER_LIST]) + 1
    at = OLD_PATTERNS + count * PATTERN

    def find_sample(_: bytes, size: int) -> bytes:
        nonlocal at
        at += size
        return song[at - size : at]

    return {"sixiang": _convert("sixiang", song, find_sample)}


def _convert_prosoccer(files: dict[str, bytes]) -> dict[str, bytes]:
    song = files["prosoccer.blk"]
    (count,) = struct.unpack_from(">I", song, SOCCER_COUNT)
    orders = [
        x // PATTERN for x in struct.unpack_from(f">{count}H", song, SOCCER_ORDERS)
    ]
    at = SOCCER_PATTERNS + (max(orders) + 1) * PATTERN
    instruments = []
    for number in range(OLD_INSTRUMENTS):
        start, length, volume, _, loop_length, _ = SOCCER_INSTRUMENT.unpack_from(
            song, number * SOCCER_INSTRUMENT.size
        )
        if not start:
            continue
        if loop_length != SOCCER_NO_LOOP:
            raise GameError("unexpected loop")
        instruments.append(
            Instrument(b"", volume, 0, NO_LOOP, song[at : at + 2 * length])
        )
        at += 2 * length
    if at != len(song):
        raise GameError("the song has another size than expected")
    return {
        "prosoccer": _build_module(
            "prosoccer", instruments, orders, song[SOCCER_PATTERNS:]
        )
    }


class Game(NamedTuple):
    key: str  # in games.json
    file: str  # that tells the game
    contents: int  # its CRC
    convert: Callable[[dict[str, bytes]], dict[str, bytes]]


GAMES = [
    Game("championshipcricket", "cricket1", 0x84C05EAE, _convert_cricket),
    Game("prosoccer2190", "prosoccer.blk", 0x3493B907, _convert_prosoccer),
    Game("sixiang", "program", 0x77683F0A, _convert_sixiang),
]


def main() -> None:
    """Write the module or modules."""
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        files = {
            name: data for disk in read_disks(source) for name, data in adf_tree(disk)
        }
        game = next(
            (x for x in GAMES if zlib.crc32(files.get(x.file, b"")) == x.contents), None
        )
        if not game:
            raise GameError("this is none of the three games")
        modules = game.convert(files)
        if len(modules) == 1:
            target.write_bytes(*modules.values())
        else:
            target.mkdir(parents=True, exist_ok=True)
            for name, module in modules.items():
                (target / f"{name}.mod").write_bytes(module)
        write_info(target, source, game.key, modules)
    except (GameError, KeyError, OSError, zipfile.BadZipFile) as e:
        sys.exit(f"{source}: {e}")
    print(f"{target}: {len(modules)} songs")


if __name__ == "__main__":
    main()
