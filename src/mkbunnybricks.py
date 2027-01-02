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
"""Extract the music of Bunny Bricks as ProTracker modules.

usage: mkbunnybricks.py SOURCE OUT    (Python 3.10 or newer)

SOURCE is the SPS zip (0211). OUT is a folder.

The game's files are scripts with data behind them. A song comes without its list of
instruments: the script says which sample each one gets. The tunes for the levels have
no samples at all, and use those of the jingles that come before a level.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path

import silmarils
from amigadisk import GameError, adf_tree, read_disks, u32
from gameinfo import write_info
from mkprotracker import read_module

SONG, SAMPLE = 4, 2  # kinds of parts in a file
SONG_HEADER, SAMPLE_HEADER = 6, 16
POSITIONS, TAG, PATTERN_BYTES = 128, b"M.K.", 1024
INSTRUMENTS, LOUDEST = 31, 64


@dataclass(frozen=True)
class File:
    contents: int  # CRC, unpacked
    parts: int  # place of the list of its parts
    songs: tuple[tuple[str, int], ...]  # name and part
    samples: dict[int, int]  # the part for each instrument


JINGLES = "bobuw.co"
FILES = {
    "bobu.co": File(
        0xF789F963,
        0x114,
        (("bobu", 0),),
        {i: i for i in range(1, 11)} | {i: i - 1 for i in range(12, 16)},
    ),
    "bobua0.co": File(0xD517CD92, 0x90, (("bobua0", 0),), {}),
    "bobua1.co": File(0x29A817FA, 0x90, (("bobua1", 0),), {}),
    "bobua2.co": File(0x15EEDABA, 0x90, (("bobua2", 0),), {}),  # bobua3 has the same
    "bobua4.co": File(0x16A2C065, 0x90, (("bobua4", 0),), {}),
    "bobue.co": File(
        0x2E9FB025,
        0xDE,
        (("bobue", 0),),
        {i: i for i in range(1, 9)} | {i: i - 2 for i in range(11, 16)},
    ),
    JINGLES: File(
        0xDA3657C8,
        0xFA,
        (("bobuw 1", 0), ("bobuw 2", 1)),
        {i: i + 1 for i in range(1, 11)},
    ),
}


def _read_part(data: bytes, parts: int, number: int, kind: int) -> bytes:
    at = parts + 4 * number
    at += u32(data, at)
    if data[at] != kind:
        raise GameError("a part is of another kind")
    return data[at : at + u32(data, at + 2)]


def _read_sample(data: bytes, parts: int, number: int) -> tuple[bytes, bytes]:
    """Return an instrument's numbers, as a module has them, and its sample."""
    part = _read_part(data, parts, number, SAMPLE)
    start, end = struct.unpack_from(">2I", part, 8)
    sample = part[SAMPLE_HEADER:]
    loop = (end - start) // 2 + 1
    if start:  # the game doesn't play what follows the loop
        sample = sample[: start + 2 * loop]
    numbers = struct.pack(">H2B2H", len(sample) // 2, 0, LOUDEST, start // 2, loop)
    return numbers, sample


def _build_module(song: bytes, name: str, source: bytes, file: File) -> bytes:
    patterns = (max(song[2 : 2 + POSITIONS]) + 1) * PATTERN_BYTES
    end = 2 + POSITIONS + len(TAG) + patterns
    if song[2 + POSITIONS :][: len(TAG)] != TAG or end > len(song):
        raise GameError("not a song")
    notes = song[end - patterns : end]
    used = {notes[i] & 0xF0 | notes[i + 2] >> 4 for i in range(0, patterns, 4)}
    head, samples = name.encode().ljust(20, b"\0"), b""
    for number in range(1, INSTRUMENTS + 1):
        numbers, sample = struct.pack(">4H", 0, 0, 0, 1), b""
        if number in used:
            numbers, sample = _read_sample(source, file.parts, file.samples[number])
        head += bytes(22) + numbers
        samples += sample
    return read_module(head + song[:end] + samples)


def read_songs(files: dict[str, bytes]) -> dict[str, bytes]:
    unpacked = {}
    for name, file in FILES.items():
        if name not in files:
            raise GameError("not a supported game")
        unpacked[name] = silmarils.unpack(files[name])
        if zlib.crc32(unpacked[name]) != file.contents:
            raise GameError("not a supported release")
    songs = {}
    for name, file in FILES.items():
        source = name if file.samples else JINGLES
        for song, part in file.songs:
            data = _read_part(unpacked[name], file.parts, part, SONG)[SONG_HEADER:]
            songs[song] = _build_module(data, song, unpacked[source], FILES[source])
    return songs


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        songs = read_songs(dict(adf_tree(next(read_disks(source)))))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, ValueError, struct.error, StopIteration) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.mkdir(parents=True, exist_ok=True)
    for name, song in songs.items():
        path = target / f"{name}.mod"
        path.write_bytes(song)
        print(f"{path}: {len(song)} bytes")
    write_info(target, source, "bunnybricks", songs)


if __name__ == "__main__":
    main()
