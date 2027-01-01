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
"""Build a DeliTracker custom module with the title tune of The Kristal.

usage: mkkristal.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (0024, or 1194 from the US). OUTFILE is a DeliTracker custom
module. By convention its name ends in .cus.

The game loads its player, notes and sounds to a fixed address, so the module changes
the addresses in them. It also adds the end of the song, which the game repeats forever.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from itertools import pairwise
from pathlib import Path

from amigadisk import GameError, read_disks, u32
from amigahunk import CHIP_MEMORY, Assembler
from custom import (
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

# Addresses in the game
TICK, CODE_END = 0x6682, 0x684C
TABLES = range(0x68CC, 0x68F4, 4), range(0x693C, 0x6958, 4)  # of addresses
TRACKS = 0x68F4, 0x6906, 0x6918, 0x6928  # each starts with the place reached
STATE = 0x6980
END = 0x12392  # of the last sound
CONTENTS = 0x34D68B6F  # the CRC of all that
FIRST_CODE = bytes.fromhex("2c7c00dff0a041f9")
ADDRESS_OPCODES = {
    *(0x41F9, 0x43F9, 0x45F9, 0x47F9, 0x49F9, 0x4BF9),  # lea
    *(0x1039, 0x3039, 0x13C0, 0x33C0, 0x2D7C),  # move
}

VOLUMES = (50, 50, 40, 40)  # set by the game's start
SONG_TICKS = 7680  # until all four voices start over together
FRAME = 14209  # the timer's value for a screen of 313 lines


def read_music(source: Path) -> bytes:
    disk = next(read_disks(source))
    start = disk.find(FIRST_CODE)
    music = bytearray(disk[start : start + END - TICK])
    if start < 0:
        raise GameError("not a supported release")
    shift = u32(music, len(FIRST_CODE)) - TABLES[1].start  # the US release loads higher
    for at in _address_places(music):
        struct.pack_into(">I", music, at - TICK, u32(music, at - TICK) - shift)
    if zlib.crc32(music) != CONTENTS:
        raise GameError("not a supported release")
    return bytes(music)


def _address_places(music: bytes) -> list[int]:
    places = [at for table in TABLES for at in table]
    for at in range(TICK, CODE_END, 2):
        opcode = struct.unpack_from(">H", music, at - TICK)[0]
        if (
            opcode in ADDRESS_OPCODES
            and music[at + 2 - TICK : at + 4 - TICK] == b"\0\0"
        ):
            places.append(at + 2)
    return places


def build_module(music: bytes) -> bytes:
    asm = Assembler()
    add_header(asm, "The Kristal (Amiga, 1989), custom module", 1)
    add_setup(asm, FRAME)
    _add_player_functions(asm)
    add_servers(asm, ["unused_server"] * 4)
    asm.label("unused_server")
    asm.words(RTS)
    add_texts(asm, "The Kristal", "The Kristal", "Giulio Zicchi")
    asm.align(4)
    _add_music(asm, music)
    return asm.executable(CHIP_MEMORY)


def _add_music(asm: Assembler, music: bytes) -> None:
    addresses = {at: u32(music, at - TICK) for at in _address_places(music)}
    labels = {TICK, *addresses.values()}
    edges = sorted({*labels, *addresses, *(at + 4 for at in addresses), END})
    for at, end in pairwise(edges):
        if at in labels:
            asm.label(f"music_{at:x}")
        if at in addresses:
            asm.words(f"music_{addresses[at]:x}")
        else:
            asm.blob(music[at - TICK : end - TICK])


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, JSR, "silence", 0x33FC, SONG_TICKS, "ticks_left")
    for channel, volume in enumerate(VOLUMES):
        asm.words(0x317C, volume, 0xA8 + 16 * channel)
    asm.words(0x41F9, f"music_{STATE:x}", 0x7005)  # back to the song's start
    asm.label("clear_next")
    asm.words(0x4298, 0x51C8, 0xFFFC)
    for track in TRACKS:
        asm.words(0x4279, f"music_{track:x}")
    asm.words(*RESTORE, RTS)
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
        module = build_module(read_music(source))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, source, "kristal", ["title"], tick=TICK)
    print(f"{target}: {len(module)} bytes, 1 song")


if __name__ == "__main__":
    main()
