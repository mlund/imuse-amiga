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
"""Build a DeliTracker custom module with the music of Magic Boy.

usage: mkmagicboy.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (2525). OUTFILE is a DeliTracker custom module. By convention its
name ends in .cus.

Each channel has a list of notes of its own, with a sample and a length for each. There
is a sample for every pitch, so all play at the same rate, and nothing keeps time but
the sound chip: it asks for the next note when one starts. The module has the game's
player, changed to run at any address.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks, u32
from amigahunk import CHIP_MEMORY, Assembler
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
    add_parts,
    add_servers,
    add_setup,
    add_texts,
    find_addresses,
)
from gameinfo import write_info

PROGRAM, LOAD, CONTENTS = "magic.bin", 0x400, 0x6E89C0D1

# Places in the program
PLAYER = range(0xD24E, 0xD4A2)
START, STOP, NEXT_NOTE = 0xD24E, 0xD328, 0xD436
CHANNELS = range(0xD54C, 0xD5A6)
CHANNEL_BYTES, HAS_EFFECTS = 22, 0xD5A4
SILENCE = 0x1B2FC  # a sample, which the player knows by its place

PERIOD = 0x246
SAMPLE_UNIT = 84  # bytes; the length of a note is in these too
END_OF_LIST = 0xFFFFFFFF
NOTE_BYTES = 6

# Songs: the place, the channel whose list decides the end, and how often that plays
SONGS = {
    "title": (0x2A6F0, 0, 1),
    # Its lists have 17, 19, 1 and 13 bars, so that it hardly ever repeats.
    "level selection": (0x2A710, 1, 4),
    "game": (0x2A720, 0, 1),
    "bonus room": (0x2A790, 0, 1),
    "continue": (0x2A700, 0, 4),
    "game start": (0x2A750, 0, 1),  # leads into "game"
    "level cleared": (0x2A770, 0, 1),
    "world cleared": (0x2A740, 0, 1),
    "bonus room found": (0x2A780, 0, 1),
    "game over": (0x2A760, 0, 1),
}

BPL = 0x6A00


class _Program:
    def __init__(self, data: bytes) -> None:
        self.data = data

    def part(self, start: int, stop: int) -> bytes:
        return self.data[start - LOAD : stop - LOAD]

    def long(self, at: int) -> int:
        return u32(self.data, at - LOAD)

    def sample(self, at: int) -> bytes:
        """Return a sample after its length, with the signs the sound chip needs."""
        size = SAMPLE_UNIT * int.from_bytes(self.part(at, at + 2), "big")
        sample = self.part(at + 2, at + 2 + size)
        return self.part(at, at + 2) + bytes(byte ^ 0x80 for byte in sample)


def build_module(program: bytes) -> bytes:
    if zlib.crc32(program) != CONTENTS:
        raise GameError("not a supported release")
    game = _Program(program)
    asm = Assembler()
    add_header(asm, "Magic Boy (Amiga, 1993), custom module", len(SONGS))
    add_setup(asm, PAL_CLOCK // 50)
    _add_player_functions(asm)
    add_servers(asm, [f"note_{channel}" for channel in range(4)])
    add_texts(asm, "Magic Boy", "Magic Boy", "John Dale")

    score, samples, addresses = _read_scores(game)
    player = game.part(PLAYER.start, PLAYER.stop)
    addresses |= find_addresses(player, PLAYER.start, {*CHANNELS, SILENCE})
    parts = {
        PLAYER.start: player,
        CHANNELS.start: game.part(CHANNELS.start, CHANNELS.stop),
        **{at: game.sample(at) for at in sorted({*samples, SILENCE})},
        score.start: game.part(score.start, score.stop),
    }
    labels = (START, STOP, NEXT_NOTE, HAS_EFFECTS, *_channels())
    add_parts(asm, parts, addresses, (*labels, *(song[0] for song in SONGS.values())))
    return asm.executable(CHIP_MEMORY)


def _channels() -> range:
    return range(CHANNELS.start, HAS_EFFECTS, CHANNEL_BYTES)[:4]


def _read_scores(game: _Program) -> tuple[range, set[int], set[int]]:
    """Return where the lists are, the samples they use, and where addresses are."""
    tables = [song[0] for song in SONGS.values()]
    addresses = {table + 4 * i for table in tables for i in range(4)}
    lists = [game.long(at) for at in addresses]
    samples, read, stop = set(), set(), 0
    while lists:
        at = lists.pop()
        while at not in read:
            read.add(at)
            if game.long(at) == END_OF_LIST:
                addresses.add(at + 4)
                lists.append(game.long(at + 4))
                stop = max(stop, at + 8)
                break
            addresses.add(at)
            samples.add(game.long(at))
            at += NOTE_BYTES
    return range(min(tables), stop), samples, addresses


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, JSR, f"at_{STOP:x}")
    asm.words(0x302D, 44, 0x5340, 0xC0FC, 12)  # (dtg_SndNum - 1) * 12
    asm.words(0x43F9, "songs", 0xD2C0, 0x2051)  # its place in a0
    asm.words(0x23E9, 4, "watched", 0x33E9, 8, "rounds", 0x4279, "is_last_note")
    asm.words(0x33FC, 0x00FF, 0x00DF, 0xF09E)  # no channel modulates another
    for register in (0xF0A6, 0xF0B6, 0xF0C6, 0xF0D6):
        asm.words(0x33FC, PERIOD, 0x00DF, register)
    asm.words(0x4279, f"at_{HAS_EFFECTS:x}")  # or they get two of the channels
    asm.words(JSR, f"at_{START:x}", *RESTORE, RTS)

    asm.label("end_sound")
    asm.words(*SAVE, JSR, f"at_{STOP:x}", *RESTORE, RTS)

    asm.label("interrupt")
    asm.words(*SAVE, 0x4A79, "rounds")
    asm.branch(BNE, "goes_on")
    asm.words(0x33FC, 0x7FFF, "rounds", 0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("goes_on")
    asm.words(*RESTORE, RTS)

    for channel, state in enumerate(_channels()):
        asm.label(f"note_{channel}")
        asm.words(*SAVE, 0x4DF9, f"at_{state:x}", JSR, "count_rounds")
        asm.words(JSR, f"at_{NEXT_NOTE:x}")
        asm.words(0x33FC, 0x0080 << channel, 0x00DF, 0xF09C, *RESTORE, RTS)

    # The player is a note ahead: a round ends one call after it gets to the list's end.
    asm.label("count_rounds")
    asm.words(0xBDF9, "watched")
    asm.branch(BNE, "counted")
    asm.words(0x4A79, "is_last_note")
    asm.branch(BEQ, "same_round")
    asm.words(0x4279, "is_last_note", 0x5379, "rounds")
    asm.label("same_round")
    asm.words(0x4A6E, 8)  # what is left of this note
    asm.branch(BNE, "counted")
    asm.words(0x2056, 0x4A90)
    asm.branch(BPL, "counted")
    asm.words(0x33FC, 1, "is_last_note")
    asm.label("counted")
    asm.words(RTS)

    asm.label("watched")
    asm.words(0, 0)
    asm.label("rounds")
    asm.words(0)
    asm.label("is_last_note")
    asm.words(0)
    asm.label("songs")
    for place, channel, rounds in SONGS.values():
        asm.words(f"at_{place:x}", f"at_{_channels()[channel]:x}", rounds, 0)


def _read_program(source: Path) -> bytes:
    for disk in read_disks(source):
        for name, data in adf_tree(disk):
            if name == PROGRAM:
                return data
    raise GameError("not a supported game")


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        module = build_module(_read_program(source))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, source, "magicboy", SONGS, start=START, next_note=NEXT_NOTE)
    print(f"{target}: {len(module)} bytes, {len(SONGS)} subsongs")


if __name__ == "__main__":
    main()
