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
"""Extract the ProTracker modules of Top Gear 2.

usage: mktopgear2.py SOURCE OUTDIR    (Python 3.10 or newer)

SOURCE is the SPS zip (1737, or 1858 for AGA). The two differ: AGA has better samples in
"destructive comment", but leaves out "topracertitle".

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks
from gameinfo import write_info
from mkprotracker import read_module

# The songs are named after their titles, which say more than the files' names do
SONGS = {
    "topracertitle": "tracer.lzh",
    "night train": "nighttra.lzh",
    "top2": "top2.lzh",
    "burn rubber": "burnrubb.lzh",
    "destructive comment": "destruct.lzh",
}
CONTENTS = {  # CRCs of the unpacked files
    "topracertitle": {0x2BC883F5},
    "night train": {0x4B78ED2C},
    "top2": {0xFBDD4C06},
    "burn rubber": {0x44826D89},
    "destructive comment": {0x0E2D3E83, 0x8E1B96C5},  # 1737, 1858
}

HEADER = ">2IH"  # size, size of the file, room for codes
WIDEN, FIRST_NEW = 0x100, 0x101
FIRST_WIDTH = 9


class _Bits:
    def __init__(self, data: bytes) -> None:
        self.data, self.at = data, 0

    def read(self, count: int) -> int:
        first, last = self.at >> 3, (self.at + count + 7) >> 3
        if last > len(self.data):
            raise GameError("the packed data is cut short")
        self.at += count
        value = int.from_bytes(self.data[first:last], "big")
        return value >> (last * 8 - self.at) & ((1 << count) - 1)


def unpack(data: bytes) -> bytes:
    """Undo LZW, which isn't the LZH of the files' names."""
    size, packed_size, codes = struct.unpack_from(HEADER, data)
    if packed_size != len(data):
        raise GameError("the packed data is damaged")
    bits = _Bits(data[struct.calcsize(HEADER) :])
    strings = [bytes([i]) for i in range(WIDEN)] + [b""] * (codes - WIDEN)
    last = strings[bits.read(FIRST_WIDTH)]
    out, width, new = bytearray(last), FIRST_WIDTH, FIRST_NEW
    while len(out) < size:
        if new == codes - 1:  # one early: the last string is made with short codes
            width = FIRST_WIDTH
        code = bits.read(width)
        if code == WIDEN:
            bits.read(2)  # the game ignores these too
            width += 1
            code = bits.read(width)
        string = last + last[:1] if code == new else strings[code]
        if not string:
            raise GameError("the packed data is damaged")
        out += string
        strings[new] = last + string[:1]
        last, new = string, new + 1
        if new == codes:
            new = FIRST_NEW
    if len(out) != size:
        raise GameError("the packed data is damaged")
    return bytes(out)


def read_songs(source: Path) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    for disk in read_disks(source):
        files |= adf_tree(disk)
    songs = {}
    for song, name in SONGS.items():
        if name not in files and song == "topracertitle":
            continue
        module = unpack(files[name])
        if zlib.crc32(module) not in CONTENTS[song] or read_module(module) != module:
            raise GameError("not a supported release")
        songs[song] = module
    return songs


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        songs = read_songs(source)
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.mkdir(parents=True, exist_ok=True)
    for name, song in songs.items():
        path = target / f"{name}.mod"
        path.write_bytes(song)
        print(f"{path}: {len(song)} bytes, CRC {zlib.crc32(song):08x}")
    write_info(target, source, "topgear2", songs)


if __name__ == "__main__":
    main()
