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
"""Build a DeliTracker custom module with the music of Moebius for the Amiga.

usage: mkmoebius.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (1385). OUTFILE is a DeliTracker custom module, played by the
game's own code. By convention its name ends in .cus.

The game has 31 pieces, many of them only seconds long. They have no names, so each goes
by the game's number for it, and the longest come first.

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

PROGRAM, MUSIC = "moebius.ago", "music.slb"
CONTENTS = 0x63BF6383  # CRC of these files

LONGEST_FIRST = (5, 6, 20, 9, 1, 10, 2, 3, 4, 21, 26, 17, 11, 19, 7, 18, 22, 23, 28, 24)
LONGEST_FIRST += (15, 0, 13, 14, 8, 30, 29, 27, 16, 12, 25)

# In the music's file
SONG_COUNT, OFFSETS, SONGS = 8, 10, 74

# Where things are in the game's program
START, TICK, IS_PLAYING = 0x13AF6, 0x13B46, 0x138A6
TIME = 0x160BC  # returns it, in the player's unit
BLOCKS = (
    range(0x12C1A, 0x12C42),
    range(0x1373A, 0x13D4C),
    range(0x14298, 0x144C6),
    range(0x1610E, 0x1611C),
    range(0x18020, 0x18104),  # the compiler's arithmetic
    range(0x1D13C, 0x1D16C),  # the pitches
)
WAVE_POINTERS = 0x17C34  # of three
WAVES = ((0x1D16D, 18), (0x1D17F, 54), (0x1D1B5, 108))
NOISE_BYTES = 512  # made by the game as it starts, from the time of day
SCALE = 1 << 22

# A channel always plays a wave: at first the shortest, silently
SILENT_PERIOD = 250

# The game keeps its variables around an address in a6. These are relative to that.
A6 = 0x20460
VARIABLES = range(-0x333C, 0x88)
LOCK = -0x333C  # keeps the player from calling itself
SONG_DATA, SONG_TABLE, REPEATED, SOUND_ON = -0x20, -0x14, 0x7E, 0x82

RATE = 200  # of the player's clock, per second
FRAME = PAL_CLOCK // RATE
SET_A6 = (0x4DF9, f"game_{A6:x}")


def read_files(source: Path) -> dict[str, bytes]:
    files = dict(adf_tree(next(read_disks(source))))
    names = (PROGRAM, MUSIC)
    if zlib.crc32(b"".join(files.get(name, b"") for name in names)) != CONTENTS:
        raise GameError("not a supported release")
    return {name: files[name] for name in names}


def build_module(files: dict[str, bytes]) -> bytes:
    image, pointers = load_executable(files[PROGRAM], 0)
    music = files[MUSIC]
    asm = Assembler()
    add_header(asm, "Moebius (Amiga, 1988), custom module", len(LONGEST_FIRST))
    add_setup(asm, FRAME)
    _add_player_functions(asm)
    add_servers(asm, ["not_used"] * 4)
    add_texts(asm, "Moebius", "Moebius", "unknown")
    asm.align(2)
    _add_program(asm, bytes(image), pointers)

    variables = bytearray(len(VARIABLES))
    variables[LOCK - VARIABLES.start] = image[A6 + LOCK]
    table = music[SONG_COUNT:SONGS]
    at = SONG_TABLE - VARIABLES.start
    variables[at : at + len(table)] = table
    at = SONG_DATA - VARIABLES.start
    asm.blob(variables[:at])
    asm.words("song_data")
    asm.blob(variables[at + 4 : -VARIABLES.start])
    asm.label(f"game_{A6:x}")
    asm.blob(variables[-VARIABLES.start :])
    asm.label("song_data")
    asm.blob(music[SONGS:])
    for i, (at, size) in enumerate(WAVES):
        asm.align(2)
        asm.label(f"wave_{i}")
        asm.blob(image[at : at + size])
    asm.label("noise")
    asm.blob(_make_noise())
    return asm.executable(CHIP_MEMORY)


def _make_noise() -> bytes:
    """Make noise by the game's own sums. It differs each time in the game."""
    state, noise = 1, bytearray()
    for _ in range(NOISE_BYTES):
        state = (state * 0x6D25 + 1) & 0xFFFFFFFF
        noise.append((state & 0x3FFFFFFF) // SCALE)
    return bytes(noise)


def _add_program(asm: Assembler, image: bytes, pointers: dict[int, int]) -> None:
    """Add the player, with its addresses made to fit."""
    waves = range(WAVE_POINTERS, WAVE_POINTERS + 4 * len(WAVES), 4)

    def name(target: int) -> str:
        if target == TIME:
            return "get_time"
        if target == A6 or target in waves or any(target in block for block in BLOCKS):
            return f"game_{target:x}"
        return "not_used"  # not to play music

    inside = {at: to for at, to in pointers.items() if any(at in b for b in BLOCKS)}
    labels = {START, TICK, IS_PLAYING, *inside.values()}
    for block in BLOCKS:
        at = block.start
        while at < block.stop:
            if at in labels:
                asm.label(f"game_{at:x}")
            if at in inside:
                asm.words(name(inside[at]))
            else:
                asm.blob(image[at : at + 2])
            at += 4 if at in inside else 2
    for i, at in enumerate(waves):
        asm.label(f"game_{at:x}")
        asm.words(f"wave_{i}")


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, JSR, "silence")
    for channel in range(4):
        wave, size = ("noise", NOISE_BYTES) if channel == 3 else ("wave_0", WAVES[0][1])
        asm.words(0x217C, wave, 0xA0 + 16 * channel)
        asm.words(0x317C, size // 2, 0xA4 + 16 * channel)
        asm.words(0x317C, SILENT_PERIOD, 0xA6 + 16 * channel)
    asm.words(0x317C, 0x800F, 0x0096)
    asm.words(0x302D, 44, 0x43F9, "songs", 0x7200, 0x1231, 0xFF, 0x23C1, "song")
    asm.words(0x23FC, 0, 1, "time")  # not 0, which the player waits for to pass
    asm.words(
        *SET_A6,
        0x1D7C,
        0xFF,
        SOUND_ON,
        0x2D7C,
        0xFFFF,
        0xFFFF,
        REPEATED,
        JSR,
        "start_song",
        *RESTORE,
        RTS,
    )
    asm.label("songs")
    asm.blob(bytes(LONGEST_FIRST))
    asm.align(2)
    asm.label("song")
    asm.words(0, 0)
    asm.label("time")
    asm.words(0, 0)

    asm.label("start_song")
    asm.words(0x2F39, "song", JSR, f"game_{START:x}", 0x588F, RTS)
    asm.label("get_time")
    asm.words(0x2039, "time")
    asm.label("not_used")
    asm.words(RTS)

    asm.label("end_sound")
    asm.words(*SAVE, JSR, "silence", *RESTORE, RTS)

    asm.label("silence")
    asm.words(0x41F9, 0x00DF, 0xF000, 0x7000)
    asm.words(0x317C, 0x0780, 0x009A, 0x317C, 0x000F, 0x0096)
    for volume in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, volume)
    asm.words(RTS)

    asm.label("interrupt")
    asm.words(*SAVE, *SET_A6, 0x52B9, "time", JSR, f"game_{TICK:x}")
    asm.words(JSR, f"game_{IS_PLAYING:x}", 0x4A00)
    asm.branch(BNE, "tick_done")
    asm.words(0x206D, 92, CALL_A0, *SET_A6, JSR, "start_song")  # dtg_SongEnd
    asm.label("tick_done")
    asm.words(*RESTORE, RTS)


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
        "moebius",
        [f"song {number}" for number in LONGEST_FIRST],
        program=PROGRAM,
        code=list(BLOCKS),
        start=START,
        tick=TICK,
        data_register_a6=A6,
    )
    print(f"{target}: {len(module)} bytes, {len(LONGEST_FIRST)} songs")


if __name__ == "__main__":
    main()
