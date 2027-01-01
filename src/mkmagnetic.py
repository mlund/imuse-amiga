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
"""Build a DeliTracker custom module with the music of Wonderland by Magnetic Scrolls.

usage: mkmagnetic.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip. OUTFILE is a DeliTracker custom module, played by the game's own
code. By convention its name ends in .cus.

The Magnetic Scrolls Collection has the same player, but neither songs nor samples.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks, u32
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

PROGRAM = "game"
ARCHIVE = ("all.1", "all.2", "all.3", "all.4", "all.5")  # one file, cut to fit disks
CONTENTS = 0xC209A3F4  # CRC of the program and these
TUNES = {  # in the player's order; the titles say where in the game they play
    "t-madt": "Mad tea party",
    "t-crt": "Court",
    "t-croq": "Croquet ground",
    "t-pal": "Palace",
    "t-mus": "Music room",
    "t-cat": "Caterpillar's mushroom",
}

# Places in the program
CODE = range(0x2D38C, 0x2E19C)  # the whole player and its tables
SAMPLES = 0x2D850  # a list: pointer to the sample, next, times used, name
START = 0x2D864
VOICES = (0x2D880, 0x2D884)  # a word for each: below zero when silent
SILENCE = 0x2D890
CLOCK = 0x2D894
TICK = 0x2D990
AUDIO_INTERRUPT = 0x2DA0C
STOP = 0x2DD1E
PLAYING = 0x2DF44
NOTE_COUNT = 0x2DF56  # tells which voice is the oldest

# DeliTracker has the timer and its interrupt, so the player must leave both alone
NOP = b"\x4e\x71"
SET_TIMER = 0x2D980
NO_HARDWARE = {
    0x2D946: 32,  # interrupt off, timer on
    SET_TIMER: 14,
    0x2D9A8: 14,  # confirm the interrupt
    0x2D9E2: 14,
    0x2D9F8: 8,  # interrupt on
    0x2DA02: 8,  # and off
}
SILENT_BYTES = 96
INTERRUPTS_OFF = (0x33FC, 0x4000, 0x00DF, 0xF09A)
INTERRUPTS_ON = (0x33FC, 0xC000, 0x00DF, 0xF09A)


def read_game(source: Path) -> tuple[bytes, dict[str, bytes]]:
    """Return the program, and what is in its archive."""
    files = {name: data for disk in read_disks(source) for name, data in adf_tree(disk)}
    if any(name not in files for name in (PROGRAM, *ARCHIVE)):
        raise GameError("not a supported game")
    program, archive = files[PROGRAM], b"".join(files[name] for name in ARCHIVE)
    if zlib.crc32(program + archive) != CONTENTS:
        raise GameError("not a supported release")
    return program, read_archive(archive)


def read_archive(archive: bytes) -> dict[str, bytes]:
    """Read the kind of thing that songs and samples are; names are not unique."""
    (contents,) = struct.unpack_from("<I", archive)
    (count,) = struct.unpack_from("<H", archive, contents)
    found = {}
    for i in range(count):
        at, size, name, kind = struct.unpack_from(
            "<II6sH", archive, contents + 4 + 18 * i
        )
        if kind == 4:
            found[name.split(b"\0")[0].decode("latin1")] = archive[at : at + size]
    return found


def build_module(program: bytes, resources: dict[str, bytes]) -> bytes:
    asm = Assembler()
    add_header(asm, "Wonderland (Amiga, 1991), custom module", len(TUNES))
    add_setup(asm, PAL_CLOCK // 100)  # until a song sets its own
    _add_functions(asm)
    add_servers(asm, [_at(AUDIO_INTERRUPT)] * 4)
    add_texts(asm, "Wonderland", "Wonderland", "Mike Powell")
    asm.label("timer")
    asm.words(0)
    _add_player(asm, program, resources)
    for name in TUNES:
        asm.align(2)
        asm.label(name)
        asm.blob(resources[name])
    return asm.executable(CHIP_MEMORY)


def _at(address: int) -> str:
    return f"game {address:x}"


def _add_player(asm: Assembler, program: bytes, resources: dict[str, bytes]) -> None:
    image, pointers = load_executable(program, 0)
    for at, size in NO_HARDWARE.items():
        image[at : at + size] = NOP * (size // 2)
    image[SET_TIMER : SET_TIMER + 2] = b"\x33\xc1"  # move.w d1,timer
    struct.pack_into(">I", image, CLOCK, PAL_CLOCK)  # as the game does on such an Amiga
    labels = {at: _at(to) for at, to in pointers.items() if at in CODE}
    labels |= {SET_TIMER + 2: "timer", SILENCE: "silence"}
    samples, entry = {}, u32(image, SAMPLES)
    while entry:
        name = image[entry + 10 : image.index(0, entry + 10)].decode("latin1")
        samples[name] = resources[name]
        labels[entry] = f"info {name}"
        entry = u32(image, entry + 4)

    asm.align(4)
    at = CODE.start
    while at < CODE.stop:
        asm.label(_at(at))
        if at in labels:
            asm.words(labels[at])
            at += 4
        else:
            asm.blob(image[at : at + 1])
            at += 1
    for name, sample in samples.items():
        asm.align(2)
        asm.label(f"info {name}")
        asm.words(f"sample {name}", len(sample) // 2)
        # Its first two bytes are a mark, but the game plays them too
        asm.label(f"sample {name}")
        asm.blob(sample)
    asm.align(2)
    asm.label("silence")
    asm.blob(bytes(SILENT_BYTES))


def _add_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    # The player first tries each voice, muted. An interrupt in the midst of that can
    # make it answer 65535 more, which delays the song by half a second.
    asm.words(*SAVE, *INTERRUPTS_OFF, 0x4279, _at(NOTE_COUNT))
    asm.words(0x302D, 44, 0x5340, 0x3200, 0xE549)  # d0: dtg_SndNum - 1; d1: 4 * d0
    asm.words(0x41F9, "tunes", 0x2F30, 0x1000, 0x3F00)  # push the tune and its number
    asm.words(JSR, _at(START), 0x5C8F, *INTERRUPTS_ON)
    asm.words(0x3B79, "timer", 54, 0x206D, 100, CALL_A0)  # dtg_Timer, dtg_SetTimer
    asm.words(*RESTORE, RTS)
    asm.label("tunes")
    asm.words(*TUNES)

    asm.label("end_sound")
    asm.words(*SAVE, 0x4279, _at(PLAYING), JSR, _at(STOP), *RESTORE, RTS)

    asm.label("interrupt")
    # In the game no sound interrupt comes between, as its timer has a higher level
    asm.words(0x40E7, 0x007C, 0x0600)  # move sr,-(sp); ori #$600,sr
    asm.words(*SAVE, JSR, _at(TICK), 0x4A79, _at(PLAYING))
    asm.branch(BNE, "tick_done")
    asm.words(0x2039, _at(VOICES[0]), 0xC0B9, _at(VOICES[1]))
    asm.words(0x0280, 0x8000, 0x8000, 0x0C80, 0x8000, 0x8000)
    asm.branch(BNE, "tick_done")
    asm.words(0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("tick_done")
    asm.words(*RESTORE, 0x46DF, RTS)  # move (sp)+,sr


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
        "wonderland",
        TUNES.values(),
        code=CODE,
        start=START,
        tick=TICK,
        audio_interrupt=AUDIO_INTERRUPT,
    )
    print(f"{target}: {len(module)} bytes, {len(TUNES)} songs")


if __name__ == "__main__":
    main()
