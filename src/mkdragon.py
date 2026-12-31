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
"""Rip the Sonix music of Rise of the Dragon for the Amiga.

usage: mkdragon.py SOURCE OUTDIR    (Python 3.10 or newer)

SOURCE is the SPS zip (1793 or 2938); the music is spread over all ten disks.
OUTDIR gets the songs as snx.* and an Instruments folder, as UADE and EaglePlayer
want them.

The licence above covers this script, not the music.
"""

import re
import struct
import sys
import zipfile
import zlib
from pathlib import Path

from amigadisk import GameError, adf_files, read_disks, u32
from gameinfo import write_info

INDEX = "volume.rmf"  # names the archives
VOLUME = re.compile(rb"VOLUME\.\d{3}")
MEMBER_HEADER = 17  # a name in 13 bytes, then the size
SONG_HEADER = 20  # the sizes of the four voices, then volume and tempo
SHORT_NAME = 8  # the disks cut instrument names to this


def read_volume(data: bytes) -> dict[str, bytes]:
    """Unpack one of the game's archives, by lower-case name."""
    files = {}
    p = 0
    while p < len(data):
        name = data[p : p + 13].split(b"\0")[0].decode("latin1").lower()
        size = struct.unpack_from("<I", data, p + 13)[0]  # made on a PC
        p += MEMBER_HEADER
        if p + size > len(data):
            raise GameError("damaged archive")
        files[name] = data[p : p + size]
        p += size
    return files


def rip(files: dict[str, bytes]) -> dict[str, bytes]:
    """Return the files of the finished rip by path."""
    out: dict[str, bytes] = {}
    scores = set()
    for name, song in sorted(files.items()):
        if not name.endswith(".sng") or song in scores:
            continue  # two songs are in there under two names
        scores.add(song)
        end = SONG_HEADER + sum(u32(song, 4 * voice) for voice in range(4))
        # Songs spell the same instrument in upper and lower case. That is fine
        # on an Amiga, but not on every computer that runs UADE.
        labels = song[end:].lower()
        for label in filter(None, labels.decode("latin1").split("\0")):
            instrument = f"{label[:SHORT_NAME]}.ins"
            if instrument not in files:
                raise GameError(f"{name}: missing instrument {label}")
            out[f"Instruments/{label}.instr"] = files[instrument]
        out[f"snx.{name.removesuffix('.sng')}"] = song[:end] + labels
    if not out:
        raise GameError("no songs found")
    return out


def read_game(source: Path) -> dict[str, bytes]:
    """Return the files in the game's archives by lower-case name."""
    disks: dict[str, bytes] = {}
    for adf in read_disks(source):
        disks |= adf_files(adf)
    if INDEX not in disks:
        raise GameError(f"missing or damaged: {INDEX}")
    volumes = [name.decode().lower() for name in VOLUME.findall(disks[INDEX])]
    if missing := [name for name in volumes if name not in disks]:
        raise GameError(f"missing or damaged: {', '.join(missing)}")
    files: dict[str, bytes] = {}
    for name in volumes:
        files |= read_volume(disks[name])
    return files


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        files = rip(read_game(source))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    (target / "Instruments").mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (target / name).write_bytes(data)
    songs = [name for name in files if name.startswith("snx.")]
    write_info(target, source, "dragon", songs)
    print(f"{target}: {len(songs)} songs, {len(files) - len(songs)} instrument files")


if __name__ == "__main__":
    main()
