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
"""Build a DeliTracker custom module from Nova 9 for the Amiga.

usage: mknova9.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (2253). OUTFILE is a DeliTracker custom module. By convention its
name ends in .cus.

The player is two programs. One reads the song and shares out the voices, and is part of
the title screen. The other is a driver for the Amiga, in a file of its own.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from collections.abc import Iterator
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks
from amigahunk import CHIP_MEMORY, Assembler, load_executable
from custom import (
    BEQ,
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
from imploder import explode

PROGRAM, DRIVER, SOUNDS, SONG = "ttl", "amigasnd.drv", "nova9.pch", "nova9.sng"
CONTENTS = 0xA6D14D43  # CRC of the files above, in order
TIMER = 12500  # the game's own, about 57 Hz

# Places in the title program, which is laid out from 0
VARIABLES = range(0xE430, 0xE62C)
CODE = range(0x10492, 0x12918)
FIND_DRIVER, START_DRIVER, PLAY, TICK = 0x10492, 0x104CC, 0x106F4, 0x11C1A

# Places in the driver. STATE is what it changes as it plays.
STATE = range(0x298), range(0x14B4, 0x14BA), range(0x14DA, 0x14F2)
BUFFERS, BUFFER_SIZE = range(0x14BA, 0x14DA, 4), 224
INTERRUPTS = 0x1C90, 0x1CE4, 0x1D3C, 0x1D94
# It asks the system for memory and the sound chip. The module has seen to both.
ASK_SYSTEM, ASKED = 0x14FC, 0x16A8

# What the title program knows of a song
RECORD = 0x180
SONG_POINTER, PRIORITY, LOOPS, VOLUME, SONG_DATA = 0xC, 0x160, 0x161, 0x162, 0x16E
TIME = 0x158
REPEATS, IMPORTANCE = 1, 7  # the last two bytes of the song's file
FULL_VOLUME = 127

BLS = 0x6300
CONTAINER = 1 << 31  # in a part's size: it has more parts inside
RUNS, LZW = 1, 2  # ways of packing
FIRST_STRING, MOST_BITS = 0x101, 12


def read_files(source: Path) -> dict[str, bytes]:
    files = {}
    for disk in read_disks(source):
        files |= dict(adf_tree(disk))
    try:
        used = {name: files[name] for name in (PROGRAM, DRIVER, SOUNDS, SONG)}
    except KeyError:
        raise GameError("not a supported release") from None
    if zlib.crc32(b"".join(used.values())) != CONTENTS:
        raise GameError("not a supported release")
    return used


def unpack(file: bytes) -> bytes:
    """Return the contents of the first part that isn't a container."""
    at = 8
    while (size := struct.unpack_from("<I", file, at - 4)[0]) & CONTAINER:
        at += 8
    method, length = struct.unpack_from("<BI", file, at)
    packed = file[at + 5 : at + size]
    data = {RUNS: _unpack_runs, LZW: _unpack_lzw}[method](packed)
    if len(data) != length:
        raise GameError("damaged file")
    return data[2 + data[1] :]  # after a header


def _unpack_runs(packed: bytes) -> bytes:
    out, at = bytearray(), 0
    while at < len(packed):
        count, at = packed[at], at + 1
        if count & 0x80:
            out += packed[at : at + 1] * (count & 0x7F)
            at += 1
        else:
            out += packed[at : at + count]
            at += count
    return bytes(out)


def _unpack_lzw(packed: bytes) -> bytes:
    """Undo LZW with codes of 9 bits or more, the lowest bit first."""
    bits, left = int.from_bytes(packed, "little"), 8 * len(packed)
    strings = {code: bytes([code]) for code in range(256)}
    out, last, width, new = bytearray(), b"", 9, FIRST_STRING - 1
    while left >= width:
        code = bits & (1 << width) - 1
        bits, left = bits >> width, left - width
        if last:
            strings[new] = last + strings.get(code, last)[:1]
        last = strings[code]
        out += last
        new += 1
        if new == 1 << width and width < MOST_BITS:
            width += 1
    return bytes(out)


def build_module(files: dict[str, bytes]) -> bytes:
    asm = Assembler()
    add_header(asm, "Nova 9 (Amiga, 1992), custom module", 1)
    add_setup(asm, TIMER)
    _add_player_functions(asm)
    add_servers(asm, [f"driver_{at:x}" for at in INTERRUPTS])
    add_texts(asm, "Dynamix", "Nova 9: The Return of Gir Draxon", "unknown")
    _add_record(asm)

    program, pointers = explode(files[PROGRAM], 0)
    names = {at: f"game_{to:x}" for at, to in pointers.items()}
    for part in (VARIABLES, CODE):
        _add_part(asm, "game", program, part, names)
    driver, pointers = load_executable(files[DRIVER], 0)
    struct.pack_into(">2H", driver, ASK_SYSTEM, 0x6000, ASKED - ASK_SYSTEM - 2)
    names = {at: f"driver_{to:x}" for at, to in pointers.items()}
    names |= {at: f"buffer {number}" for number, at in enumerate(BUFFERS)}
    _add_part(asm, "driver", driver, range(len(driver)), names)

    asm.label("fresh")
    for name, image, part in _list_changed(program, driver):
        asm.words(name, len(part) - 1)
        asm.blob(image[part.start : part.stop])
    asm.words(0, 0)
    for number in range(len(BUFFERS)):
        asm.label(f"buffer {number}")
        asm.blob(bytes(BUFFER_SIZE))
    for name in (SONG, SOUNDS):
        asm.align(2)
        asm.label(name)
        asm.blob(unpack(files[name]))
    return asm.executable(CHIP_MEMORY)


def _list_changed(program: bytes, driver: bytes) -> Iterator[tuple[str, bytes, range]]:
    """Yield the data that playing changes, which a new start needs as it was."""
    yield f"game_{VARIABLES.start:x}", program, VARIABLES
    for part in STATE:
        yield f"driver_{part.start:x}", driver, part


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, JSR, "silence")
    asm.words(0x41F9, "fresh")
    asm.label("next_part")
    asm.words(0x2018)
    asm.branch(BEQ, "fresh_done")
    asm.words(0x2240, 0x3018)  # a1: the data to replace, d0: its size less one
    asm.label("next_byte")
    asm.words(0x12D8, 0x51C8, 0xFFFC)
    asm.branch(BRA, "next_part")
    asm.label("fresh_done")
    asm.words(0x33FC, 0, "last_time")
    asm.words(0x41F9, "driver_0", JSR, f"game_{FIND_DRIVER:x}")
    asm.words(0x41F9, SOUNDS, JSR, f"game_{START_DRIVER:x}")
    asm.words(0x41F9, "record", 0x7001, JSR, f"game_{PLAY:x}")
    asm.words(*RESTORE, RTS)

    asm.label("end_sound")
    asm.words(*SAVE, JSR, "silence", *RESTORE, RTS)

    asm.label("silence")
    asm.words(0x41F9, 0x00DF, 0xF000, 0x7000)
    asm.words(0x317C, 0x0780, 0x009A, 0x317C, 0x000F, 0x0096)
    for volume in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, volume)
    asm.words(RTS)

    # The song repeats for as long as the title is on screen. It is over when its clock
    # goes back.
    asm.label("interrupt")
    asm.words(*SAVE, 0x2F0D, JSR, f"game_{TICK:x}", 0x2A5F)
    asm.words(0x41F9, "last_time", 0x3210, 0x30B9, "time", 0xB250)
    asm.branch(BLS, "tick_done")
    asm.words(0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("tick_done")
    asm.words(*RESTORE, RTS)
    asm.label("last_time")
    asm.words(0)


def _add_record(asm: Assembler) -> None:
    """Add the song as the title program has it after loading."""
    record = bytearray(RECORD)
    record[PRIORITY], record[LOOPS] = IMPORTANCE, REPEATS
    record[VOLUME] = FULL_VOLUME
    asm.align(2)
    asm.label("record")
    asm.blob(record[:SONG_POINTER])
    asm.words("song data")
    asm.blob(record[SONG_POINTER + 4 : TIME])
    asm.label("time")
    asm.blob(record[TIME:SONG_DATA])
    asm.label("song data")
    asm.words(SONG)
    asm.blob(record[SONG_DATA + 4 :])


def _add_part(
    asm: Assembler, program: str, image: bytes, part: range, pointers: dict[int, str]
) -> None:
    """Add a part of a program, with a label at every address."""
    at = part.start
    while at < part.stop:
        asm.label(f"{program}_{at:x}")
        if at in pointers:
            asm.words(pointers[at])
            at += 4
        else:
            asm.blob(image[at : at + 1])
            at += 1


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
        "nova9",
        ["Title"],
        program=PROGRAM,
        start=PLAY,
        tick=TICK,
        driver=DRIVER,
        interrupts=INTERRUPTS,
    )
    print(f"{target}: {len(module)} bytes, 1 subsong")


if __name__ == "__main__":
    main()
