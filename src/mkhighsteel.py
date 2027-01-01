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
"""Rip the music of High Steel (Amiga, 1989).

usage: mkhighsteel.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (1397). OUTFILE is a DeliTracker custom module. By convention its
name ends in .cus.

The disk has a directory of its own. The song is a Sonix score, played by the game's own
code. That runs on two timers of the machine, one for the notes and one for the volume.
The module drives both from the one timer that DeliTracker gives it.

The licence above covers this script only, not the game's music in OUTFILE.
"""

import struct
import sys
import zipfile
import zlib
from pathlib import Path

from amigadisk import GameError, read_disks
from amigahunk import CHIP_MEMORY, Assembler
from custom import (
    BEQ,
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

# The directory: a size, a name and the sector it is at, if not for a flag
DIRECTORY, DIRECTORY_END, ENTRY, NAME = 0x410, 0x600, 16, slice(4, 14)
SECTOR, SECTOR_MASK = 512, 0x7FFF
PROGRAM, SCORE, SOUND = "ObjectCode", "FigLeafRag", "HollowSyn"
CONTENTS = 0x17AB8659  # CRC of these files

# In the program's file
PLAYER = slice(0x650, 0x1510)
LOOPS, LOOP_SIZES = 0x66A, 0x67A
DEFAULT_SOUNDS, NO_SOUND = range(0xA04, 0xA14, 4), 0x7D4
SOUNDS, TICK, LOAD_SOUND, NAMES, LOAD_SCORE, START = (
    *(0x844, 0xA9E, 0xE4E, 0xF56),
    *(0x135C, 0x14D6),
)
# Where the player's code has an address, and what is there
POINTERS = {0xEBC: 0xD66, 0xEC4: 0xD6A, 0xECC: 0xD6E, 0xED4: 0xD72, 0xDE6: 0xD72}
POINTERS |= {0x13B0: 0x1356, 0x13BE: 0x1358, 0x13D4: 0x135A}
POINTERS |= dict.fromkeys(DEFAULT_SOUNDS, NO_SOUND)
# The interrupt's end, which looks for more from the timers. That is left to the system.
INTERRUPT_END = 0xCD6
FROM = bytes.fromhex("6000fdc0 4cdf0f0f 3d7c2000009c 4e73")
TO = bytes.fromhex("4e714e71 4cdf0f0f 4e714e714e71 4e75")
BGT = 0x6E00

VOLUME_TIMER, NOTE_TIMER = 894, 1553
VOLUME_TICK, NOTE_TICK = 1, 2  # flags
LENGTH = 52224  # of the song, in ticks for notes
SAMPLE_MEMORY = 16384  # the player makes a recording for each octave
VOICES = 4


def read_files(disk: bytes) -> dict[str, bytes]:
    files = {}
    for at in range(DIRECTORY, DIRECTORY_END, ENTRY):
        size, start = struct.unpack_from(">I10xH", disk, at)
        name = disk[at : at + ENTRY][NAME].decode("latin1").strip()
        start = (start & SECTOR_MASK) * SECTOR
        files[name] = disk[start : start + size]
    files = {name: files.get(name, b"") for name in (PROGRAM, SCORE, SOUND)}
    if zlib.crc32(b"".join(files.values())) != CONTENTS:
        raise GameError("not a supported release")
    return files


def build_module(files: dict[str, bytes]) -> bytes:
    asm = Assembler()
    add_header(asm, "High Steel (Amiga, 1989), custom module", 1)
    add_setup(asm, VOLUME_TIMER)
    _add_player_functions(asm)
    add_servers(asm, [f"server {voice}" for voice in range(VOICES)])
    for voice in range(VOICES):
        _add_server(asm, voice)
    add_texts(asm, "High Steel", "Fig Leaf Rag", "Scott Joplin (composer)")
    _add_player(asm, files[PROGRAM])
    for name in (SOUND, SCORE):
        asm.align(2)
        asm.label(name)
        asm.blob(files[name])
    asm.align(2)
    asm.words(0)  # the player marks the end of each voice
    asm.label("samples")
    asm.blob(bytes(SAMPLE_MEMORY))
    return asm.executable(CHIP_MEMORY)


def _add_player(asm: Assembler, program: bytes) -> None:
    code = bytearray(program[PLAYER])
    end = slice(INTERRUPT_END - PLAYER.start, INTERRUPT_END - PLAYER.start + len(FROM))
    if code[end] != FROM:
        raise GameError("not a supported release")
    code[end] = TO
    labels = {SOUNDS, TICK, LOAD_SOUND, NAMES, LOAD_SCORE, START, *POINTERS.values()}
    for voice in range(VOICES):
        labels |= {LOOPS + 4 * voice, LOOP_SIZES + 4 * voice}
    asm.align(2)
    at = PLAYER.start
    for cut in sorted({*labels, *POINTERS, PLAYER.stop}):
        asm.blob(code[at - PLAYER.start : cut - PLAYER.start])
        at = cut
        if cut in POINTERS:
            asm.words(f"game_{POINTERS[cut]:x}")
            at += 4
        elif cut in labels:
            asm.label(f"game_{cut:x}")


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, JSR, "silence", 0x4DF9, 0x00DF, 0xF000)  # a6
    asm.words(0x4A79, "loaded")
    asm.branch(BNE, "start")
    asm.words(0x33FC, 1, "loaded")  # as loading changes the score
    asm.words(0x43F9, SOUND, 0x45F9, f"game_{NAMES:x}", 0x47F9, f"game_{SOUNDS:x}")
    asm.words(0x49F9, "samples", JSR, f"game_{LOAD_SOUND:x}")
    asm.words(0x43F9, SCORE, JSR, f"game_{LOAD_SCORE:x}")
    asm.label("start")
    asm.words(0x23FC, 0, LENGTH + 1, "left", 0x33FC, NOTE_TIMER + 1, "until_note")
    asm.words(JSR, f"game_{START:x}", *RESTORE, RTS)
    asm.label("loaded")
    asm.words(0)
    asm.label("left")
    asm.words(0, 0)
    asm.label("until_note")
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
    asm.words(*SAVE, 0x4AB9, "left")
    asm.branch(BEQ, "tick_done")
    asm.words(0x4DF9, 0x00DF, 0xF000, 0x7000 | VOLUME_TICK)
    asm.words(0x0479, VOLUME_TIMER + 1, "until_note")
    asm.branch(BGT, "tick")
    asm.words(0x0679, NOTE_TIMER + 1, "until_note", 0x7000 | VOLUME_TICK | NOTE_TICK)
    asm.words(0x53B9, "left")
    asm.branch(BEQ, "song_over")
    asm.label("tick")
    asm.words(JSR, "game_tick")
    asm.label("tick_done")
    asm.words(*RESTORE, RTS)
    asm.label("song_over")
    asm.words(0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.words(*RESTORE, RTS)
    asm.label("game_tick")  # with the registers that its end takes back
    asm.words(0x48E7, 0xF0F0, 0x4EF9, f"game_{TICK:x}")


def _add_server(asm: Assembler, voice: int) -> None:
    """Add what has a channel repeat the end of its sample, as the game does."""
    asm.label(f"server {voice}")
    registers, flag = 0xF0A0 + 16 * voice, 0x80 << voice
    asm.words(0x23F9, f"game_{LOOPS + 4 * voice:x}", 0x00DF, registers)
    asm.words(0x33F9, f"game_{LOOP_SIZES + 4 * voice:x}", 0x00DF, registers + 4)
    asm.words(0x33FC, flag, 0x00DF, 0xF09A, 0x33FC, flag, 0x00DF, 0xF09C, RTS)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        module = build_module(read_files(next(read_disks(source))))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, source, "highsteel", ["Fig Leaf Rag"])
    print(f"{target}: {len(module)} bytes")


if __name__ == "__main__":
    main()
