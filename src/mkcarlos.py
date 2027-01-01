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
"""Put together the ProTracker modules of Carlos for the Amiga.

usage: mkcarlos.py SOURCE OUT    (Python 3.10 or newer)

SOURCE is the SPS zip (2299). OUT is a folder, which gets a module for each song.

The songs share their samples, so on the disk each sample is a file of its own. Here,
each song gets those it names.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks
from gameinfo import write_info
from packice import unpack

SONGS = tuple(f"music{number}" for number in (0, 1, 2, 3, 4, 5, 7))
CONTENTS = 0xD2BDC5BF  # CRC of the songs and their samples, as on the disk

# In a module
SAMPLES, SAMPLE_NAMES, SAMPLE_BYTES, NAME_BYTES = 31, 20, 30, 22
ORDER, TAG, PATTERNS, PATTERN_BYTES = 952, 1080, 1084, 1024


def read_modules(source: Path) -> dict[str, bytes]:
    files = dict(adf_tree(next(read_disks(source))))
    songs = {song: unpack(files[f"{song}.sng"]) for song in SONGS}
    names = sorted({name for song in songs.values() for name in _sample_names(song)})
    used = [
        files[name] for name in (*(f"{song}.sng" for song in SONGS), *names) if name
    ]
    if zlib.crc32(b"".join(used)) != CONTENTS:
        raise GameError("not a supported release")
    samples = {name: unpack(files[name]) if name else b"" for name in names}
    return {name: _add_samples(song, samples) for name, song in songs.items()}


def _sample_names(song: bytes) -> list[str]:
    places = range(SAMPLE_NAMES, SAMPLE_NAMES + SAMPLES * SAMPLE_BYTES, SAMPLE_BYTES)
    names = (song[at : at + NAME_BYTES].split(b"\0")[0] for at in places)
    return [name.decode("latin1").lower() for name in names]


def _add_samples(song: bytes, samples: dict[str, bytes]) -> bytes:
    if song[TAG:PATTERNS] != b"M.K.":
        raise GameError("no ProTracker module where it should be")
    patterns = max(song[ORDER:TAG]) + 1
    module = bytearray(song[: PATTERNS + patterns * PATTERN_BYTES])
    for i, name in enumerate(_sample_names(song)):
        at = SAMPLE_NAMES + i * SAMPLE_BYTES + NAME_BYTES
        size = 2 * struct.unpack_from(">H", module, at)[0]
        if size != len(samples[name]):
            raise GameError(f"{name} is not as long as it should be")
        module += samples[name]
    return bytes(module)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        modules = read_modules(source)
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.mkdir(parents=True, exist_ok=True)
    for name, module in modules.items():
        path = target / f"{name}.mod"
        path.write_bytes(module)
        print(f"{path}: {len(module)} bytes")
    write_info(target, source, "carlos", modules)


if __name__ == "__main__":
    main()
