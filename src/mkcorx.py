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
"""Build a DeliTracker custom module with the music of Corx.

usage: mkcorx.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (0930). OUTFILE is a DeliTracker custom module. By convention its
name ends in .cus.

The disk has no files: the title screen's player, its song and the game's songs are at
fixed places. The game itself has a copy of the same player. The module uses the title
screen's for all songs, and changes the addresses in it, as it is made to run at one
place in memory.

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
    BHI,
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
    find_addresses,
)
from gameinfo import write_info

# The parts on the disk: start, size and CRC
PLAYER = (0x714, 0xAF8, 0x3B6A1BE7)
TITLE_MUSIC = (0xF200, 0x1858E, 0x6A3D97FC)
GAME_MUSIC = (0xA673E, 0x25BFA, 0x1F6FD697)
# The songs: where they start and end in the list of patterns
SONGS = {
    "title": (TITLE_MUSIC, 0, 14),
    "game 1": (GAME_MUSIC, 0, 48),
    "game 2": (GAME_MUSIC, 20, 48),
    "game 3": (GAME_MUSIC, 21, 48),
    "game 4": (GAME_MUSIC, 38, 48),
}

# Addresses in the player
LOAD, TICK, POSITION, MUSIC = 0x61314, 0x615B2, 0x61C74, 0x62A08
FIRST, LAST = 0x61386, 0x6138E  # values in its code
NOT_AN_ADDRESS = 0x614BC

FRAME = 14209  # the timer's value for a screen of 313 lines


def _cut(disk: bytes, part: tuple[int, int, int]) -> bytes:
    start, size, crc = part
    data = disk[start : start + size]
    if zlib.crc32(data) != crc:
        raise GameError("not a supported release")
    return data


def build_module(disk: bytes) -> bytes:
    asm = Assembler()
    add_header(asm, "Corx (Amiga, 1992), custom module", len(SONGS))
    add_setup(asm, FRAME)
    _add_player_functions(asm)
    add_servers(asm, ["unused_server"] * 4)
    asm.label("unused_server")
    asm.words(RTS)
    add_texts(asm, "Corx", "Corx", "Peter Kummert")
    asm.align(4)
    asm.label("songs")
    for music, first, last in SONGS.values():
        asm.words(f"music_{music[0]:x}", first, last)
    _add_player(asm, _cut(disk, PLAYER))
    for music in (TITLE_MUSIC, GAME_MUSIC):
        asm.align(4)
        asm.label(f"music_{music[0]:x}")
        asm.blob(_cut(disk, music))
    asm.align(2)
    return asm.executable(CHIP_MEMORY)


def _add_player(asm: Assembler, code: bytes) -> None:
    targets = {*range(LOAD, LOAD + len(code)), MUSIC}
    addresses = find_addresses(code, LOAD, targets) - {NOT_AN_ADDRESS}
    parts = {LOAD: code, MUSIC: bytes(4)}
    add_parts(asm, parts, addresses, (LOAD, TICK, FIRST, LAST))


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, JSR, "silence", 0x302D, 44, 0x5340)  # dtg_SndNum, 1 is the first
    asm.words(0xE748, 0x41F9, "songs", 0xD0C0)  # 8 bytes each
    asm.words(0x23D8, f"at_{MUSIC:x}", 0x33D8, f"at_{FIRST:x}", 0x33D0, f"at_{LAST:x}")
    asm.words(JSR, f"at_{LOAD:x}", *RESTORE, RTS)

    asm.label("end_sound")
    asm.words(*SAVE, JSR, "silence", *RESTORE, RTS)

    asm.label("silence")
    asm.words(0x41F9, 0x00DF, 0xF000, 0x7000)
    asm.words(0x317C, 0x0780, 0x009A, 0x317C, 0x000F, 0x0096)
    for register in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, register)
    asm.words(RTS)

    asm.label("interrupt")
    asm.words(*SAVE, 0x1439, f"at_{POSITION:x}", 0x2F0D)  # d2: the position before
    asm.words(JSR, f"at_{TICK:x}", 0x2A5F)
    asm.words(0xB439, f"at_{POSITION:x}")  # a jump back ends the song
    asm.branch(BHI, "song_ends")
    asm.words(*RESTORE, RTS)
    asm.label("song_ends")
    asm.words(0x206D, 92, CALL_A0, *RESTORE, RTS)  # dtg_SongEnd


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
    write_info(target, source, "corx", SONGS)
    print(f"{target}: {len(module)} bytes, {len(SONGS)} songs")


if __name__ == "__main__":
    main()
