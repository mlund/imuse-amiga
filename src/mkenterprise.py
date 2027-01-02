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
"""Build a DeliTracker custom module with the music of Enterprise.

usage: mkenterprise.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (2987). OUTFILE is a DeliTracker custom module. By convention its
name ends in .cus.

The player works as if the Amiga had the sound chip of the Atari ST: it sets that chip's
registers in memory, and plays those on a square wave and a noise. The songs are tables
in the program. There are two copies of the player, one for the title and one for the
reports that end the game. The module has both, changed to run at any address.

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
    BRA,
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

PROGRAM, PROGRAM_CRC = "enterpr", 0x8911C2E3
# Screens until a song starts over. The title and the defeat then skip their first part.
SONGS = {"title": 8 * 128 * 6, "victory": 3 * 128 * 6, "defeat": 2 * 128 * 7}

# Places in the program
RANDOM = range(0x1269C, 0x12714)
CLOCK = range(0xB24, 0xB26)  # for a first random number, which the module sets itself
TITLE = range(0xD65C, 0xF01C)
REPORT = range(0x19958, 0x1B294)
# Plays the report's registers; the title's player does that itself
CHIP = (range(0x14E54, 0x14F20), range(0x14F42, 0x15100))
REPORT_START = range(0x1463C, 0x1469E)
REPORT_SAMPLES = range(0x17A8, 0x17B0)  # two addresses, as the next
TITLE_SAMPLES = 0xD7A8
WAVE = range(0xD796, 0xD7A6)  # the report's is the same
SEED = 0x12710
# What a song changes, to put back before the next
STATES = (
    range(0xDFFE, 0xE035),
    range(0x14E54, 0x14E72),
    range(0x150E0, 0x15100),
    range(0x1A270, 0x1A2AA),
)
TITLE_START, TITLE_TICKS = TITLE.start, (0xD914, 0xD7B0)
REPORT_TICKS = (0x19ADE, 0x19958)
REPORT_SONG = 0x1A2A9  # 1 or 2; the module has 0 for the title
ENVELOPES, ENVELOPE_TICK, CHIP_TICK = (0x14E54, 0x14E5C, 0x14E64), 0x14EC4, 0x14F42

NOISE_BYTES = 512
FRAME = 14209  # the timer's value for a screen of 313 lines
BCC = 0x6400


def build_module(disk: bytes) -> bytes:
    program = dict(adf_tree(disk)).get(PROGRAM, b"")
    if zlib.crc32(program) != PROGRAM_CRC:
        raise GameError("not a supported release")
    image, pointers = load_executable(program, 0)
    asm = Assembler()
    add_header(asm, "Enterprise (Amiga, 1990), custom module", len(SONGS))
    add_setup(asm, FRAME)
    _add_init_sound(asm)
    _add_player_functions(asm)
    add_servers(asm, ["unused_server"] * 4)
    asm.label("unused_server")
    asm.words(RTS)
    add_texts(asm, "Enterprise", "Enterprise", "Orall Cornelius")

    asm.align(4)
    asm.label("lengths")
    asm.words(*SONGS.values())
    asm.label("states")
    for state in STATES:
        asm.words(f"at_{state.start:x}", f"first_{state.start:x}", len(state) - 1)
    for state in STATES:
        asm.label(f"first_{state.start:x}")
        asm.blob(image[state.start : state.stop])
    asm.align(4)
    asm.label("wave")
    asm.blob(image[WAVE.start : WAVE.stop])
    asm.label("noise")
    asm.blob(bytes(NOISE_BYTES))

    parts = {
        part.start: bytes(image[part.start : part.stop])
        for part in (RANDOM, CLOCK, TITLE, REPORT, *CHIP, REPORT_START, REPORT_SAMPLES)
    }
    addresses = {
        at
        for at in pointers
        if any(at in range(p, p + len(d)) for p, d in parts.items())
    }
    labels = [state.start for state in STATES]
    labels += [
        RANDOM.start,
        SEED,
        TITLE_START,
        *TITLE_TICKS,
        *REPORT_TICKS,
        REPORT_SONG,
    ]
    labels += [REPORT_START.start, *ENVELOPES, ENVELOPE_TICK, CHIP_TICK]
    labels += [s + i for s in (TITLE_SAMPLES, REPORT_SAMPLES.start) for i in (0, 4)]
    add_parts(asm, parts, addresses, labels)
    return asm.executable(CHIP_MEMORY)


def _add_init_sound(asm: Assembler) -> None:
    asm.label("init_sound")
    asm.words(*SAVE, 0x33FC, 0x0780, 0x00DF, 0xF09A)  # no sound interrupts
    asm.words(0x41F9, "states", 0x7000 | len(STATES) - 1)
    asm.words(0x2258, 0x2458, 0x3218, 0x12DA, 0x51C9, 0xFFFC, 0x51C8, 0xFFF2)
    # The game starts its random numbers from the clock, this from 1
    asm.words(0x23FC, 0, 1, f"at_{SEED:x}")
    asm.words(0x47F9, "noise", 0x3E3C, NOISE_BYTES - 1)
    asm.words(JSR, f"at_{RANDOM.start:x}", 0x16C0, 0x51CF, 0xFFF6)
    for samples in (TITLE_SAMPLES, REPORT_SAMPLES.start):
        asm.words(0x23FC, "wave", f"at_{samples:x}")
        asm.words(0x23FC, "noise", f"at_{samples + 4:x}")
    asm.words(0x302D, 44, 0x5340, 0x13C0, f"at_{REPORT_SONG:x}")  # dtg_SndNum
    asm.words(0xD040, 0x41F9, "lengths", 0x33F0, 0x0000, "ticks_left")
    asm.words(0x4A39, f"at_{REPORT_SONG:x}")
    asm.branch(BNE, "init_report")
    asm.words(JSR, f"at_{TITLE_START:x}", *RESTORE, RTS)
    asm.label("init_report")
    asm.words(JSR, f"at_{REPORT_START.start:x}", *RESTORE, RTS)


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("end_sound")
    asm.words(*SAVE, 0x41F9, 0x00DF, 0xF000, 0x7000, 0x317C, 0x000F, 0x0096)
    for register in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, register)
    asm.words(*RESTORE, RTS)

    asm.label("interrupt")
    asm.words(*SAVE, 0x5379, "ticks_left")
    asm.branch(BCC, "play")
    asm.words(0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("play")
    asm.words(0x4A39, f"at_{REPORT_SONG:x}")
    asm.branch(BNE, "play_report")
    for tick in TITLE_TICKS:
        asm.words(JSR, f"at_{tick:x}")
    asm.branch(BRA, "tick_done")
    asm.label("play_report")
    for tick in REPORT_TICKS:
        asm.words(JSR, f"at_{tick:x}")
    for envelope in ENVELOPES:
        asm.words(0x43F9, f"at_{envelope:x}", JSR, f"at_{ENVELOPE_TICK:x}")
    asm.words(JSR, f"at_{CHIP_TICK:x}")
    asm.label("tick_done")
    asm.words(*RESTORE, RTS)
    asm.label("ticks_left")
    asm.words(0)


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
    write_info(target, source, "enterprise", SONGS)
    print(f"{target}: {len(module)} bytes, {len(SONGS)} songs")


if __name__ == "__main__":
    main()
