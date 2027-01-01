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
"""Build a DeliTracker custom module from two football games with music by Source.

usage: mksource.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip: EuroSoccer '88 (0679) or Peter Beardsley's International Football
(0952). OUTFILE is a DeliTracker custom module. By convention its name ends in .cus.

Both games have the same tune, samples and player. The player starts a timer that runs
once, and starts it again at each interrupt. DeliTracker's timer would take a new speed
one interrupt late, so the module keeps the game's. It uses the other timer chip, as the
game's own one also serves the keyboard.

A voice stops only at the end of a sample value. The player waits for that in a loop
which is often too short in UADE, and may be now and then on an Amiga. The new note is
then lost, and the sample before it goes on. The module counts screen lines instead.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from itertools import pairwise
from pathlib import Path
from typing import NamedTuple

from amigadisk import GameError, read_disks, u32
from amigahunk import CHIP_MEMORY, Assembler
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


class Game(NamedTuple):
    key: str
    title: str
    size: int  # of the program; the samples follow it in memory
    player: int  # the place of the player in the program


class Part(NamedTuple):
    track: int
    place: int  # after the program
    size: int


YEAR = 1988
TRACK_BYTES = 0x1600
PROGRAM = 0x82A1C  # on the disk, which has no file system; loads at address 0
GAMES = {  # by CRC of the program
    0xE31B7393: Game("eurosoccer88", "EuroSoccer '88", 0x14CC6, 0x125DA),
    0x0D80EF66: Game(
        "beardsley", "Peter Beardsley's International Football", 0x14CA6, 0x125BC
    ),
}
# In the order the games load them, as the first is too long and partly replaced
PARTS = (
    Part(track=0x32, place=0, size=0xF6E4),
    Part(track=0x3E, place=0x76E6, size=0x7FFE),
    Part(track=0x47, place=0xF6E4, size=0x6532),
    Part(track=0x4C, place=0x15C16, size=0x2A7E),
)
PARTS_CRC = 0xC7D14EA1
SAMPLES = range(0x15C16)  # in the memory that the parts fill
UNUSED = range(0x30D6, 0x76E6)  # samples without a note

# Places in the player, from its start
TICK = 0x146
CODE = range(0x2B4)
SONG_TIME = 0x31A
STATUS = 0x324  # what the timer chip gave as the reason for the interrupt
PLAYER = range(0xF28)  # with its variables and one silent word
CONVERT = range(0x30, 0x44)  # makes the samples signed, so it may run only once
REPEAT = range(0x202, 0x20C)
NOT_A_POINTER = 0x24A  # two instructions that look like an address
POINTERS = 50
WAITS = {0x278: "wait_stop", 0x296: "wait_start"}  # loops of six bytes
STOP_LINES, START_LINES = 5, 3

NOP = 0x4E71
TIMER_VECTOR = 0x78
CHIP = {  # registers of the game's timer, and the same ones in the other chip
    0xBFE601: 0xBFD600,
    0xBFE701: 0xBFD700,
    0xBFED01: 0xBFDD00,
    0xBFEF01: 0xBFDF00,
}


def read_game(source: Path) -> tuple[Game, bytes]:
    """Return the game and its memory, once it has loaded the music."""
    disk = next(read_disks(source))
    programs = {g.size: disk[PROGRAM : PROGRAM + g.size] for g in GAMES.values()}
    found = ((GAMES.get(zlib.crc32(program)), program) for program in programs.values())
    game, program = next((pair for pair in found if pair[0]), (None, b""))
    if not game:
        raise GameError("not a supported release")
    music = bytearray(PARTS[-1].place + PARTS[-1].size)
    for part in PARTS:
        start = part.track * TRACK_BYTES
        music[part.place : part.place + part.size] = disk[start : start + part.size]
    if zlib.crc32(music) != PARTS_CRC:
        raise GameError("the music differs from the supported release")
    return game, program + music


def build_module(game: Game, memory: bytes) -> bytes:
    asm = Assembler()
    add_header(asm, f"{game.title} (Amiga, {YEAR}), custom module", 1)
    add_setup(asm, 0)
    _add_player_functions(asm)
    add_servers(asm, ["unused_server"] * 4)
    asm.label("unused_server")
    asm.words(RTS)
    add_texts(asm, game.title, game.title, "Source")
    asm.label("globals")
    asm.words(0, 0)
    asm.label("old_vector")
    asm.words(0, 0)
    asm.align(4)
    _add_game(asm, game, memory)
    return asm.executable(CHIP_MEMORY)


def _add_game(asm: Assembler, game: Game, memory: bytes) -> None:
    """Add the player and the music, with addresses made relative to the module."""
    player = bytearray(memory[game.player : game.player + len(PLAYER)])
    for part in CONVERT, REPEAT:
        player[part.start : part.stop] = struct.pack(">H", NOP) * (len(part) // 2)
    struct.pack_into(">H", player, REPEAT.start, JSR)
    for at in WAITS:
        struct.pack_into(">H4x", player, at, JSR)
    music = bytearray(memory[game.size :])
    for at in SAMPLES:
        music[at] ^= 0x80

    names = {REPEAT.start + 2: "repeat"} | {at + 2: to for at, to in WAITS.items()}
    targets = {0: "setup", TICK: "tick", SONG_TIME: "song_time", STATUS: "status"}
    music_targets = {PARTS[-1].place: "song"}
    for at in {*CODE[:-2:2]} - {NOT_A_POINTER}:
        to = u32(player, at)
        if other := CHIP.get(to):
            struct.pack_into(">I", player, at, other)
        elif to - game.player in PLAYER:
            names[at] = targets.setdefault(to - game.player, f"player_{to:x}")
        elif to - game.size in range(len(music)):
            names[at] = music_targets.setdefault(to - game.size, f"music_{to:x}")
    if len(names) != POINTERS:
        raise GameError(f"{len(names)} addresses in the player, not {POINTERS}")
    _add_pieces(asm, player, targets, names)
    _add_pieces(asm, music[: UNUSED.start], music_targets, {})
    _add_pieces(asm, music, music_targets, {}, UNUSED.stop)


def _add_pieces(
    asm: Assembler,
    data: bytes,
    targets: dict[int, str],
    names: dict[int, str],
    first: int = 0,
) -> None:
    """Add data from first on, with labels at targets and addresses for names."""
    cuts = {first, len(data), *targets, *names, *(at + 4 for at in names)}
    for start, stop in pairwise(sorted(at for at in cuts if first <= at <= len(data))):
        if start in targets:
            asm.label(targets[start])
        if start in names:
            asm.words(names[start])
        else:
            asm.blob(data[start:stop])


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals, and the interrupt."""
    asm.label("init_sound")
    asm.words(*SAVE, 0x23CD, "globals")
    asm.words(0x23F8, TIMER_VECTOR, "old_vector", 0x21FC, "timer", TIMER_VECTOR)
    asm.words(0x33FC, 0xA000, 0x00DF, 0xF09A)  # UADE has these interrupts off
    asm.words(JSR, "setup", *RESTORE, RTS)

    asm.label("end_sound")
    asm.words(0x13FC, 0x0002, 0x00BF, 0xDD00)  # no more requests from the timer
    asm.words(0x13FC, 0x0000, 0x00BF, 0xDF00)
    asm.words(0x21F9, "old_vector", TIMER_VECTOR)
    asm.words(0x33FC, 0x000F, 0x00DF, 0xF096)
    for volume in (0xF0A8, 0xF0B8, 0xF0C8, 0xF0D8):
        asm.words(0x4279, 0x00DF, volume)
    asm.label("interrupt")  # DeliTracker's, which has no use here
    asm.words(RTS)

    asm.label("timer")  # as slow as in the game, since it delays the next interrupt
    asm.words(0x48E7, 0xC0C0, 0x41F9, 0x00DF, 0xF000, 0x43F9, 0x00BF, 0xD000)
    asm.words(0x1029, 0x0D00, 0x13C0, "status", JSR, "tick")
    asm.words(0x317C, 0x2000, 0x009C, 0x4CDF, 0x0303, 0x4E73)

    asm.label("wait_stop")  # d6 is free here, and a6 points at the chips
    asm.words(0x7C00 | STOP_LINES - 1)
    asm.branch(BRA, "wait_lines")
    asm.label("wait_start")
    asm.words(0x7C00 | START_LINES - 1)
    asm.label("wait_lines")
    asm.words(0x3F00)
    asm.label("next_line")
    asm.words(0x102E, 6)
    asm.label("same_line")
    asm.words(0xB02E, 6)
    asm.branch(BEQ, "same_line")
    asm.words(0x51CE, 0xFFF4, 0x301F, RTS)

    asm.label("repeat")  # the timer's interrupt has saved the registers
    asm.words(0x23F9, "song", "song_time")
    asm.words(0x2A79, "globals", 0x206D, 92, CALL_A0, RTS)  # dtg_SongEnd


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        game, memory = read_game(source)
        module = build_module(game, memory)
    except (GameError, OSError, zipfile.BadZipFile) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(
        target,
        source,
        game.key,
        ["Title"],
        program=PROGRAM,
        start=game.player,
        tick=game.player + TICK,
        song=game.size + PARTS[-1].place,
    )
    print(f"{target}: {len(module)} bytes, 1 song")


if __name__ == "__main__":
    main()
