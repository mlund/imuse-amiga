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
"""Extract the tracker modules of Robozone.

usage: mkrobozone.py SOURCE OUT    (Python 3.10 or newer)

SOURCE is the SPS zip (0257). OUT is a folder.

How the disks are read, and the unpacker for Fire-Pack, follow StingRay's source for
WHDLoad, https://www.whdload.de/games/Robozone.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from pathlib import Path

import packfire
import packice
from amigadisk import GameError, ipf_blocks, join_odd_even, read_images, u32
from gameinfo import write_info
from mkprotracker import read_module

FIRST_TRACK = 2  # which starts with the list of files
SECTOR_BYTES, SECTORS = 512, 12
TRACK_BYTES = SECTOR_BYTES * SECTORS
LAST_FILE = b"\xaa\xaa"

CONTENTS = {  # CRCs
    "robozone1": 0xE63D6FBD,
    "robozone2": 0xEBEAF05E,
    "robozone3": 0x3DD8E9C6,
    "robozone4": 0xFA1A9785,
}


def _read_track(block: bytes) -> bytes:
    track = b""
    for at in range(2, len(block), SECTOR_BYTES + 2):
        sector = block[at : at + SECTOR_BYTES]
        joined = b"".join(
            join_odd_even(sector[i : i + 4]) for i in range(0, SECTOR_BYTES, 4)
        )
        checksum = join_odd_even(block[at + SECTOR_BYTES : at + SECTOR_BYTES + 2])
        for _, low in struct.iter_unpack(">2H", joined):  # it covers only these
            checksum = (int.from_bytes(checksum, "big") ^ low).to_bytes(2, "big")
        if any(checksum):
            raise GameError("a sector can't be read")
        track += joined
    return track


def _read_files(image: bytes) -> list[bytes]:
    """Return the files of the first disk. They have no names."""
    size = 2 + SECTORS * (SECTOR_BYTES + 2)
    tracks = {t: _read_track(b) for t, b in ipf_blocks(image) if len(b) == size}
    if FIRST_TRACK not in tracks:
        raise GameError("not a supported game")
    disk = b"".join(tracks[track] for track in sorted(tracks))
    files = []
    for at in range(0, SECTOR_BYTES, 8):
        if disk[at : at + 2] == LAST_FILE:
            break
        track, sector, _, length = struct.unpack_from(">2BHI", disk, at)
        start = (track - FIRST_TRACK) * TRACK_BYTES + sector * SECTOR_BYTES
        files.append(disk[start : start + length])
    return files


def read_songs(image: bytes) -> dict[str, bytes]:
    files = _read_files(image)
    parts = files[7]  # five, after a list of their places and sizes
    last = u32(parts, 32)
    songs = (
        packice.unpack_early(files[2]),
        packice.unpack_early(parts[last : last + u32(parts, 36)]),
        files[10],
        packfire.unpack(files[15])[0x6D5E:],
    )
    found = dict(zip(CONTENTS, map(read_module, songs), strict=True))
    if {name: zlib.crc32(song) for name, song in found.items()} != CONTENTS:
        raise GameError("not a supported release")
    return found


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        songs = read_songs(next(read_images(source)))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, ValueError, struct.error, StopIteration) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.mkdir(parents=True, exist_ok=True)
    for name, song in songs.items():
        path = target / f"{name}.mod"
        path.write_bytes(song)
        print(f"{path}: {len(song)} bytes")
    write_info(target, source, "robozone", songs)


if __name__ == "__main__":
    main()
