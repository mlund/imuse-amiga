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
"""Build a DeliTracker custom module from The Munsters for the Amiga.

usage: mkmunsters.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (1265). OUTFILE is a DeliTracker custom module, played by the
game's own code. By convention its name ends in .cus.

The player switches a voice off for each note, and asks a timer to switch it on again
5 ms later. DeliTracker has one timer, so the module's runs four times for each picture:
once for the player, and the next for the voices.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from itertools import accumulate
from pathlib import Path

from amigadisk import GameError, read_disks, u32
from amigahunk import CHIP_MEMORY, Assembler
from custom import (
    BEQ,
    BNE,
    BRA,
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

# On the disk, which has no file system. The program is in the format of the Atari ST.
PROGRAM, MUSIC = 0x82A00, 0x5AC00
MUSIC_BYTES, MUSIC_CRC = 0x6B74, 0xB0C6402B
PROGRAM_HEADER, PROGRAM_ID, PROGRAM_CRC = 28, 0x601A, 0x4F13674C

# In memory, where the program loads at 0
SONG = 0x2F000
PLAYER = range(0x8D42, 0x90B0)
START, TICK, PLAYING = 0x8D46, 0x8DC0, 0x8DAC
SWITCHED_OFF = 0x90A8  # a voice, in this tick
SET_TIMER = 0x902C
INSTRUMENTS = range(0x9068, 0x90A8, 16)
OUTSIDE = {0x272: "music_on", 0x9332: "effect"}  # variables of the rest of the game

TICKS_PER_FRAME = 4
TIMER = 313 * 227 // 5 // TICKS_PER_FRAME  # a PAL picture, in the timer's units
VOICES = 3
SONGS = ("main",)


def read_game(source: Path) -> tuple[bytes, dict[int, int], bytes]:
    """Return the program, the pointers in it, and the song with its samples."""
    disk = next(read_disks(source))
    music = disk[MUSIC : MUSIC + MUSIC_BYTES]
    kind, size = struct.unpack_from(">HI", disk, PROGRAM)
    start = PROGRAM + PROGRAM_HEADER
    program = disk[start : start + size]
    if (
        kind != PROGRAM_ID
        or zlib.crc32(program) != PROGRAM_CRC
        or zlib.crc32(music) != MUSIC_CRC
    ):
        raise GameError("not a supported release")
    places = _read_relocations(disk, start + size)
    return program, {at: u32(program, at) for at in places}, music


def _read_relocations(disk: bytes, at: int) -> list[int]:
    """Return where the program has pointers: the first, then steps of a byte."""
    steps, step = [u32(disk, at)], 0
    for byte in disk[at + 4 : disk.index(0, at + 4)]:
        step += 254 if byte == 1 else byte
        if byte != 1:
            steps.append(step)
            step = 0
    return list(accumulate(steps))


def build_module(program: bytes, pointers: dict[int, int], music: bytes) -> bytes:
    asm = Assembler()
    add_header(asm, "The Munsters (Amiga, 1989), custom module", len(SONGS))
    add_setup(asm, TIMER - 1)
    _add_functions(asm)
    add_servers(asm, ["no_interrupt"] * 4)
    add_texts(asm, "The Munsters", "The Munsters", "Ben Daglish")
    asm.align(4)
    _add_player(asm, program, pointers)
    _add_music(asm, program, music)
    return asm.executable(CHIP_MEMORY)


def _at(address: int) -> str:
    return f"game {address:x}"


def _add_player(asm: Assembler, program: bytes, pointers: dict[int, int]) -> None:
    code = bytearray(program)
    struct.pack_into(">H", code, SET_TIMER, RTS)  # the module's timer does this
    labels = {at: OUTSIDE.get(to, _at(to)) for at, to in pointers.items()}
    labels |= {at: _at(u32(program, at)) for at in INSTRUMENTS}
    labels[program.index(struct.pack(">I", SONG), PLAYER.start)] = _at(SONG)
    at = PLAYER.start
    while at < PLAYER.stop:
        asm.label(_at(at))
        if at in labels:
            asm.words(labels[at])
            at += 4
        else:
            asm.blob(code[at : at + 2])
            at += 2
    asm.label("music_on")
    asm.words(0xFF00)
    asm.label("effect")
    asm.words(0)


def _add_music(asm: Assembler, program: bytes, music: bytes) -> None:
    samples = sorted({u32(program, at) for at in INSTRUMENTS})
    at = SONG
    for stop in (*samples, SONG + len(music)):
        asm.label(_at(at))
        asm.blob(music[at - SONG : stop - SONG])
        at = stop


def _add_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(0x33FC, 0x0780, 0x00DF, 0xF09A)  # no audio interrupts
    asm.words(0x4279, _at(PLAYING), 0x4279, _at(SWITCHED_OFF))
    asm.words(0x33FC, 1, "countdown", RTS)

    asm.label("end_sound")
    asm.words(0x33FC, (1 << VOICES) - 1, 0x00DF, 0xF096)
    for voice in range(VOICES):
        asm.words(0x4279, 0x00DF, 0xF0A8 + 16 * voice)
    asm.label("no_interrupt")
    asm.words(RTS)

    asm.label("interrupt")
    asm.words(*SAVE, 0x5379, "countdown")
    asm.branch(BEQ, "play")
    asm.words(0x4A79, _at(SWITCHED_OFF))
    asm.branch(BEQ, "done")
    asm.words(0x4279, _at(SWITCHED_OFF))
    asm.words(0x33FC, 0x8000 | (1 << VOICES) - 1, 0x00DF, 0xF096)
    asm.branch(BRA, "done")

    asm.label("play")
    asm.words(0x33FC, TICKS_PER_FRAME, "countdown")
    asm.words(0x4A79, _at(PLAYING))
    asm.branch(BNE, "tick")
    asm.words(JSR, _at(START))  # the game repeats the song in this way too
    asm.label("tick")
    asm.words(JSR, _at(TICK), 0x4A79, _at(PLAYING))
    asm.branch(BNE, "done")
    asm.words(0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("done")
    asm.words(*RESTORE, RTS)
    asm.label("countdown")
    asm.words(0)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        module = build_module(*read_game(source))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(
        target,
        source,
        "munsters",
        SONGS,
        program=PROGRAM,
        music=MUSIC,
        code=PLAYER,
        start=START,
        tick=TICK,
    )
    print(f"{target}: {len(module)} bytes, {len(SONGS)} song")


if __name__ == "__main__":
    main()
