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
"""Extract the title music of Falcon as a custom module.

usage: mkfalcon.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip of Falcon or one of its two mission disks. The music is the same
on all of them. OUTFILE is a DeliTracker custom module. By convention its name ends in
.cus.

A program of its own plays the tune before the game starts. The module runs that
program, without the picture and the wait for the mouse button.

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

PROGRAM = "sound"
# In the order the program loads them, which matters: long notes run past the end of
# their sample and into the next. The second orbit is heard only that way.
SAMPLES = (
    "startyen.spl",
    "e_bass.spl",
    "gunner.spl",
    "snareung.spl",
    "synthspg.spl",
    "mkickhat.spl",
    "orbit.spl",
    "orbit.spl",
    "stratbnd.spl",
    "ricochet.spl",
    "phaser.spl",
    "blowup.spl",
    "flyby.spl",
    "shootem.spl",
)
CONTENTS = 0xCF038DCC  # CRC of the program and the samples
MEMORY_UNIT = 8  # the system rounds the size of a piece of memory up to this
AFTER_LAST = 5632  # for the notes that run past the last sample; silent here

# Places in the program
SAMPLE_TABLE = 0x15A
SERVERS = (0x656, 0x636, 0x676, 0x696)  # by voice
STOP = 0x954
OVER = 0xB40  # not 0 when a voice has no notes left
START = 0xB72
NEXT_NOTES = 0xBCA  # the main loop: gives a note to each voice that wants one
END = 0x1D1C  # of code and score; the rest is for the picture

# These make the main loop a subroutine, called when a voice asks for a note
NOP = b"\x4e\x71"
PATCHES = {
    0xBD6: NOP * 6,  # the mouse button
    0xC22: b"\0\x08",  # leave, not loop, when the last voice is busy
    0xC2A: b"\x4e\x75" + NOP * 2,
    0xC30: b"\x4e\x75",  # the module counts the time at the end
}
LAST_JUMP = 0xC2C  # the pointer that goes with the third

RATE = 50
LAST_TICKS = 14  # the program counts to 196608 before it stops the sound: 0.28 s


def read_game(source: Path) -> tuple[bytes, list[bytes]]:
    """Return the program and its samples."""
    files = {}
    for disk in read_disks(source):
        for name, data in adf_tree(disk):
            files.setdefault(name.rpartition("/")[2], data)
    if any(name not in files for name in (PROGRAM, *SAMPLES)):
        raise GameError("not a supported game")
    program, samples = files[PROGRAM], [files[name] for name in SAMPLES]
    if zlib.crc32(program + b"".join(samples)) != CONTENTS:
        raise GameError("not a supported release")
    return program, samples


def build_module(program: bytes, samples: list[bytes]) -> bytes:
    asm = Assembler()
    add_header(asm, "Falcon (Amiga, 1989), custom module", 1)
    add_setup(asm, PAL_CLOCK // RATE)
    _add_functions(asm)
    for voice, server in enumerate(SERVERS):
        asm.label(f"server {voice}")
        asm.words(*SAVE, 0x41F9, 0x00DF, 0xF000)  # a0: the sound chip
        asm.words(JSR, f"game {server}", JSR, f"game {NEXT_NOTES}", *RESTORE, RTS)
    add_servers(asm, [f"server {voice}" for voice in range(4)])
    add_texts(asm, "Falcon", "Falcon", "unknown")
    asm.label("active")
    asm.words(0)
    asm.label("ticks_left")
    asm.words(0)
    _add_program(asm, program, [len(sample) for sample in samples])
    for number, sample in enumerate(samples):
        asm.align(MEMORY_UNIT)
        asm.label(f"sample {number}")
        asm.blob(bytes(value ^ 0x80 for value in sample))  # the chip's are signed
    asm.align(MEMORY_UNIT)
    asm.blob(bytes(AFTER_LAST))
    return asm.executable(CHIP_MEMORY)


def _add_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, JSR, f"game {STOP}", 0x4279, f"game {OVER}")
    asm.words(0x33FC, LAST_TICKS, "ticks_left", JSR, f"game {START}")
    asm.words(0x33FC, 1, "active", *RESTORE, RTS)

    asm.label("end_sound")
    asm.words(0x4279, "active", JSR, f"game {STOP}", RTS)

    asm.label("interrupt")
    asm.words(*SAVE, 0x4A79, "active")
    asm.branch(BEQ, "tick_done")
    asm.words(0x4A79, f"game {OVER}")
    asm.branch(BEQ, "tick_done")
    asm.words(0x5379, "ticks_left")
    asm.branch(BNE, "tick_done")
    asm.words(0x4279, "active", JSR, f"game {STOP}")
    asm.words(0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("tick_done")
    asm.words(*RESTORE, RTS)


def _add_program(asm: Assembler, program: bytes, sizes: list[int]) -> None:
    """Add code and score as they are in memory once the samples are loaded."""
    image, pointers = load_executable(program, 0)
    for at, patch in PATCHES.items():
        image[at : at + len(patch)] = patch
    labels = {at: f"game {to}" for at, to in pointers.items() if to < END}
    del labels[LAST_JUMP]
    for number, size in enumerate(sizes):
        at = SAMPLE_TABLE + 8 * number
        labels[at] = f"sample {number}"
        struct.pack_into(">I", image, at + 4, size)
    asm.align(4)
    at = 0
    while at < END:
        asm.label(f"game {at}")
        if at in labels:
            asm.words(labels[at])
            at += 4
        else:
            asm.blob(image[at : at + 1])
            at += 1


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        module = build_module(*read_game(source))
    except (GameError, OSError, zipfile.BadZipFile) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(
        target, source, "falcon", ["Title"], start=START, score=range(0x1124, END)
    )
    print(f"{target}: {len(module)} bytes, 1 song")


if __name__ == "__main__":
    main()
