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
"""Rip the music of Hellbent for the Amiga.

usage: mkhellbent.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (1119). OUTFILE gets a custom module with the game's one song,
played by the game's own code. By convention its name ends in .cus.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from pathlib import Path

from amigadisk import GameError, ipf_blocks, read_images, u32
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

# The disk has one block per track in a format of its own, the same on both sides.
BLOCK_TAG = bytes.fromhex("12345678")
BLOCK_SIZE = 0x1800
PROGRAM_TRACKS = range(7, 77)
PROGRAM = 0x7000  # where the game loads it; all addresses here are absolute

PLAYER = (0x12DB4, 0x144AE)
SONG = (0x6213E, 0x661FE)
NOISE = (0x661FE, 0x671FE)
SQUARE_WAVE = (0x75E6, 0x7602)
CONTENTS = 0x9D498CF0  # CRC of the blocks above

START, SONG_TICK, SONG_CLOCK, STOPPED = 0x12E10, 0x12EFA, 0x130BE, 0x130B4
CHIP_TICK, NOTE_TICK, TO_PAULA = 0x131B6, 0x1364E, 0x133B6
PHASE = 0x1352C  # which of the four chip ticks per song tick this is
NOT_POINTERS = {0x12E4C, 0x13290, 0x13332, 0x1336E}  # code that looks like one

TIMER = 0x0DE0  # as the game sets it, close to 200 Hz


def read_program(ipf: bytes) -> bytes:
    blocks = {}
    for track, raw in ipf_blocks(ipf):
        data, end = raw[5 : 5 + BLOCK_SIZE], 5 + BLOCK_SIZE
        if raw[:5] == BLOCK_TAG + bytes([track // 2]) and raw[end : end + 2] == (
            _checksum(data)
        ):
            blocks[track // 2] = data
    if missing := set(PROGRAM_TRACKS) - blocks.keys():
        raise GameError(f"not Hellbent, or damaged: {len(missing)} unreadable tracks")
    return b"".join(blocks[track] for track in PROGRAM_TRACKS)


def _checksum(data: bytes) -> bytes:
    total = 0
    for byte in data:
        total = total & 0xFF00 | (total + byte) & 0xFF
        total = (total << 1 | total >> 15) & 0xFFFF
    return total.to_bytes(2, "little")


def build_module(program: bytes) -> bytes:
    blocks = {
        block: program[block[0] - PROGRAM : block[1] - PROGRAM]
        for block in (PLAYER, SONG, NOISE, SQUARE_WAVE)
    }
    if zlib.crc32(b"".join(blocks.values())) != CONTENTS:
        raise GameError("not a supported release")
    asm = Assembler()
    add_header(asm, "Hellbent (Amiga, 1989), custom module", 1)
    add_setup(asm, TIMER)
    _add_player_functions(asm)
    add_servers(asm, ["unused_server"] * 4)
    add_texts(asm, "Hellbent", "Hellbent", "Donovan Prince")

    for (start, _), data in blocks.items():
        _add_game_data(
            asm, start, data, _find_pointers(data) if start == PLAYER[0] else {}
        )
    return asm.executable(CHIP_MEMORY)


def _at(address: int) -> str:
    """Name a place in the game's program."""
    return f"game_{address:x}"


def _find_pointers(code: bytes) -> dict[int, int]:
    """Return the absolute addresses in the player, by where they are.

    It refers to nothing but itself and the song.
    """
    pointers = {}
    for at in range(0, len(code) - 3, 2):
        target = u32(code, at)
        inside = any(start <= target < end for start, end in (PLAYER, SONG))
        if inside and PLAYER[0] + at not in NOT_POINTERS:
            pointers[PLAYER[0] + at] = target
    return pointers


def _add_game_data(
    asm: Assembler, start: int, data: bytes, pointers: dict[int, int]
) -> None:
    at = start
    while at < start + len(data):
        asm.label(_at(at))
        if at in pointers:
            asm.words(_at(pointers[at]))
            # Nothing refers to the middle of a pointer.
            at += 4
        else:
            asm.blob(data[at - start : at - start + 1])
            at += 1


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, JSR, "silence")
    asm.words(0x41F9, 0x00DF, 0xF000)
    asm.words(0x317C, 0x00FF, 0x009E)  # no channel modulates another
    waves = [SQUARE_WAVE] * 3 + [NOISE]
    for channel, (start, end) in enumerate(waves):
        register = 0xA0 + 0x10 * channel
        asm.words(0x217C, _at(start), register)
        asm.words(0x317C, (end - start) // 2, register + 4)
        asm.words(0x317C, 0x007C, register + 6)
    asm.words(0x317C, 0x800F, 0x0096, 0x4279, _at(PHASE))
    asm.words(JSR, _at(START), *RESTORE, RTS)

    asm.label("end_sound")
    asm.words(*SAVE, JSR, "silence", *RESTORE, RTS)

    asm.label("silence")
    asm.words(0x41F9, 0x00DF, 0xF000, 0x7000)
    # Left on, the audio interrupts would never stop: nothing here answers them.
    asm.words(0x317C, 0x0780, 0x009A, 0x317C, 0x000F, 0x0096)
    for volume in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, volume)
    asm.label("unused_server")
    asm.words(RTS)

    # Same order as the interrupt in the game.
    asm.label("interrupt")
    asm.words(*SAVE, 0x2F0D)
    asm.words(JSR, _at(CHIP_TICK), 0x4A79, _at(PHASE))
    asm.branch(BNE, "play")
    asm.words(JSR, _at(SONG_TICK), JSR, _at(NOTE_TICK), 0x52B9, _at(SONG_CLOCK))
    asm.label("play")
    asm.words(JSR, _at(TO_PAULA), 0x2A5F, 0x4A79, _at(STOPPED))
    asm.branch(BEQ, "tick_done")
    asm.words(JSR, _at(START), 0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("tick_done")
    asm.words(*RESTORE, RTS)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        module = build_module(read_program(next(read_images(source))))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(
        target,
        source,
        "hellbent",
        ["Hellbent"],
        program=f"loaded at {PROGRAM:#x} from tracks {PROGRAM_TRACKS.start}-"
        f"{PROGRAM_TRACKS.stop - 1}",
        code=range(*PLAYER),
        start=START,
        song_tick=SONG_TICK,
        chip_tick=CHIP_TICK,
        song=range(*SONG),
        noise=range(*NOISE),
    )
    print(f"{target}: 1 song")


if __name__ == "__main__":
    main()
