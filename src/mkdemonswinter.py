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
"""Build a DeliTracker/UADE custom module from Demon's Winter for the Amiga.

usage: mkdemonswinter.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (1995). OUTFILE is a DeliTracker custom module. By convention its
name ends in .cus.

The game has a player of its own, which writes to the sound chip itself. The module
takes that with the song, and links their addresses anew.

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
    BNE,
    CALL_A0,
    JSR,
    PAL_CLOCK,
    RESTORE,
    RTS,
    SAVE,
    add_header,
    add_servers,
    add_setup,
    add_texts,
)
from gameinfo import write_info

PROGRAM = "demon"
CONTENTS = 0x9F1939F7  # its CRC
CODE = range(0x1B2C, 0x2380)  # with the song
TABLES = range(0x4A18, 0x4F82)  # with the waves
VARIABLES = range(0xAFF8, 0xB0CC)
STOP, TICK = 0x1BAC, 0x1B3C
SONG, PASSES_DONE, PASSES, PLAYING = 0x4F7C, 0x4F7E, 0x4F80, 0xAFF8
REPEATS = 23  # how often the title screen plays it
SONG_TICKS = 2561  # until the next pass
FRAME = round(PAL_CLOCK / 60) - 1  # PAL clock; the US game counts NTSC frames


def read_program(source: Path) -> bytes:
    program = dict(adf_tree(next(read_disks(source)))).get(PROGRAM, b"")
    if zlib.crc32(program) != CONTENTS:
        raise GameError("not a supported release")
    return program


def build_module(program: bytes) -> bytes:
    asm = Assembler()
    add_header(asm, "Demon's Winter (Amiga, 1989), custom module", 1)
    add_setup(asm, FRAME)
    _add_player_functions(asm)
    add_servers(asm, ["unused_server"] * 4)
    asm.label("unused_server")
    asm.words(RTS)
    add_texts(asm, "Demon's Winter", "Demon's Winter", "unknown")
    _add_music(asm, program)
    return asm.executable(CHIP_MEMORY)


def _add_music(asm: Assembler, program: bytes) -> None:
    image, pointers = load_executable(program, 0)
    asm.align(2)
    for part in (CODE, TABLES, VARIABLES):
        at = part.start
        while at < part.stop:
            asm.label(f"game_{at:x}")
            if at in pointers:
                asm.words(f"game_{pointers[at]:x}")
                at += 4
            else:
                asm.blob(image[at : at + 2])
                at += 2


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, JSR, "silence", 0x33FC, SONG_TICKS, "ticks_left")
    asm.words(0x7000, 0x33C0, f"game_{SONG:x}", 0x33C0, f"game_{PASSES_DONE:x}")
    asm.words(0x33FC, REPEATS, f"game_{PASSES:x}", JSR, f"game_{STOP:x}")
    asm.words(0x33FC, 1, f"game_{PLAYING:x}", *RESTORE, RTS)
    asm.label("ticks_left")
    asm.words(0)

    asm.label("end_sound")
    asm.words(*SAVE, JSR, "silence", *RESTORE, RTS)

    asm.label("silence")
    asm.words(0x41F9, 0x00DF, 0xF000, 0x7000)
    asm.words(0x317C, 0x0780, 0x009A, 0x317C, 0x000F, 0x0096)
    for volume in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, volume)
    asm.words(RTS)

    asm.label("interrupt")
    asm.words(
        *SAVE, 0x2F0D, 0x43F9, "ticks_left"
    )  # a1: anything, the game keeps a4 there
    asm.words(JSR, f"game_{TICK:x}", 0x2A5F, 0x5379, "ticks_left")
    asm.branch(BNE, "tick_done")
    asm.words(0x33FC, SONG_TICKS, "ticks_left", 0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("tick_done")
    asm.words(*RESTORE, RTS)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        module = build_module(read_program(source))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(
        target,
        source,
        "demonswinter",
        ["title"],
        program=PROGRAM,
        start=STOP,
        tick=TICK,
    )
    print(f"{target}: {len(module)} bytes, 1 song")


if __name__ == "__main__":
    main()
