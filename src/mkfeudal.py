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
"""Build a DeliTracker custom module with the music of Feudal Lords.

usage: mkfeudal.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (2991). OUTFILE is a DeliTracker custom module. By convention its
name ends in .cus.

Each of the two music files is a player with songs in it, and runs at any address. It
hooks itself into the system's interrupt; the module leaves that out, and has
DeliTracker call the player instead.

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
    BEQ,
    BHI,
    CALL_A0,
    RESTORE,
    RTS,
    SAVE,
    add_header,
    add_servers,
    add_setup,
    add_texts,
)
from gameinfo import write_info

# File: its CRC, and where the code for the game's tunes has its parts. Those of the
# title's are 16 bytes earlier, as it can't choose a song.
FILES = {"intromusic.prg": (0x0D87C0E4, -16), "gamemusic.prg": (0xFD31D311, 0)}
HOOK, TICK, PLACE = 0x122, 0x1D2, 0x650 + 0x36
# A jump to another place ends each song that has one: after it there is only silence.
JUMP, JUMP_CODE = 0x450, bytes.fromhex("27480036 6000ff9a")
HOOK_CODE = bytes.fromhex("49fa00aa 28b90000006c 49fa0086 23cc0000006c")

SONGS = {
    "title": ("intromusic.prg", 0),
    "game 1": ("gamemusic.prg", 0),
    "game 2": ("gamemusic.prg", 1),
    "game 3": ("gamemusic.prg", 2),
}

JMP, NOP = 0x4EF9, 0x4E71
FRAME = 14209  # the timer's value for a screen of 313 lines


def build_module(disk: bytes) -> bytes:
    files = {name.rpartition("/")[2]: data for name, data in adf_tree(disk)}
    asm = Assembler()
    add_header(asm, "Feudal Lords (Amiga, 1991), custom module", len(SONGS))
    add_setup(asm, FRAME)
    _add_player_functions(asm)
    add_servers(asm, ["unused_server"] * 4)
    asm.label("unused_server")
    asm.words(RTS)
    add_texts(asm, "Feudal Lords", "Feudal Lords", "unknown")
    asm.align(4)
    asm.label("songs")
    for file, number in SONGS.values():
        asm.words(f"{file}_start", f"{file}_tick", f"{file}_place", 0, number)
    for name, (crc, shift) in FILES.items():
        if zlib.crc32(files.get(name, b"")) != crc:
            raise GameError("not a supported release")
        _add_file(asm, name, files[name], shift)
    return asm.executable(CHIP_MEMORY)


def _add_file(asm: Assembler, name: str, data: bytes, shift: int) -> None:
    hook, tick, place = HOOK + shift, TICK + shift, PLACE + shift
    jump = JUMP + shift
    hook_end, jump_end = hook + len(HOOK_CODE), jump + len(JUMP_CODE)
    if data[hook:hook_end] != HOOK_CODE or data[jump:jump_end] != JUMP_CODE:
        raise GameError(f"unexpected code in {name}")
    asm.align(4)
    asm.label(f"{name}_start")
    asm.blob(data[:hook])
    asm.words(*[NOP] * (len(HOOK_CODE) // 2))
    asm.blob(data[hook_end:tick])
    asm.label(f"{name}_tick")
    asm.blob(data[tick:jump])
    asm.words(JMP, "jump", NOP)
    asm.blob(data[jump_end:place])
    asm.label(f"{name}_place")
    asm.blob(data[place:])


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, 0x4279, "jumped")
    asm.words(0x33FC, 0x0780, 0x00DF, 0xF09A)  # no sound interrupts
    asm.words(0x302D, 44, 0x5340, 0xE948)  # dtg_SndNum, 1 is the first
    asm.words(0x41F9, "songs", 0xD0C0, 0x23C8, "song")  # 16 bytes each
    asm.words(0x2E28, 12, 0x2050, CALL_A0, *RESTORE, RTS)

    asm.label("end_sound")
    asm.words(*SAVE, 0x41F9, 0x00DF, 0xF000, 0x7000, 0x317C, 0x000F, 0x0096)
    for register in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, register)
    asm.words(*RESTORE, RTS)

    asm.label("interrupt")
    asm.words(*SAVE, 0x2F0D, 0x2079, "song")
    asm.words(0x2268, 8, 0x2F11, 0x2068, 4, CALL_A0)  # keep the place in the song
    asm.words(0x241F, 0x2A5F, 0x2079, "song", 0x2268, 8, 0xB491)
    asm.branch(BHI, "song_ends")  # it went back
    asm.words(0x4A79, "jumped")
    asm.branch(BEQ, "tick_done")
    asm.label("song_ends")
    asm.words(0x4279, "jumped", 0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("tick_done")
    asm.words(*RESTORE, RTS)

    asm.label("jump")  # the code it replaces, and a note of it
    asm.words(0x2748, 0x36, 0x377C, 0x40, 0x30, 0x33FC, 1, "jumped", RTS)
    asm.label("jumped")
    asm.words(0)
    asm.label("song")
    asm.words(0, 0)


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
    write_info(target, source, "feudallords", SONGS)
    print(f"{target}: {len(module)} bytes, {len(SONGS)} songs")


if __name__ == "__main__":
    main()
