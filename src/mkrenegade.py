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
"""Build a DeliTracker custom module with the music of Renegade for the Amiga.

usage: mkrenegade.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (1966). OUTFILE is a DeliTracker custom module. By
convention its name ends in .cus.

The program only runs at one address, so the module takes the player with its song and
sounds, and links its addresses anew. They share memory with the game's effects, which
use the fourth voice, so those come along, silent.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks, u32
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

PROGRAM = "renegade"
CONTENTS = 0xF8B8B719  # its CRC
ADDRESS = 0x19800  # where the game puts its program
MUSIC = 0xA14C, 0x110DA  # the part of it to take
START, TICK = 0xA14C, 0xA29C
ALLOW_INTERRUPT = 0xA2A0  # has the chip ask for attention, which only the game gives
# Notes can look like addresses. In the score, a true one follows the command to jump.
SCORE, JUMP = range(0xAE80, 0xB4D4), 0x92
SONG_TICKS = 6555  # until all three voices start over
FRAME = PAL_CLOCK // 50


def read_program(source: Path) -> bytearray:
    program = dict(adf_tree(next(read_disks(source)))).get(PROGRAM, b"")
    if zlib.crc32(program) != CONTENTS:
        raise GameError("not a supported release")
    image, _ = load_executable(program, 0)
    return image


def build_module(image: bytearray) -> bytes:
    asm = Assembler()
    add_header(asm, "Renegade (Amiga, 1989), custom module", 1)
    add_setup(asm, FRAME)
    _add_player_functions(asm)
    add_servers(asm, ["unused_server"] * 4)
    asm.label("unused_server")
    asm.words(RTS)
    add_texts(asm, "Renegade", "Renegade", "Tim Follin")
    _add_music(asm, image)
    return asm.executable(CHIP_MEMORY)


def _add_music(asm: Assembler, image: bytearray) -> None:
    struct.pack_into(">H", image, ALLOW_INTERRUPT, 0x0080)
    at, end = MUSIC
    while at < end:
        asm.label(f"music_{at:x}")
        if _is_pointer(image, at):
            asm.words(f"music_{u32(image, at) - ADDRESS:x}")
            at += 4
        else:
            asm.blob(image[at : at + 1])
            at += 1


def _is_pointer(image: bytearray, at: int) -> bool:
    start, end = MUSIC
    if at % 2 or at >= SCORE.stop or not start <= u32(image, at) - ADDRESS < end:
        return False
    return at < SCORE.start or JUMP in image[at - 2 : at]


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, JSR, "silence", 0x33FC, SONG_TICKS, "ticks_left")
    asm.words(JSR, f"music_{START:x}", *RESTORE, RTS)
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
    asm.words(*SAVE, 0x2F0D, JSR, f"music_{TICK:x}", 0x2A5F, 0x5379, "ticks_left")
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
        target, source, "renegade", ["theme"], program=PROGRAM, start=START, tick=TICK
    )
    print(f"{target}: {len(module)} bytes, 1 song")


if __name__ == "__main__":
    main()
