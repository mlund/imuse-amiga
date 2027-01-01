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
"""Rip the music of Mouse Trap for the Amiga.

usage: mkmousetrap.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (0235). OUTFILE gets a custom module with the game's one song,
played by the game's own code. By convention its name ends in .cus.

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

PROGRAM, SONG, SOUNDS = "mousetrap", "cakewalk.sng", "soudata.bin"

# Where things are in the game's program
PLAYER = 0x1EEC  # up to the end of the song
START_CODE = (0x418C, 0x4206)
SOUND_TABLE, SOUNDS_READ = 0x237A, 0x2D0
SCORE, SCORE_ROOM, NOTES = 0x26AA, 0x1360, 0x28BE
COUNTDOWN, POSITION, NEXT_VOICE, PLAYING = 0x1F54, 0x1F58, 0x1F5C, 0x1F60
VOICES, VOICES_SIZE = 0x2326, 0x54
TICK, RESTART, START_VOICES = 0x21B4, 0x2080, 0x418C
WAVE, WAVE_COPY, WAVE_POINTER = 0x41FE, 0x4192, 0x41F4

FRAME = round(PAL_CLOCK * 313 * 227 / 3546895)  # the display's, a bit over 1/50 s
RESTART_CODE = bytes.fromhex("2a7c000028be4e75")
WAVE_ADDRESS = bytes.fromhex("00035fe0")  # fixed in the game


def read_files(source: Path) -> dict[str, bytes]:
    wanted = {PROGRAM, SONG, SOUNDS}
    files = {
        name: data
        for disk in read_disks(source)
        for name, data in adf_tree(disk)
        if name in wanted
    }
    if missing := wanted - files.keys():
        raise GameError(f"missing or damaged: {', '.join(sorted(missing))}")
    return files


def build_module(files: dict[str, bytes]) -> bytes:
    image, pointers = load_executable(files[PROGRAM], 0)
    sounds, song = files[SOUNDS][:SOUNDS_READ], files[SONG]
    song += bytes(len(song) % 2)  # code follows, which needs an even address
    if (
        image[RESTART : RESTART + 8] != RESTART_CODE
        or image[WAVE_COPY : WAVE_COPY + 4] != WAVE_ADDRESS
        or image[WAVE_POINTER : WAVE_POINTER + 4] != WAVE_ADDRESS
        or len(song) > SCORE_ROOM
    ):
        raise GameError("not a supported release")
    # The game also reads its files to these places.
    image[SOUND_TABLE : SOUND_TABLE + len(sounds)] = sounds
    image[SCORE : SCORE + len(song)] = song

    asm = Assembler()
    add_header(asm, "Mouse Trap (Amiga, 1987), custom module", 1)
    add_setup(asm, FRAME)
    _add_player_functions(asm)
    add_servers(asm, ["unused_server"] * 4)
    add_texts(asm, "Mouse Trap", "Mouse Trap", "Claude Debussy (composer)")

    links = {at: _at(target) for at, target in pointers.items()}
    # The game copies its wave to a fixed address. Here it stays in place.
    links |= {WAVE_COPY: _at(WAVE), WAVE_POINTER: _at(WAVE)}
    struct.pack_into(">H", image, RESTART, JSR)
    links[RESTART + 2] = "restart"
    for block in ((PLAYER, SCORE + len(song)), START_CODE):
        _add_game_code(asm, bytes(image), links, *block)
    return asm.executable(CHIP_MEMORY)


def _at(address: int) -> str:
    """Name a place in the game's program."""
    return f"game_{address:x}"


def _add_game_code(
    asm: Assembler, image: bytes, links: dict[int, str], start: int, end: int
) -> None:
    at = start
    while at < end:
        asm.label(_at(at))
        if at in links:
            asm.words(links[at])
            # Nothing refers to the middle of a pointer.
            at += 4
        else:
            asm.blob(image[at : at + 2])
            at += 2


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, JSR, "silence")
    asm.words(0x41F9, _at(VOICES), 0x7000 | (VOICES_SIZE // 4 - 1))
    asm.words(0x4298, 0x51C8, 0xFFFC)  # clear them
    asm.words(0x23FC, 0, 1, _at(COUNTDOWN), 0x23FC, _at(NOTES), _at(POSITION))
    asm.words(0x4279, _at(NEXT_VOICE), 0x4279, "looped")
    asm.words(0x33FC, 0xFFFF, _at(PLAYING))
    asm.words(JSR, _at(START_VOICES), *RESTORE, RTS)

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

    asm.label("interrupt")
    asm.words(*SAVE, JSR, _at(TICK), 0x4A79, "looped")
    asm.branch(BEQ, "tick_done")
    asm.words(0x4279, "looped", 0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("tick_done")
    asm.words(*RESTORE, RTS)

    asm.label("restart")
    asm.words(0x33FC, 1, "looped", 0x2A7C, _at(NOTES), RTS)
    asm.label("looped")
    asm.words(0)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        module = build_module(read_files(source))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(
        target,
        source,
        "mousetrap",
        ["Golliwog's Cakewalk"],
        program=PROGRAM,
        code=[range(PLAYER, SCORE), range(*START_CODE)],
        start=START_VOICES,
        tick=TICK,
        score=SCORE,
    )
    print(f"{target}: 1 song")


if __name__ == "__main__":
    main()
