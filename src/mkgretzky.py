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
"""Build a DeliTracker custom module with the title song of Wayne Gretzky Hockey II.

usage: mkgretzky.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (1317). OUTFILE is a DeliTracker custom module, played by the
game's own code. By convention its name ends in .cus.

The game loads its player from a file, which the module takes as it is. Only what it
asks of the hardware's timer and interrupts goes through DeliTracker instead.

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
    BNE,
    CALL_A0,
    JSR,
    RESTORE,
    RTS,
    SAVE,
    add_header,
    add_servers,
    add_setup,
    add_texts,
)
from gameinfo import write_info

PLAYER, SCORE, SOUNDS = "tzone_42", "title_song.score", "title_song.snds"
CONTENTS = 0xB40F2928  # CRC of these files

# Where things are in the player
SET_CHANNELS, INIT, INIT_SCORE, PLAY_SCORE = 0x470, 0x4AA, 0x544, 0x580
TAKE_INTERRUPTS = 0x516  # the last thing INIT does
SEQUENCER, VOLUMES, SOUND_PLAYED = 0x632, 0xA56, 0x848
CHANNELS, TIMER, PLAYING = 0xCF8, 0xE54, 0xE64
COUNTDOWN, TICKS = 0xE68, 0xE6A  # of the timer, for each step of the score
CODE = (SET_CHANNELS, INIT, INIT_SCORE, PLAY_SCORE, SEQUENCER, SOUND_PLAYED, VOLUMES)
LABELS = (*CODE, CHANNELS, TIMER, PLAYING, COUNTDOWN, TICKS)

FULL_VOLUME, ALL_CHANNELS = 0xFF, 0xF
DEFAULT_TIMER = 14187  # until the score sets its own
SAVE_ALL, RESTORE_ALL = (0x48E7, 0xFFFE), (0x4CDF, 0x7FFF)


def read_files(source: Path) -> dict[str, bytes]:
    files = dict(adf_tree(next(read_disks(source))))
    names = (PLAYER, SCORE, SOUNDS)
    if zlib.crc32(b"".join(files.get(name, b"") for name in names)) != CONTENTS:
        raise GameError("not a supported release")
    return {name: files[name] for name in names}


def build_module(files: dict[str, bytes]) -> bytes:
    asm = Assembler()
    add_header(asm, "Wayne Gretzky Hockey II (Amiga, 1991), custom module", 1)
    add_setup(asm, DEFAULT_TIMER)
    _add_player_functions(asm)
    _add_interrupts(asm)
    add_texts(
        asm,
        "Wayne Gretzky Hockey II",
        "Wayne Gretzky Hockey II",
        "Julian LeFay & Don Lewis",
    )

    player = bytearray(files[PLAYER])
    struct.pack_into(">H", player, TAKE_INTERRUPTS, RTS)
    places = sorted(LABELS)
    asm.align(2)
    asm.blob(player[: places[0]])
    for at, end in zip(places, (*places[1:], len(player)), strict=True):
        asm.label(f"game_{at:x}")
        asm.blob(player[at:end])
    for name in (SCORE, SOUNDS):
        asm.align(2)
        asm.label(name)
        asm.blob(files[name])
    asm.align(2)
    return asm.executable(CHIP_MEMORY)


def _at(address: int) -> str:
    return f"game_{address:x}"


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, JSR, "silence", 0x4279, _at(PLAYING))
    asm.words(JSR, _at(INIT), 0x7000 | ALL_CHANNELS, JSR, _at(SET_CHANNELS))
    asm.words(0x41F9, SCORE, 0x43F9, SOUNDS, 0x323C, FULL_VOLUME)  # a0, a1, d1
    asm.words(JSR, _at(INIT_SCORE))
    asm.words(0x3B79, _at(TIMER), 54, 0x206D, 100, CALL_A0)  # dtg_Timer, dtg_SetTimer
    asm.words(0x7001, JSR, _at(PLAY_SCORE), *RESTORE, RTS)  # once

    asm.label("end_sound")
    asm.words(*SAVE, JSR, "silence", *RESTORE, RTS)

    asm.label("silence")
    asm.words(0x41F9, 0x00DF, 0xF000, 0x7000)
    asm.words(0x317C, 0x0780, 0x009A, 0x317C, 0x000F, 0x0096)
    for volume in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, volume)
    asm.words(RTS)


def _add_interrupts(asm: Assembler) -> None:
    asm.label("interrupt")
    asm.words(*SAVE, 0x4A79, _at(PLAYING))
    asm.branch(BEQ, "tick_done")
    asm.words(0x5379, _at(COUNTDOWN))
    asm.branch(BNE, "same_step")
    asm.words(0x33F9, _at(TICKS), _at(COUNTDOWN), JSR, _at(SEQUENCER))
    asm.label("same_step")
    asm.words(0x4BF9, _at(CHANNELS), JSR, _at(VOLUMES), 0x4A79, _at(PLAYING))
    asm.branch(BNE, "tick_done")
    asm.words(*RESTORE, *SAVE, 0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("tick_done")
    asm.words(*RESTORE, RTS)

    add_servers(asm, ["sound_played"] * 4)
    asm.label("sound_played")
    asm.words(*SAVE_ALL, 0x41F9, 0x00DF, 0xF000)
    asm.words(0x3C28, 0x1E, 0xCC68, 0x1C, 0xCC7C, 0x0780, 0x3146, 0x9C, 0xEE4E)
    asm.words(0x4BF9, _at(CHANNELS), JSR, _at(SOUND_PLAYED))
    asm.words(*RESTORE_ALL, RTS)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        module = build_module(read_files(source))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(
        target,
        source,
        "gretzky2",
        ["title"],
        program=PLAYER,
        init=INIT,
        start=INIT_SCORE,
        tick=SEQUENCER,
    )
    print(f"{target}: {len(module)} bytes, 1 song")


if __name__ == "__main__":
    main()
