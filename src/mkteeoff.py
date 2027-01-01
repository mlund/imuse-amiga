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
"""Extract the tune of Tee Off! as a custom module.

usage: mkteeoff.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (1710). OUTFILE is a DeliTracker custom module. By convention its
name ends in .cus.

The score is laid out like a tracker's, but its header and commands are not those of any
format that UADE knows. So the module takes the game's player along.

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

PROGRAM = "teeoff"
CONTENTS = 0xA1F890F7  # its CRC
MUSIC = range(0x21ED4, 0x28350)  # player, score, samples and variables
START, TICK = 0x21ED4, 0x220A8
SCORE = 0x225DE
TAKE_INTERRUPT = 0x21FF8  # the end of START: DeliTracker calls the player instead
SILENCE = 0x22068  # STOP, after it gives the interrupt back
POSITION = 0x28340  # in the song, from 1; lower again when the song repeats
FRAME = PAL_CLOCK // 50 - 1
BLS = 0x6300


def read_program(source: Path) -> bytes:
    program = dict(adf_tree(next(read_disks(source)))).get(PROGRAM, b"")
    if zlib.crc32(program) != CONTENTS:
        raise GameError("not a supported release")
    return program


def build_module(program: bytes) -> bytes:
    asm = Assembler()
    add_header(asm, "Tee Off! (Amiga, 1991), custom module", 1)
    add_setup(asm, FRAME)
    _add_player_functions(asm)
    add_servers(asm, ["unused_server"] * 4)
    asm.label("unused_server")
    asm.words(RTS)
    add_texts(asm, "Tee Off!", "Tee Off!", "unknown")
    _add_music(asm, program)
    return asm.executable(CHIP_MEMORY)


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, JSR, f"game_{START:x}", *RESTORE)
    # The game leaves the audio interrupts off. In UADE they are on and would never end
    asm.words(0x33FC, 0x0780, 0x00DF, 0xF09A, RTS)

    asm.label("end_sound")
    asm.words(JSR, f"game_{SILENCE:x}", RTS)

    asm.label("interrupt")
    asm.words(*SAVE, 0x2F0D, 0x2F39, f"game_{POSITION:x}")  # push a5, position
    asm.words(JSR, f"game_{TICK:x}", 0x201F, 0x2A5F)  # pull d0, a5
    asm.words(0xB0B9, f"game_{POSITION:x}")
    asm.branch(BLS, "tick_done")
    asm.words(0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("tick_done")
    asm.words(*RESTORE, RTS)


def _add_music(asm: Assembler, program: bytes) -> None:
    image, pointers = load_executable(program, 0)
    struct.pack_into(">H", image, TAKE_INTERRUPT, RTS)
    asm.align(4)
    at = MUSIC.start
    while at < MUSIC.stop:
        asm.label(f"game_{at:x}")
        if at in pointers:
            asm.words(f"game_{pointers[at]:x}")
            at += 4
        else:
            asm.blob(image[at : at + 2])
            at += 2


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
        "teeoff",
        ["Title"],
        program=PROGRAM,
        start=START,
        tick=TICK,
        score=SCORE,
    )
    print(f"{target}: {len(module)} bytes, 1 song")


if __name__ == "__main__":
    main()
