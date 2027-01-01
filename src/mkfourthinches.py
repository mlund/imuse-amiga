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
"""Build a DeliTracker custom module with the music of 4th & Inches for the Amiga.

usage: mkfourthinches.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (1230). OUTFILE is a DeliTracker custom module, played by the
game's own code. By convention its name ends in .cus.

The program is encrypted, and the key is partly its own code. So this script first has
to decrypt the part that holds the player.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from pathlib import Path
from typing import NamedTuple

from amigadisk import GameError, adf_tree, read_disks
from amigahunk import CHIP_MEMORY, Assembler, load_executable
from custom import (
    BEQ,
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

PROGRAM = "foot1"
SAMPLES = ("wyd2", "wckick", "fatsnare")


class Song(NamedTuple):
    title: str
    ticks: int  # the game stops it then
    samples: tuple[str, ...]


# The program has the latter two
SONGS = {
    "fourtheme": Song("theme", 1750, ("wyd2", "wyd2")),
    "manager": Song("manager", 1750, ("fatsnare", "wckick", "wyd2", "wyd2")),
    "quarter": Song("quarter", 850, ("fatsnare", "wyd2", "wyd2")),
    "half": Song("half time", 1000, ("fatsnare", "wyd2", "wyd2")),
    "ot": Song("overtime", 1000, ("wyd2",)),
    "ssb": Song("Star-Spangled Banner", 1500, ("fatsnare", "wyd2", "wyd2")),
    "charge": Song("charge", 300, ("wyd2", "wyd2", "wyd2")),
}
CONTENTS = 0x4484A2BB  # CRC of these files

# The code that decrypts is itself encrypted, each word with one a little before it
LOADER = range(0x16020, 0x161A0)
KEY_TEXT = range(0x15FE8, 0x16008)  # all but the first word of it is inverted
FIRST_WORD, PATCHED = 0x4143, 0x1601E
# It has changed these bytes of itself by the time it uses them
CHANGED_AT, CHANGES = 0x16121, (0x77, 0x36, 0x4C, 0xD8, 0xD5)
KEY, SECOND_KEY = 0xF7BC, 0x9FC0

# Where things are in the game's program
PLAYER = range(0x6, 0x4F4)
BLOCKS = (range(0x6, 0x158), range(0x194, 0xC00))  # encrypted one by one
COMMANDS = range(0x158, 0x194, 4)  # pointers, not encrypted
START, TICK = 0x6, 0x82

# The game keeps its data around an address in a4. These are relative to that. The
# player's own are close together, but for a pointer to the samples. It moves to them.
DATA = range(-0x75DA, -0x74B4)
SAMPLE_TABLE, NEW_SAMPLE_TABLE = -0x217C, -0x74B8
SAMPLE_TABLE_USED = 0x3C0

FRAME = round(PAL_CLOCK / 60)  # PAL clock; the US game counts NTSC frames
SET_A4 = (0x49F9, "data", 0xD9FC, 0, -DATA.start)
SILENCE = bytes(8)


def read_files(source: Path) -> dict[str, bytes]:
    files = dict(adf_tree(next(read_disks(source))))
    names = (PROGRAM, *SAMPLES, *SONGS)
    if zlib.crc32(b"".join(files.get(name, b"") for name in names)) != CONTENTS:
        raise GameError("not a supported release")
    return {name: files[name] for name in names}


def build_module(files: dict[str, bytes]) -> bytes:
    image, pointers = load_executable(files[PROGRAM], 0)
    _decrypt_player(image)
    asm = Assembler()
    add_header(asm, "4th & Inches (Amiga, 1988), custom module", len(SONGS))
    add_setup(asm, FRAME)
    _add_player_functions(asm)
    add_servers(asm, ["unused_server"] * 4)
    asm.label("unused_server")
    asm.words(RTS)
    add_texts(asm, "4th & Inches", "4th & Inches", "unknown")
    _add_program(asm, image, pointers)

    asm.label("sample_tables")
    for song in SONGS.values():
        names = ["silence", *(f"sample {name}" for name in song.samples)]
        asm.words(*names, *["silence"] * (5 - len(names)))
    asm.label("silence")
    asm.blob(SILENCE)
    for kind, names in (("sample", SAMPLES), ("song", SONGS)):
        for name in names:
            asm.align(2)
            asm.label(f"{kind} {name}")
            asm.blob(files[name])
    asm.align(2)
    return asm.executable(CHIP_MEMORY)


def _decrypt_player(image: bytearray) -> None:
    """Decrypt the player where it is."""

    def read(at: int) -> int:
        return struct.unpack_from(">H", image, at)[0]

    def write(at: int, word: int) -> None:
        struct.pack_into(">H", image, at, word)

    write(PATCHED, read(PATCHED) ^ read(KEY_TEXT.start))
    write(KEY_TEXT.start, FIRST_WORD)
    for at in KEY_TEXT[2::2]:
        write(at, read(at) ^ 0xFFFF)
    for at in LOADER[::2]:
        write(at, read(at) ^ read(at - LOADER.start + KEY_TEXT.start))
    for at, change in enumerate(CHANGES, CHANGED_AT):
        image[at] ^= change

    for block in BLOCKS:
        write(block.start + 2, read(block.start + 2) ^ SECOND_KEY)
        words = range(block.start + 4, min(block.stop, PLAYER.stop), 2)
        for at, key in zip(words, image[KEY_TEXT.start :], strict=False):
            write(at, read(at) ^ read(at - 4) ^ KEY ^ key)


def _add_program(asm: Assembler, image: bytes, pointers: dict[int, int]) -> None:
    """Add the player and its data, which is empty."""
    used = {at: to for at, to in pointers.items() if at in PLAYER}
    if set(used) != set(COMMANDS):
        raise GameError("not a supported release")
    labels = {START, TICK, *used.values()}
    at = PLAYER.start
    while at < PLAYER.stop:
        if at in labels:
            asm.label(f"game_{at:x}")
        if at in used:
            asm.words(f"game_{used[at]:x}")
            at += 4
            continue
        word = struct.unpack_from(">H", image, at)[0]
        if at == SAMPLE_TABLE_USED:
            if word != SAMPLE_TABLE & 0xFFFF:
                raise GameError("not a supported release")
            word = NEW_SAMPLE_TABLE & 0xFFFF
        asm.words(word)
        at += 2
    asm.label("data")
    asm.blob(bytes(len(DATA)))
    asm.label("data_end")


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, JSR, "silence_all", *SET_A4)
    asm.words(0x41F9, "data", 0x303C, len(DATA) // 2 - 1)
    asm.label("clear")
    asm.words(0x4258, 0x51C8, 0xFFFC)
    asm.words(0x302D, 44, 0x5340, 0x3200, 0xC2FC, 20)  # dtg_SndNum - 1; times 20 in d1
    asm.words(0x41F9, "sample_tables", 0xD0C1)
    asm.words(0x2948, NEW_SAMPLE_TABLE & 0xFFFF)
    asm.words(0xE748, 0x41F9, "songs", 0xD0C0)  # 8 times
    asm.words(0x23E8, 4, "ticks_left", 0x2450, 0x7403)  # song in a2, voice in d2
    asm.label("next_voice")
    asm.words(0x2F0A, 0x2F02, JSR, f"game_{START:x}", 0x508F, 0x51CA, 0xFFF2)
    asm.words(*RESTORE, RTS)
    asm.label("songs")
    for name, song in SONGS.items():
        asm.words(f"song {name}", 0, song.ticks)
    asm.label("ticks_left")
    asm.words(0, 0)

    asm.label("end_sound")
    asm.words(*SAVE, JSR, "silence_all", *RESTORE, RTS)

    asm.label("silence_all")
    asm.words(0x41F9, 0x00DF, 0xF000, 0x7000)
    asm.words(0x317C, 0x0780, 0x009A, 0x317C, 0x000F, 0x0096)
    for volume in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, volume)
    asm.words(RTS)

    asm.label("interrupt")
    asm.words(*SAVE, 0x4AB9, "ticks_left")
    asm.branch(BEQ, "tick_done")
    asm.words(*SET_A4, JSR, f"game_{TICK:x}", 0x53B9, "ticks_left")
    asm.branch(BNE, "tick_done")
    asm.words(JSR, "silence_all", 0x206D, 92, CALL_A0)  # dtg_SongEnd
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
        "fourthinches",
        [song.title for song in SONGS.values()],
        program=PROGRAM,
        code=PLAYER,
        start=START,
        tick=TICK,
        data_register_a4=0x1E546,
    )
    print(f"{target}: {len(module)} bytes, {len(SONGS)} songs")


if __name__ == "__main__":
    main()
