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
"""Rip the Sonix music of TV Sports: Basketball for the Amiga.

usage: mkbasketball.py SOURCE OUTDIR    (Python 3.10 or newer)

SOURCE is the SPS zip (2122) or its Reel 2 .ipf disk image. OUTDIR gets the song
as tiny.theme and an Instruments folder, as UADE and EaglePlayer want them.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from pathlib import Path

from amigadisk import GameError, adf_files, read_reel
from bolt import find_songs, read_archive
from gameinfo import write_info
from sonix import Instrument, Rip

ARCHIVE = "fluff.bolt"  # holds the game's only song


def rip(archive: bytes) -> dict[str, bytes]:
    """Return the files of the finished rip by path."""
    entries = read_archive(archive)
    songs = list(find_songs(entries))
    if len(songs) != 1:
        raise GameError(f"expected one song, found {len(songs)}")
    score, rows = songs[0]
    instruments = {
        slot: Instrument(number, entries[number].data, sample, entries[sample].data)
        for slot, number, sample in rows
    }
    out = Rip()
    out.add("theme", score, instruments)
    return out.files


def read_game(source: Path) -> bytes:
    """Return the archive with the music."""
    files = dict(adf_files(read_reel(source, protected=True, reel=2)))
    if ARCHIVE not in files:
        raise GameError(f"missing or damaged: {ARCHIVE}")
    return files[ARCHIVE]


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
    songs = [name for name in files if name.startswith("tiny.")]
    write_info(target, source, "basketball", songs)
    print(f"{target}: {len(songs)} song, {len(files) - len(songs)} instrument files")


if __name__ == "__main__":
    main()
