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
"""Build a DeliTracker custom module with the music of Adventure Construction Set.

usage: mkadventureset.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip, 0904. OUTFILE is a DeliTracker custom module. By convention its
name ends in .cus.

The game has its sounds in a program of their own, acs.sfx, which the module takes
whole. It adds what the system did for it: interrupts, and when a song ends.

The licence above covers this script, not the music.
"""

import sys
import zipfile
import zlib
from pathlib import Path
from typing import NamedTuple

from amigadisk import GameError, adf_tree, read_disks
from amigahunk import CHIP_MEMORY, Assembler, load_executable
from custom import (
    BNE,
    JSR,
    PAL_CLOCK,
    RESTORE,
    RTS,
    SAVE,
    add_header,
    add_parts,
    add_servers,
    add_setup,
    add_texts,
)
from gameinfo import write_info

TITLE = "Adventure Construction Set"
PROGRAM, CHECKSUM = "acs.sfx", 0xE20538E4
FRAME = round(PAL_CLOCK / 60)  # PAL clock; the US game counts NTSC frames

JMP, JMP_A0 = 0x4EF9, 0x4ED0
LEA_A1 = 0x43F9

# Places in the program, loaded at BASE
BASE = 0x10000
PLAY = BASE + 0x1FE  # the number of the sound is in d1; 0 is silence
TICK = BASE + 0x27A
SAMPLE_STARTED = BASE + 0x562  # handles the audio interrupts, with a1 at a voice's data
VOICES = [BASE + 0x5CC + 12 * i for i in range(4)]
PLACES_IN_PROGRAM = {"play": PLAY - BASE, "tick": TICK - BASE}


class Song(NamedTuple):
    number: int
    ticks: int  # until it ends, or the longest loop of its voices starts again


# The names are those in the game's editor. Sounds 1 to 12 and 31 to 41 are effects
SONGS = {
    "endless suite": Song(17, 8279),
    "endless fantasy": Song(14, 3571),
    "endless spy/mystery": Song(15, 2337),
    "endless scifi": Song(16, 1505),
    "1 voice fugue": Song(18, 313),
    "2 voice fugue": Song(19, 313),
    "3 voice fugue": Song(20, 313),
    "fugue finale": Song(21, 1165),
    "fanfare": Song(22, 301),
    "heroic theme": Song(23, 321),
    "departure": Song(24, 373),
    "traveling": Song(25, 351),
    "battle": Song(26, 171),
    "death blow": Song(27, 231),
    "dirge": Song(28, 1081),
    "return": Song(29, 371),
    "closing": Song(30, 611),
    "dusk": Song(13, 100),
}


def build_module(program: bytes) -> bytes:
    image, pointers = load_executable(program, BASE)
    asm = Assembler()
    add_header(asm, f"{TITLE} (Amiga), custom module", len(SONGS))
    add_setup(asm, FRAME)
    _add_player_functions(asm)
    handlers = [f"voice {i}" for i in range(len(VOICES))]
    add_servers(asm, handlers)
    for handler, voice in zip(handlers, VOICES, strict=True):
        asm.label(handler)
        asm.words(LEA_A1, f"at_{voice:x}", JMP, f"at_{SAMPLE_STARTED:x}")
    add_texts(asm, TITLE, TITLE, "unknown")
    places = {PLAY, TICK, SAMPLE_STARTED, *VOICES}
    add_parts(asm, {BASE: bytes(image)}, set(pointers), places)
    return asm.executable(CHIP_MEMORY)


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, 0x302D, 44, 0x5340, 0xE548)  # (dtg_SndNum - 1) * 4
    asm.words(0x45F9, "songs", 0xD4C0)  # its entry in a2
    asm.words(0x33DA, "ticks_left", 0x3212)  # the number in d1
    asm.words(JSR, f"at_{PLAY:x}", *RESTORE, RTS)

    asm.label("end_sound")
    asm.words(*SAVE, 0x7200, JSR, f"at_{PLAY:x}", *RESTORE, RTS)

    asm.label("interrupt")
    asm.words(*SAVE, JSR, f"at_{TICK:x}", *RESTORE)
    asm.words(0x5379, "ticks_left")
    asm.branch(BNE, "goes_on")
    asm.words(0x206D, 92, JMP_A0)  # dtg_SongEnd
    asm.label("goes_on")
    asm.words(RTS)

    asm.label("ticks_left")
    asm.words(0)
    asm.label("songs")
    for song in SONGS.values():
        asm.words(song.ticks, song.number)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        files = {
            name: data for disk in read_disks(source) for name, data in adf_tree(disk)
        }
        if zlib.crc32(files.get(PROGRAM, b"")) != CHECKSUM:
            raise GameError(f"this is not {TITLE}, or another release")
        module = build_module(files[PROGRAM])
        target.write_bytes(module)
        write_info(
            target, source, "adventureconstructionset", SONGS, **PLACES_IN_PROGRAM
        )
    except (GameError, OSError, zipfile.BadZipFile) as e:
        sys.exit(f"{source}: {e}")
    print(f"{target}: {len(module)} bytes, {len(SONGS)} subsongs")


if __name__ == "__main__":
    main()
