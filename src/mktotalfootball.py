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
"""Build a DeliTracker custom module with the title tune of Total Football.

usage: mktotalfootball.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (0154). OUTFILE is a DeliTracker custom module. By convention its
name ends in .cus.

The game calls the song title.mod, but it's no tracker module. Each row names a sample
and one of nine pitches, and every sample plays once, until an interrupt stops it. The
module has the game's own player, changed to run at any address.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks
from amigahunk import CHIP_MEMORY, Assembler
from custom import (
    CALL_A0,
    JSR,
    RESTORE,
    RTS,
    SAVE,
    add_header,
    add_parts,
    add_servers,
    add_setup,
    add_texts,
    find_addresses,
)
from gameinfo import write_info

PROGRAM, PROGRAM_CRC = "fastram.exe", 0x503DCB37
SONG, SONG_CRC = "title.mod", 0xAF78CBA8

# Places in the program, which has no header
LOAD = 0xC00000
SAMPLE_ENDS = range(0xC05CC6, 0xC05CF0)  # the audio interrupt
PLAYER = range(0xC05E52, 0xC06144)
TICK, LOAD_SONG, RESET = 0xC05E52, 0xC05FBA, 0xC06016
VARIABLES = range(0xC28F08, 0xC28F54)
INTERRUPTS, PLACE, IS_PLAYING = 0xC28F20, 0xC28F32, 0xC28F50

# The game waits for a later line of the screen, which fails if a new screen starts in
# between. It never does in the game, which plays at the top. Here lines are counted.
WAITS = {range(0xC05F76, 0xC05F86): 7, range(0xC05F90, 0xC05FA8): 2}
WAIT = 0xC07000  # a free place for that
WAIT_CODE = (0x1639, 0x00DF, 0xF006, 0xB639, 0x00DF, 0xF006, 0x67F8, 0x51CA, 0xFFF0)
NOP = 0x4E71

SAMPLE_TABLE = slice(0x72E, 0x77E)  # of the song

BCC = 0x6400
FRAME = 14209  # the timer's value for a screen of 313 lines


def build_module(program: bytes, song: bytes) -> bytes:
    if zlib.crc32(program) != PROGRAM_CRC or zlib.crc32(song) != SONG_CRC:
        raise GameError("not a supported release")
    memory = bytearray(program)
    _patch(memory, range(SAMPLE_ENDS.stop - 2, SAMPLE_ENDS.stop), RTS)
    for place, lines in WAITS.items():
        _patch(memory, place, 0x7400 | lines - 1, JSR, WAIT >> 16, WAIT & 0xFFFF)
    parts = {
        part.start: bytes(memory[part.start - LOAD : part.stop - LOAD])
        for part in (SAMPLE_ENDS, PLAYER)
    }
    targets = {*SAMPLE_ENDS, *PLAYER, *VARIABLES, WAIT}
    addresses = set()
    for start, data in parts.items():
        addresses |= find_addresses(data, start, targets)
    parts[VARIABLES.start] = bytes(len(VARIABLES))
    parts[WAIT] = struct.pack(">10H", *WAIT_CODE, RTS)

    asm = Assembler()
    add_header(asm, "Total Football (Amiga, 1996), custom module", 1)
    add_setup(asm, FRAME)
    _add_player_functions(asm)
    add_servers(asm, ["audio_server"] * 4)
    asm.label("audio_server")
    asm.words(JSR, f"at_{SAMPLE_ENDS.start:x}", RTS)
    add_texts(asm, "Total Football", "Total Football", "unknown")
    labels = (SAMPLE_ENDS.start, TICK, LOAD_SONG, RESET, INTERRUPTS, PLACE, IS_PLAYING)
    add_parts(asm, parts, addresses, labels)
    asm.align(4)
    asm.label("table")
    asm.blob(song[SAMPLE_TABLE])
    asm.label("song")
    asm.blob(song[: SAMPLE_TABLE.start])
    asm.label("song_table")
    asm.blob(song[SAMPLE_TABLE.start :])
    asm.align(2)
    return asm.executable(CHIP_MEMORY)


def _patch(memory: bytearray, place: range, *words: int) -> None:
    """Replace the code at a place, and fill what is left of it."""
    words += (NOP,) * (len(place) // 2 - len(words))
    at = place.start - LOAD
    memory[at : at + len(place)] = struct.pack(f">{len(words)}H", *words)


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE)
    # The game changes the table into addresses, so each start needs a fresh one
    asm.words(0x41F9, "table", 0x43F9, "song_table")
    asm.words(0x7000 | (SAMPLE_TABLE.stop - SAMPLE_TABLE.start) // 4 - 1)
    asm.words(0x22D8, 0x51C8, 0xFFFC)  # copy all longs
    asm.words(0x41F9, "song", JSR, f"at_{LOAD_SONG:x}", JSR, f"at_{RESET:x}")
    asm.words(0x42B9, f"at_{PLACE:x}")
    asm.words(0x33FC, 0x0780, f"at_{INTERRUPTS:x}")
    asm.words(0x33FC, 1, f"at_{IS_PLAYING:x}", *RESTORE, RTS)

    asm.label("end_sound")
    asm.words(*SAVE, 0x41F9, 0x00DF, 0xF000, 0x7000)
    asm.words(0x317C, 0x0780, 0x009A, 0x317C, 0x000F, 0x0096)
    for register in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, register)
    asm.words(*RESTORE, RTS)

    asm.label("interrupt")
    asm.words(*SAVE, 0x2F0D, 0x2F39, f"at_{PLACE:x}")
    asm.words(JSR, f"at_{TICK:x}", 0x241F, 0x2A5F)  # d2: the place before
    asm.words(0x2039, f"at_{PLACE:x}", 0xB082)
    asm.branch(BCC, "tick_done")
    asm.words(0x206D, 92, CALL_A0)  # dtg_SongEnd, as it went back to the start
    asm.label("tick_done")
    asm.words(*RESTORE, RTS)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        files = {}
        for disk in read_disks(source):
            files |= adf_tree(disk)
        module = build_module(files[PROGRAM], files[SONG])
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, source, "totalfootball", ["title"])
    print(f"{target}: {len(module)} bytes")


if __name__ == "__main__":
    main()
