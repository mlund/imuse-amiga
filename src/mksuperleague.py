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
"""Build a DeliTracker custom module from European Superleague.

usage: mksuperleague.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (0868). OUTFILE is a DeliTracker custom module. By convention its
name ends in .cus.

The game keeps its tune in one file with the player, which runs at any address. The
module has that as it is. The game loads it for the title screen, but seems never to
start it.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from pathlib import Path

from amigadisk import GameError, read_disks
from amigahunk import CHIP_MEMORY, Assembler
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

TITLE = "European Superleague"
SONGS = ("Title",)

# The file "MUSIC" without its header. The disk has no file system that we know
MUSIC = range(0xB022A, 0xB91E2)
MUSIC_CRC = 0xB88556F7

# Places in it
START, TICK, STOP = 0, 4, 8
VARIABLES = range(0x6CE, 0x746)
PLAYING = 0x6D1

FRAME = round(PAL_CLOCK * 313 * 227 / 3546895)  # the display's, a bit over 1/50 s
INTERRUPTS = 0x00DF, 0xF09A


def read_music(source: Path) -> bytes:
    disk = next(read_disks(source))
    music = disk[MUSIC.start : MUSIC.stop]
    if zlib.crc32(music) != MUSIC_CRC:
        raise GameError("not a supported release")
    return music


def build_module(music: bytes) -> bytes:
    asm = Assembler()
    add_header(asm, f"{TITLE} (Amiga, 1990), custom module", len(SONGS))
    add_setup(asm, FRAME)
    _add_player_functions(asm)
    add_servers(asm, ["unused_server"] * 4)
    add_texts(asm, TITLE, TITLE, "unknown")
    asm.label("fresh_variables")
    asm.blob(music[VARIABLES.start : VARIABLES.stop])
    asm.align(4)
    places = {
        START: "start",
        TICK: "tick",
        STOP: "stop",
        VARIABLES.start: "variables",
        PLAYING: "playing",
    }
    done = 0
    for at, name in places.items():
        asm.blob(music[done:at])
        asm.label(name)
        done = at
    asm.blob(music[done:])
    return asm.executable(CHIP_MEMORY)


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE)
    # Left on, the audio interrupts would never stop: nothing here answers them
    asm.words(0x33FC, 0x0780, *INTERRUPTS)
    # The player resets only some of them, as the game loads it afresh
    asm.words(0x41F9, "fresh_variables", 0x43F9, "variables")
    asm.words(0x7000 | (len(VARIABLES) // 2 - 1), 0x32D8, 0x51C8, 0xFFFC)
    asm.words(0x4279, "ended", JSR, "start", *RESTORE, RTS)

    asm.label("end_sound")  # the player goes silent at the next tick
    asm.words(*SAVE, JSR, "stop", JSR, "tick", *RESTORE)
    asm.label("unused_server")
    asm.words(RTS)

    asm.label("interrupt")
    asm.words(*SAVE, 0x2F0D, JSR, "tick", 0x2A5F)
    asm.words(0x1039, "playing", 0x8039, "ended")
    asm.branch(BNE, "tick_done")
    asm.words(0x50F9, "ended", 0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("tick_done")
    asm.words(*RESTORE, RTS)
    asm.label("ended")
    asm.words(0)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        module = build_module(read_music(source))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(
        target,
        source,
        "superleague",
        SONGS,
        music=MUSIC,
        start=MUSIC.start + START,
        tick=MUSIC.start + TICK,
        stop=MUSIC.start + STOP,
    )
    print(f"{target}: {len(module)} bytes, {len(SONGS)} song")


if __name__ == "__main__":
    main()
