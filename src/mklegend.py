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
"""Build a DeliTracker custom module with the music of Legend of the Lost.

usage: mklegend.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (2971). OUTFILE is a DeliTracker custom module. By convention its
name ends in .cus.

The songs are like those of Feudal Lords, but the player is part of the game's program.
The module has that part of it, changed to run at any address.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks
from amigahunk import CHIP_MEMORY, Assembler, load_executable
from custom import (
    BLS,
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
)
from gameinfo import write_info

PROGRAM, PROGRAM_CRC = "b_legend", 0xE861F854
SONGS = {"tune1": 0xD6E15516, "tune2": 0x81C7EB68, "tune3": 0x01A93A1D}

# Places in the program
PLAYER = range(0xF4EC, 0xFB44)
IS_ON, IS_PAUSED = 0xF480, 0xDAC6
START, TICK, PLACE = 0xF4EC, 0xF658, 0xFB30

FRAME = 14209  # the timer's value for a screen of 313 lines


def build_module(disk: bytes) -> bytes:
    files = dict(adf_tree(disk))
    if zlib.crc32(files.get(PROGRAM, b"")) != PROGRAM_CRC:
        raise GameError("not a supported release")
    asm = Assembler()
    add_header(asm, "Legend of the Lost (Amiga, 1990), custom module", len(SONGS))
    add_setup(asm, FRAME)
    _add_player_functions(asm)
    add_servers(asm, ["unused_server"] * 4)
    asm.label("unused_server")
    asm.words(RTS)
    add_texts(asm, "Legend of the Lost", "Legend of the Lost", "unknown")
    asm.align(4)
    asm.label("songs")
    asm.words(*SONGS)
    program, pointers = load_executable(files[PROGRAM], 0)
    parts = {
        PLAYER.start: bytes(program[PLAYER.start : PLAYER.stop]),
        IS_ON: b"\0\1",
        IS_PAUSED: b"\0\0",
    }
    addresses = {at for at in pointers if at in PLAYER}
    add_parts(asm, parts, addresses, (START, TICK, PLACE))
    for name, crc in SONGS.items():
        song = files.get(f"{name}.cpx", b"")
        if zlib.crc32(song) != crc:
            raise GameError("not a supported release")
        asm.align(4)
        asm.label(name)
        asm.blob(song)
    return asm.executable(CHIP_MEMORY)


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, 0x33FC, 0x0780, 0x00DF, 0xF09A)  # no sound interrupts
    asm.words(0x302D, 44, 0x5340, 0xE548)  # dtg_SndNum, 1 is the first
    asm.words(0x41F9, "songs", 0x2070, 0x0000)
    asm.words(JSR, f"at_{START:x}", *RESTORE, RTS)

    asm.label("end_sound")
    asm.words(*SAVE, 0x41F9, 0x00DF, 0xF000, 0x7000, 0x317C, 0x000F, 0x0096)
    for register in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, register)
    asm.words(*RESTORE, RTS)

    asm.label("interrupt")
    asm.words(*SAVE, 0x2F0D, 0x2F39, f"at_{PLACE:x}")
    asm.words(JSR, f"at_{TICK:x}", 0x241F, 0x2A5F)  # d2: the place before
    asm.words(0xB4B9, f"at_{PLACE:x}")
    asm.branch(BLS, "tick_done")  # a jump back ends the song
    asm.words(0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("tick_done")
    asm.words(*RESTORE, RTS)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        module = build_module(next(read_disks(source)))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, source, "legendofthelost", SONGS)
    print(f"{target}: {len(module)} bytes, {len(SONGS)} songs")


if __name__ == "__main__":
    main()
