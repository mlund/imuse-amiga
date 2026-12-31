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
"""Rip the music of Wrangler for the Amiga.

usage: mkwrangler.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (2980). OUTFILE gets a custom module with both songs, played by
the game's own code. By convention its name ends in .cus.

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
    BRA,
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

PROGRAM = "rcode.prg"
SCORES = {"finalmix2.smus": 0xC58, "founts4.smus": 0x478}  # as the game packs them
SONGS = list(SCORES)

# Where things are in the game's program
PLAYER = (0x28E12, 0x29A3C)
START_CODE = (0x2A0A6, 0x2A1AC)
STARTS = (0x2A12E, 0x2A0A6)  # by song
SILENCE, SCORE = 0x28E1A, 0x28E1E  # pointers
TICK, DELAY, AFTER_DELAY = 0x290EC, 0x2919E, 0x291A8
FINISHED_TRACKS, LOOPED = 0x290D0, 0x290D4
SAMPLE_ENDED, SAMPLE_ENDED_RTE = 0x297F2, 0x29950
READ_INSTRUMENT = 0x29952
NEXT_HANDLER, MUTED = 0x285CE, 0x30AD0
INSTRUMENTS = {
    "bass2": 0x29A0C,
    "bassguitar": 0x29A14,
    "snare": 0x29A1C,
    "acoustic_guitar": 0x29A2C,
}

FRAME = round(PAL_CLOCK * 313 * 227 / 3546895)  # the display's, a bit over 1/50 s
SILENT_BYTES = 100
REST_OF_DELAY = 48  # display lines, after one frame
JMP, NOP, RTE = 0x4EF9, 0x4E71, 0x4E73
DELAY_CODE = bytes.fromhex("203c0000400051c8fffe")


def read_files(source: Path) -> dict[str, bytes]:
    wanted = {PROGRAM, *SCORES, *INSTRUMENTS}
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
    if (
        image[DELAY:AFTER_DELAY] != DELAY_CODE
        or image[SAMPLE_ENDED_RTE : SAMPLE_ENDED_RTE + 2] != struct.pack(">H", RTE)
        or any(len(files[name]) != size for name, size in SCORES.items())
    ):
        raise GameError("not a supported release")
    asm = Assembler()
    add_header(asm, "Wrangler (Amiga, 1989), custom module", len(SONGS))
    add_setup(asm, FRAME)
    _add_player_functions(asm)
    _add_interrupt(asm)
    add_servers(asm, [_at(SAMPLE_ENDED)] * 4)
    add_texts(asm, "Wrangler SMUS", "Wrangler", "Graham Bevins")

    links = {at: _at(target) for at, target in pointers.items()}
    links |= {SILENCE: "silent_sample", SCORE: "scores"}
    # Interrupts end differently here, and nobody else may wait for ours.
    struct.pack_into(">H", image, SAMPLE_ENDED_RTE, RTS)
    struct.pack_into(">H4x2H", image, DELAY, JMP, NOP, NOP)
    links[DELAY + 2] = "pause"
    for block in (PLAYER, START_CODE):
        _add_game_code(asm, bytes(image), links, *block)
    asm.label(_at(NEXT_HANDLER))
    asm.words(RTS)
    asm.label(_at(MUTED))
    asm.words(0)

    asm.label("silent_sample")
    asm.blob(bytes(SILENT_BYTES))
    asm.label("scores")
    for name in SONGS:
        asm.blob(files[name])
    for name in INSTRUMENTS:
        asm.align(2)
        asm.label(name)
        asm.blob(files[name])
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
    asm.words(0x4279, "paused", 0x4279, _at(FINISHED_TRACKS))
    for name, slot in INSTRUMENTS.items():
        asm.words(0x41F9, name, 0x43F9, _at(slot), JSR, _at(READ_INSTRUMENT))
    asm.words(0x302D, 44, 0x5340, 0xE548)  # (dtg_SndNum - 1) * 4
    asm.words(0x41F9, "starts", 0x2070, 0x0000, CALL_A0)
    asm.words(0x33FC, 0x8380, 0x00DF, 0xF09A)  # interrupts of the three channels
    asm.words(*RESTORE, RTS)
    asm.label("starts")
    asm.words(*map(_at, STARTS))

    asm.label("end_sound")
    asm.words(*SAVE, JSR, "silence", *RESTORE, RTS)

    asm.label("silence")
    asm.words(0x41F9, 0x00DF, 0xF000, 0x7000)
    asm.words(0x317C, 0x0780, 0x009A, 0x317C, 0x000F, 0x0096)
    for volume in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, volume)
    asm.words(RTS)


def _add_interrupt(asm: Assembler) -> None:
    """Add the player's tick, in two parts.

    When a note is due, the game stops the channels and then waits in its interrupt for
    just over a frame, so that it misses the next one. This slows the music down.
    Returning until that next frame gives the same tempo on any computer. The rest of
    the wait matters too: a channel can take 18.5 ms to stop.
    """
    asm.label("interrupt")
    asm.words(*SAVE, 0x4A79, "paused")
    asm.branch(BNE, "resume")
    asm.words(JSR, _at(TICK))
    asm.branch(BRA, "check_end")
    asm.label("resume")
    asm.words(0x4279, "paused", JSR, "after_pause")
    asm.label("check_end")
    asm.words(0x4A79, _at(LOOPED))
    asm.branch(BEQ, "tick_done")
    asm.words(0x4279, _at(LOOPED), 0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("tick_done")
    asm.words(*RESTORE, RTS)

    asm.label("pause")  # with all registers on the stack
    asm.words(0x33FC, 1, "paused", 0x4CDF, 0x7FFF, RTS)
    asm.label("after_pause")
    asm.words(0x48E7, 0xFFFE)
    asm.words(0x7200 | REST_OF_DELAY, 0x1039, 0x00DF, 0xF006)  # count lines
    asm.words(0xB039, 0x00DF, 0xF006, 0x67F8, 0x51C9, 0xFFF0)
    asm.words(JMP, _at(AFTER_DELAY))
    asm.label("paused")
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
        "wrangler",
        [name.removesuffix(".smus") for name in SONGS],
        program=PROGRAM,
        code=[range(*PLAYER), range(*START_CODE)],
        start=STARTS,
        tick=TICK,
        audio_interrupt=SAMPLE_ENDED,
    )
    print(f"{target}: {len(SONGS)} songs")


if __name__ == "__main__":
    main()
