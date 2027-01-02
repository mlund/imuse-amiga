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
"""Build a DeliTracker custom module with the title tune of Battlemaster.

usage: mkbattlemaster.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (0635). OUTFILE is a DeliTracker custom module. By convention its
name ends in .cus.

The song is a recording of a MIDI keyboard, in the format of Yamaha's sequencers
("COM-ESEQ"). The module has it with its two samples and the game's own player, all at
fixed places on the disk, and changes the addresses in the player.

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
    BLS,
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

# The parts of the player: address, size and CRC. On the disk they are SHIFT further on.
PARTS = (
    (0x4BA2, 0x518, 0xC06C4433),
    (0x104DC, 0x136, 0x5460394B),
    (0xD26A, 8, 0x6522DF69),
)
SHIFT = 0x2800
# The files: start, size, CRC and where the player wants to know of them
FILES = {
    "song": (0xC5400, 0x1800, 0x8D3DD817, 0x10584),
    "drum": (0xB9200, 0x8140, 0xDD298400, 0x10592),
    "bass": (0xC1400, 0x3FEC, 0xBABE0F9C, 0x105A0),
}

# Addresses in the player
START, TICK, STOPPED, PLACE = 0x4BA2, 0x4C00, 0x104DE, 0x104E0

FRAME = 14209  # the timer's value for a screen of 313 lines


def _cut(disk: bytes, start: int, size: int, crc: int) -> bytes:
    data = disk[start : start + size]
    if zlib.crc32(data) != crc:
        raise GameError("not a supported release")
    return data


def build_module(disk: bytes) -> bytes:
    asm = Assembler()
    add_header(asm, "Battlemaster (Amiga, 1990), custom module", 1)
    add_setup(asm, FRAME)
    _add_player_functions(asm)
    add_servers(asm, ["unused_server"] * 4)
    asm.label("unused_server")
    asm.words(RTS)
    add_texts(asm, "Battlemaster", "Battlemaster", "unknown")
    _add_player(asm, disk)
    for name, (start, size, crc, _) in FILES.items():
        asm.align(4)
        asm.label(name)
        asm.blob(_cut(disk, start, size, crc))
    asm.align(2)
    return asm.executable(CHIP_MEMORY)


def _add_player(asm: Assembler, disk: bytes) -> None:
    parts = {at: _cut(disk, at + SHIFT, size, crc) for at, size, crc in PARTS}
    targets = {at + i for at, data in parts.items() for i in range(len(data))}
    addresses = set()
    for at, data in parts.items():
        addresses |= find_addresses(data, at, targets)
    files = [at for *_, at in FILES.values()]
    add_parts(asm, parts, addresses, (START, TICK, STOPPED, PLACE, *files))


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE)
    for name, (_, size, _, at) in FILES.items():
        asm.words(0x41F9, f"at_{at:x}", 0x20FC, name, 0x20BC, *divmod(size, 0x10000))
    asm.words(JSR, f"at_{START:x}", 0x4279, f"at_{STOPPED:x}", *RESTORE, RTS)

    asm.label("end_sound")
    asm.words(*SAVE, 0x41F9, 0x00DF, 0xF000, 0x7000)
    asm.words(0x317C, 0x000F, 0x0096)
    for register in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, register)
    asm.words(*RESTORE, RTS)

    asm.label("interrupt")
    asm.words(*SAVE, 0x2439, f"at_{PLACE:x}")  # d2: the place before
    asm.words(JSR, f"at_{TICK:x}", 0xB4B9, f"at_{PLACE:x}")
    asm.branch(BLS, "tick_done")  # a jump back ends the song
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
    write_info(target, source, "battlemaster", ["title"])
    print(f"{target}: {len(module)} bytes")


if __name__ == "__main__":
    main()
