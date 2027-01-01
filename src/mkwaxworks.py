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
"""Extract the music of the game Waxworks as ProTracker modules.

usage: mkwaxworks.py SOURCE OUTDIR    (Python 3.10 or newer)

SOURCE is the SPS zip (1229, 2274 or 2394; the music is the same). OUTDIR gets a module
per song, under the title the song has.

Each of the four large waxworks has one file with five songs, of which only the first
has the samples. The game finds those of the others by name, and so does this script.

The licence above covers this script only, not the music it converts.
"""

import re
import struct
import sys
import zipfile
import zlib
from collections.abc import Iterator
from functools import reduce
from operator import xor
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks
from bytekiller import unpack
from gameinfo import write_info

# The title song first, then by where in the game they are
FILES = ("7tune", "0tune", "1tune", "2tune", "8tune", "9tune", "10tune")
FILES += ("23tune", "24tune", "25tune", "26tune")
SONGS = 27

TAG = b"M.K."
TITLE, SAMPLES, ORDER, TAG_AT, PATTERNS = 20, 31, 952, 1080, 1084
PATTERN_BYTES = 1024
NAME_BYTES = 22
SAMPLE = struct.Struct(">22sH6x")  # its name and its length in words


def read_files(source: Path) -> dict[str, bytes]:
    found = {}
    for disk in read_disks(source):
        files = dict(adf_tree(disk))
        found |= {name: files[name] for name in FILES if name in files}
    return {name: unpack(_add_checksum(found[name])) for name in FILES}


def _add_checksum(packed: bytes) -> bytes:
    """Add what ByteKiller checks a file with, which these lack."""
    words = struct.unpack(f">{len(packed) // 4}I", packed)
    checksum = reduce(xor, words[:-1])
    return packed[:-4] + checksum.to_bytes(4, "big") + packed[-4:]


def split_songs(data: bytes) -> Iterator[tuple[str, bytes]]:
    """Yield the songs of a file, each with the samples it needs."""
    starts = [match.start() - TAG_AT for match in re.finditer(re.escape(TAG), data)]
    samples, at = {}, _find_samples(data)
    for name, words in _read_samples(data):
        samples.setdefault(name, data[at : at + 2 * words])
        at += 2 * words
    if at > len(data) or at != [*starts, len(data)][1]:
        raise GameError("the samples are not where they should be")
    yield _title(data), data[:at]
    for start in starts[1:]:
        song = bytearray(data[start : start + _find_samples(data[start:])])
        for i, (name, words) in enumerate(_read_samples(song)):
            if not name[0]:
                continue
            sample = samples[name][: 2 * words]
            size_at = TITLE + SAMPLE.size * i + NAME_BYTES
            song[size_at : size_at + 2] = (len(sample) // 2).to_bytes(2, "big")
            song += sample
        yield _title(song), bytes(song)


def _title(song: bytes) -> str:
    return song[:TITLE].rstrip(b"\0").decode("ascii")


def _read_samples(song: bytes) -> list[tuple[bytes, int]]:
    return list(SAMPLE.iter_unpack(song[TITLE : TITLE + SAMPLES * SAMPLE.size]))


def _find_samples(song: bytes) -> int:
    """Return where the samples start, which is after the last pattern in use."""
    return PATTERNS + PATTERN_BYTES * (max(song[ORDER:TAG_AT]) + 1)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        files = read_files(source)
        songs = dict(song for data in files.values() for song in split_songs(data))
        if len(songs) != SONGS:
            raise GameError("not the songs there should be")
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.mkdir(parents=True, exist_ok=True)
    for name, song in songs.items():
        (target / f"{name}.mod").write_bytes(song)
    write_info(target, source, "waxworks", songs)
    print(f"{target}: {len(songs)} songs")


if __name__ == "__main__":
    main()
