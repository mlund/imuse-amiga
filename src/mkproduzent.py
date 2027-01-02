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
"""Put together the ProTracker modules of Der Produzent.

usage: mkproduzent.py SOURCE OUTDIR    (Python 3.10 or newer)

SOURCE is the SPS zip (0558). The game keeps the notes and the samples of each song in
two packed files, so that two short tunes can share their samples.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from itertools import accumulate
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks
from gameinfo import write_info

SONGS = (
    *("title", "spielermenu", "creditsong", "actmarabe", "beatchannel", "ero"),
    *("guitarart", "horrible_tales", "kat", "kom", "litdrakri", "melodian"),
    *("piano_harmony", "sci", "thrpsyhorfan", "wes", "win", "loose"),
)
SAMPLES = {"win": "win_loose", "loose": "win_loose"}
CONTENTS = 0x05B5D894  # the CRC of all modules in that order

PACKED, PACKED_DIFFERENCES = b"0815", b"D815"
WINDOW, WINDOW_START = 0x1000, 0xFEE
PATTERNS, PATTERN_BYTES, TAG = 1084, 1024, b"M.K."


def unpack(data: bytes) -> bytes:
    """Unpack a file, or return it as it is when it isn't packed."""
    tag, size, packed_size = struct.unpack_from(">4s2I", data)
    if tag not in (PACKED, PACKED_DIFFERENCES):
        return data
    if packed_size != len(data) - 12:
        raise GameError("the packed data is damaged")
    out = _unpack_lzss(data[12:], size)
    if tag == PACKED_DIFFERENCES:
        return bytes(accumulate(out, lambda a, b: (a + b) & 0xFF))
    return out


def _unpack_lzss(data: bytes, size: int) -> bytes:
    out = bytearray(b" " * WINDOW)  # what the first repeats may refer to
    at, flags = 0, 1
    while len(out) < WINDOW + size:
        if flags == 1:
            flags = data[at] | 0x100
            at += 1
        if flags & 1:
            out.append(data[at])
            at += 1
        else:
            place = data[at] | (data[at + 1] & 0xF0) << 4
            written = len(out) - WINDOW + WINDOW_START
            back = (written - place - 1) % WINDOW + 1
            for _ in range((data[at + 1] & 0xF) + 3):
                out.append(out[-back])
            at += 2
        flags >>= 1
    if len(out) != WINDOW + size or at != len(data):
        raise GameError("the packed data is damaged")
    return bytes(out[WINDOW:])


def _join(notes: bytes, samples: bytes) -> bytes:
    lengths = (struct.unpack_from(">H", notes, 42 + 30 * i)[0] for i in range(31))
    patterns = max(notes[952:1080]) + 1
    if (
        notes[1080:PATTERNS] != TAG
        or len(notes) != PATTERNS + patterns * PATTERN_BYTES
        or len(samples) < 2 * sum(lengths)
    ):
        raise GameError("a song does not fit its samples")
    return notes + samples


def read_songs(source: Path) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    for disk in read_disks(source):
        try:
            files |= {n.rpartition("/")[2]: data for n, data in adf_tree(disk)}
        except GameError:
            continue
    songs = {
        name: _join(
            unpack(files[f"sng.{name}"]),
            unpack(files[f"smp.{SAMPLES.get(name, name)}"]),
        )
        for name in SONGS
    }
    if zlib.crc32(b"".join(songs.values())) != CONTENTS:
        raise GameError("not a supported release")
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
        print(f"{path}: {len(song)} bytes")
    write_info(target, source, "produzent", songs)


if __name__ == "__main__":
    main()
