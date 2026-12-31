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
"""Rip the Sonix music of The Games: Winter Edition for the Amiga.

usage: mkwinter.py SOURCE OUTDIR    (Python 3.10 or newer)

SOURCE is the SPS zip (2892 or 2893); the music is on both disks. OUTDIR gets the
songs as tiny.* and an Instruments folder, as UADE and EaglePlayer want them.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from pathlib import Path

from amigadisk import GameError, adf_files, read_reel, u32
from amigahunk import load_executable
from gameinfo import write_info
from sonix import INSTRUMENT_SLOTS, SAMPLED, Instrument, Rip, used_slots

EXECUTABLE = b"\0\0\3\xf3"
MAIN = "winteredition"  # the program that plays the anthems
# Opens its lists of instruments and anthems. A table of which goes where follows.
ANTHEM_LISTS = b"epian.sy\0"
ANTHEMS = {
    "usa.mu": "usa",
    "fran.mu": "france",
    "engl.mu": "england",
    "russ.mu": "russia",
    "cand.mu": "canada",
    "mexi.mu": "mexico",
    "japn.mu": "japan",
    "germ.mu": "germany",
    "neth.mu": "netherlands",
    "aust.mu": "austria",
    "ausl.mu": "australia",
    "itly.mu": "italy",
    "span.mu": "spain",
    "brzl.mu": "brazil",
    "denm.mu": "denmark",
    "norw.mu": "norway",
}

Slots = dict[int, str]  # instrument file names by their place in the song


def read_slots(program: bytes, song: str, score: bytes) -> Slots | None:
    """Find a song's instruments in the program that plays it.

    Its name comes before the list, but also turns up elsewhere. Only the real
    list fills exactly the slots the song uses.
    """
    wanted = list(used_slots(score))
    name = song.encode() + b"\0"
    start = program.find(name)
    while start >= 0:
        p = start + len(name)
        p += p % 2
        slots = {}
        for _ in wanted:
            end = program.find(b"\0", p + 3)
            if end < 0:
                break
            slot = INSTRUMENT_SLOTS.start + int.from_bytes(program[p : p + 2], "big")
            slots[slot] = program[p + 3 : end].decode("latin1").lower()
            p = end + 1
            p += p % 2
        if list(slots) == wanted:
            return slots
        start = program.find(name, start + 1)
    return None


def read_anthem_slots(program: bytes) -> dict[str, Slots]:
    """Return the instruments of each anthem."""
    p = program.index(ANTHEM_LISTS)
    instruments, anthems = [], []
    while True:
        end = program.index(0, p)
        name = program[p:end].decode("latin1")
        if name.endswith(".sy"):
            instruments.append(name)
            p = end + 1
            p += program[p] < 32  # all but the first have a number in front
        elif name.endswith(".mu"):
            anthems.append(name)
            p = end + 1
            p += p % 2
        else:
            break
    songs = {}
    for i, anthem in enumerate(anthems):
        row = program[p + 8 * i : p + 8 * i + 8]
        songs[anthem] = {
            INSTRUMENT_SLOTS.start + slot: instruments[number - 1]
            for number, slot in zip(row[::2], row[1::2], strict=True)
            if number
        }
    return songs


def find_slots(files: dict[str, bytes]) -> dict[str, Slots]:
    """Return the instruments of every song; the songs hold only numbers."""
    programs = [
        bytes(load_executable(data, 0)[0])
        for data in files.values()
        if data[:4] == EXECUTABLE
    ]
    songs = read_anthem_slots(bytes(load_executable(files[MAIN], 0)[0]))
    if missing := ANTHEMS.keys() - songs.keys():
        raise GameError(f"missing anthems: {', '.join(sorted(missing))}")
    for name, score in files.items():
        if not name.endswith(".tiny"):
            continue
        found = (read_slots(program, name, score) for program in programs)
        if not (slots := next(filter(None, found), None)):
            raise GameError(f"no instruments for {name}")
        songs[name] = slots
    return songs


def rip(files: dict[str, bytes]) -> dict[str, bytes]:
    """Return the files of the finished rip by path."""
    out = Rip()
    for song, slots in sorted(find_slots(files).items()):
        score = files[song]
        if sorted(slots) != list(used_slots(score)):
            raise GameError(f"wrong instruments for {song}")
        instruments = {}
        for slot, name in slots.items():
            data, sample = files[name], ""
            if u32(data, 0) == SAMPLED:
                sample = f"{name[1:5]}.ss"  # how the game names it
            instruments[slot] = Instrument(name, data, sample, files.get(sample, b""))
            if sample and sample not in files:
                raise GameError(f"missing sample: {sample}")
        title = ANTHEMS.get(song)
        out.add(f"anthem-{title}" if title else song[:-5], score, instruments)
    return out.files


def read_game(source: Path) -> dict[str, bytes]:
    """Return the files of both disks by lower-case name."""
    if not zipfile.is_zipfile(source):
        raise GameError("needs the zip with both disks")
    files = {}
    for disk in (1, 2):
        files |= adf_files(read_reel(source, protected=True, reel=disk))
    if MAIN not in files:
        raise GameError(f"missing or damaged: {MAIN}")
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
    songs = [name for name in files if name.startswith("tiny.")]
    write_info(target, source, "winter", songs)
    print(f"{target}: {len(songs)} songs, {len(files) - len(songs)} instrument files")


if __name__ == "__main__":
    main()
