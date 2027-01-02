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
"""Build a DeliTracker custom module with the music of Wild Cup Soccer.

usage: mkwildcup.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (0229). OUTFILE is a DeliTracker custom module. By convention its
name ends in .cus.

The program is not packed, and has the player, the songs and the instruments in one
piece. The module has the same, with the addresses of the instruments changed. The
player takes over the sound interrupt from the system; here DeliTracker calls its
routine instead.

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
    BCS,
    BEQ,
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

# The part on the disk, and where the program has it in memory
START, SIZE, CRC = 0x3FC42, 0x17D74, 0xE7709591
LOAD = 0xD5B2

# Addresses in the program
EFFECTS, INSTRUMENTS = 0xD5B2, 0xD5F8
INIT, PLAY, VOLUME, IS_IDLE, TICK = 0xD6EC, 0xD6F0, 0xD6FC, 0xD708, 0xD70C
INTERRUPT = 0xD79C
PLACE = 0xDD28  # of the second voice in its list of patterns; the first may be idle

# (song, speed). The game has a slower speed for NTSC machines, and never plays the last
# three, so their speed is a guess.
SONGS = {
    "song 1": (9, 19),
    "song 2": (8, 17),
    "song 3": (1, 14),
    "song 4": (0, 16),
    "jingle 1": (5, 16),
    "jingle 2": (7, 24),
    "jingle 3": (6, 15),
    "unused song": (3, 16),
    "unused jingle 1": (4, 16),
    "unused jingle 2": (2, 16),
}

NOP = 0x4E71
# What the player does with the system's interrupts: place, old code, new code
PATCHES = (
    (0xD79E, (0x46FC, 0x2700), (NOP, NOP)),
    (0xD818, (0x4E73,), (RTS,)),
    (0xD832, (0x23FA, 0x04AE, 0x0000, 0x0070), (NOP,) * 4),
    (0xD888, (0x24B9, 0x0000, 0x0070), (NOP,) * 3),
    (0xD892, (0x23CA, 0x0000, 0x0070), (NOP,) * 3),
)

FRAME = 14209  # the timer's value for a screen of 313 lines


def build_module(disk: bytes) -> bytes:
    data = bytearray(disk[START : START + SIZE])
    if zlib.crc32(data) != CRC:
        raise GameError("not a supported release")
    for at, old, new in PATCHES:
        place = slice(at - LOAD, at - LOAD + 2 * len(old))
        if data[place] != struct.pack(f">{len(old)}H", *old):
            raise GameError(f"unexpected code at {at:#x}")
        data[place] = struct.pack(f">{len(new)}H", *new)

    asm = Assembler()
    add_header(asm, "Wild Cup Soccer (Amiga, 1994), custom module", len(SONGS))
    add_setup(asm, FRAME)
    _add_player_functions(asm)
    add_servers(asm, ["audio_server"] * 4)
    asm.label("audio_server")
    asm.words(JSR, f"at_{INTERRUPT:x}", RTS)
    add_texts(asm, "Wild Cup Soccer", "Wild Cup Soccer", "Steve Morgan")
    asm.align(4)
    asm.label("songs")
    for song in SONGS.values():
        asm.words(*song)
    labels = (EFFECTS, INSTRUMENTS, INIT, PLAY, VOLUME, IS_IDLE, TICK, INTERRUPT, PLACE)
    add_parts(asm, {LOAD: bytes(data)}, _sample_addresses(), labels)
    asm.align(2)
    return asm.executable(CHIP_MEMORY)


def _sample_addresses() -> set[int]:
    """Return where the instruments have the start of a sample and of its loop."""
    effects = {EFFECTS + 14 * i + at for i in range(5) for at in (2, 8)}
    return effects | {INSTRUMENTS + 24 * i + at for i in range(10) for at in (12, 18)}


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, 0x302D, 44, 0x5340, 0x3F00)  # dtg_SndNum, 1 is the first
    asm.words(0x41F9, f"at_{INSTRUMENTS:x}", 0x43F9, f"at_{EFFECTS:x}")
    asm.words(JSR, f"at_{INIT:x}", 0x7040, JSR, f"at_{VOLUME:x}")
    asm.words(0x301F, 0xE548, 0x41F9, "songs", 0xD0C0)  # 4 bytes each
    asm.words(0x3018, 0x3210, JSR, f"at_{PLAY:x}", *RESTORE, RTS)

    asm.label("end_sound")
    asm.words(*SAVE, 0x41F9, 0x00DF, 0xF000, 0x7000)
    asm.words(0x317C, 0x0780, 0x009A, 0x317C, 0x000F, 0x0096)
    for register in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, register)
    asm.words(*RESTORE, RTS)

    asm.label("interrupt")
    asm.words(*SAVE, 0x2F0D, 0x2F39, f"at_{PLACE:x}")
    asm.words(JSR, f"at_{TICK:x}", 0x241F, 0x2A5F)  # d2: the place before
    asm.words(0x2039, f"at_{PLACE:x}", 0xB082)  # a jump back ends a song
    asm.branch(BCS, "song_ends")
    asm.words(JSR, f"at_{IS_IDLE:x}", 0x4A00)  # and idle voices a jingle
    asm.branch(BEQ, "tick_done")
    asm.label("song_ends")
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
    write_info(target, source, "wildcupsoccer", SONGS)
    print(f"{target}: {len(module)} bytes, {len(SONGS)} songs")


if __name__ == "__main__":
    main()
