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
"""Rip the Sonix music of Lords of the Rising Sun for the Amiga.

usage: mklords.py SOURCE OUTDIR    (Python 3.10 or newer)

SOURCE is the SPS zip (1779 or 0133); the music is on both disks. OUTDIR gets
the songs as tiny.* and an Instruments folder, as UADE and EaglePlayer want them.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from pathlib import Path

from amigadisk import GameError, adf_files, read_reel
from bolt import Entry, find_songs, read_archive
from gameinfo import write_info
from sonix import Instrument, Rip

INSTRUMENTS = "risingsun.bolt"  # holds the instruments for the songs of all archives

# The game numbers its songs, differently in each release. The names go by the
# scenes they play in, as told by the game's code, pictures and text.
SONGS = {
    0x56560DC9: "title",  # title
    0xE0A652E5: "encounter",  # meeting another army
    0xC7CDF30D: "forces",  # reviewing the troops
    0x7A470918: "council",  # council room
    0xDA8E1F5B: "monastery",  # monastery gate
    0xA9B43991: "castle",  # arriving at a castle
    0x38A7A3AB: "city",  # arriving at a city
    0x6098EFF8: "home",  # home castle
    0x070381D4: "kyoto",  # arriving at Kyoto
    0xC6A8198C: "emperor",  # audience with the Emperor
    0xFF915272: "battle",  # battle
    0xE892587B: "chase",  # chasing the losers of a battle
    0x1FFE910B: "siege",  # storming a castle
    0xFB80E7C2: "aftermath",  # won or lost a fight
    0xBF2636C7: "princess",  # rescuing the princess
    0x90748CFA: "finale",  # start of every ending
    0x43A0416D: "funeral",  # ending: killed
    0x5118488B: "seppuku",  # ending: suicide
    0xCED9522D: "victory",  # ending: won
}


def rip(archives: dict[str, list[Entry]]) -> dict[str, bytes]:
    """Return the files of the finished rip by path."""
    sounds = archives[INSTRUMENTS]
    found = {}
    for entries in archives.values():
        for score, rows in find_songs(entries):
            name = SONGS.get(zlib.crc32(score))
            if not name:
                raise GameError("unknown song; not a supported release")
            found[name] = score, rows  # one is in there twice
    if missing := [name for name in SONGS.values() if name not in found]:
        raise GameError(f"missing songs: {', '.join(missing)}")
    out = Rip()
    for name in SONGS.values():
        score, rows = found[name]
        instruments = {
            slot: Instrument(
                (number, sample), sounds[number].data, sample, sounds[sample].data
            )
            for slot, number, sample in rows
        }
        out.add(name, score, instruments)
    return out.files


def read_game(source: Path) -> dict[str, list[Entry]]:
    """Return the game's archives by file name."""
    if not zipfile.is_zipfile(source):
        raise GameError("needs the zip with both disks")
    files = []
    for reel in (1, 2):
        files += adf_files(read_reel(source, protected=True, reel=reel))
    archives = {n: read_archive(data) for n, data in files if n.endswith(".bolt")}
    if INSTRUMENTS not in archives:
        raise GameError(f"missing or damaged: {INSTRUMENTS}")
    return archives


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
    write_info(target, source, "lords", songs)
    print(f"{target}: {len(songs)} songs, {len(files) - len(songs)} instrument files")


if __name__ == "__main__":
    main()
