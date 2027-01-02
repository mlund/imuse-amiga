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
"""Build a DeliTracker custom module with the music of two games by Impressions.

usage: mkimpressions.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip of D-Day (0455) or Ultimate Soccer Manager (2613). OUTFILE is a
DeliTracker custom module. By convention its name ends in .cus.

Each music file has its own player, which hooks itself into the system. The module calls
the player instead, and does its timing of the sound chip by waiting. It also finds the
end of a song, which the games repeat forever.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks
from amigahunk import CHIP_MEMORY, Assembler
from custom import (
    BEQ,
    BHI,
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

FRAME = 14209  # the timer's value for a screen of 313 lines
JMP = 0x4EF9
WAIT_LINES = 9  # as long as the players' own wait for the sound chip


@dataclass(frozen=True)
class Player:
    """Places in one of the two versions of the player."""

    hooks: int  # where the start hooks into the system
    hooks_end: int
    tick: int
    start_sound: int  # also by a hook
    start_sound_end: int
    start_over: int
    state: int


PLAYERS = (
    Player(0xE6, 0x136, 0x1B2, 0x2EA, 0x2FE, 0x330, 0x5E6),
    Player(0x10E, 0x15E, 0x1DA, 0x314, 0x328, 0x35A, 0x610),
)
# In the player's state
POSITION, CHANNELS_ON, LOOPS = 0xA, 0x14, (0x62, 0x82, 0xA2, 0xC2)


@dataclass(frozen=True)
class Tune:
    file: str
    crc: int
    player: Player
    songs: dict[str, int]  # the number that starts each


@dataclass(frozen=True)
class Game:
    title: str
    tunes: tuple[Tune, ...]


GAMES = {
    "dday": Game(
        "D-Day - The Beginning of the End",
        (
            Tune("title.mus", 0x0AA0C016, PLAYERS[0], {"title": 0}),
            Tune(
                "ingame.mus",
                0xA0693B2D,
                PLAYERS[1],
                {"ingame 1": 0, "ingame 2": 1, "ingame 3": 2},
            ),
        ),
    ),
    "ultimatesoccermanager": Game(
        "Ultimate Soccer Manager",
        (
            Tune("title.mus", 0x72AB609B, PLAYERS[0], {"title": 0}),
            Tune("ingame.mus", 0x5072D389, PLAYERS[0], {"ingame": 0}),
        ),
    ),
}


def read_game(source: Path) -> tuple[str, list[bytes]]:
    """Return which game it is, and its music files."""
    files = {}
    for disk in read_disks(source):
        try:
            files |= {zlib.crc32(data): data for _, data in adf_tree(disk)}
        except GameError:
            continue
    for name, game in GAMES.items():
        if all(tune.crc in files for tune in game.tunes):
            return name, [files[tune.crc] for tune in game.tunes]
    raise GameError("not a supported game")


def build_module(game: Game, files: list[bytes]) -> bytes:
    asm = Assembler()
    songs = [(i, n) for i, t in enumerate(game.tunes) for n in t.songs.values()]
    add_header(asm, f"{game.title} (Amiga), custom module", len(songs))
    add_setup(asm, FRAME)
    _add_player_functions(asm)
    add_servers(asm, ["unused_server"] * 4)
    asm.label("unused_server")
    asm.words(RTS)
    add_texts(asm, game.title, game.title, "unknown")
    asm.align(2)
    asm.label("songs")
    for tune, number in songs:
        asm.words(f"start_{tune}", f"tick_{tune}", f"position_{tune}", number, 0)
    for i, (tune, data) in enumerate(zip(game.tunes, files, strict=True)):
        _add_tune(asm, i, tune.player, data)
    return asm.executable(CHIP_MEMORY)


def _add_tune(asm: Assembler, number: int, player: Player, data: bytes) -> None:
    """Add a music file. Jumps to our code replace its hooks into the system."""
    code = bytearray(data + bytes(len(data) % 2))
    sound, wrap = player.hooks + 4, player.hooks + 10  # in the space of the hooks
    for at, to in (
        (player.hooks, player.hooks_end),
        (player.start_sound, sound),
        (player.start_over, wrap),
    ):
        struct.pack_into(">Hh", code, at, BRA, to - at - 2)
    places = {
        0: f"start_{number}",
        player.tick: f"tick_{number}",
        player.start_sound_end: f"sound_started_{number}",
        player.state + POSITION: f"position_{number}",
        player.state + CHANNELS_ON: f"channels_on_{number}",
    }
    places |= {player.state + at: f"loop_{number}_{i}" for i, at in enumerate(LOOPS)}
    places |= {
        player.state + at + 4: f"length_{number}_{i}" for i, at in enumerate(LOOPS)
    }
    jumps = {sound: f"start_sound_{number}", wrap: "start_over"}
    asm.align(4)
    edges = sorted({*places, *jumps, *(at + 6 for at in jumps), len(code)})
    for start, end in pairwise(edges):
        if start in places:
            asm.label(places[start])
        if start in jumps:
            asm.words(JMP, jumps[start])
        else:
            asm.blob(bytes(code[start:end]))

    asm.label(f"start_sound_{number}")
    asm.words(0x48E7, 0xC080, JSR, "wait", 0x41F9, 0x00DF, 0xF000)  # d0-d1/a0
    asm.words(0x33F9, f"channels_on_{number}", 0x00DF, 0xF096, JSR, "wait")
    for i in range(len(LOOPS)):
        asm.words(0x2179, f"loop_{number}_{i}", 0xD0 - 16 * i)
        asm.words(0x3179, f"length_{number}_{i}", 0xD4 - 16 * i)
    asm.words(0x4CDF, 0x0103, JMP, f"sound_started_{number}")


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, JSR, "silence", 0x302D, 44, 0x5340)  # dtg_SndNum, 1 is the first
    asm.words(0xE948, 0x41F9, "songs", 0xD0C0)  # 16 bytes each
    asm.words(0x23C8, "song", 0x2250, 0x3228, 12, 0x4E91)  # the number in d1
    asm.words(0x4239, "has_ended", *RESTORE, RTS)
    asm.label("song")
    asm.words(0, 0)
    asm.label("has_ended")
    asm.words(0)

    asm.label("end_sound")
    asm.words(*SAVE, JSR, "silence", *RESTORE, RTS)

    asm.label("silence")
    asm.words(0x41F9, 0x00DF, 0xF000, 0x7000)
    asm.words(0x317C, 0x0780, 0x009A, 0x317C, 0x000F, 0x0096)
    for register in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, register)
    asm.words(RTS)

    asm.label("wait")
    asm.words(0x323C, WAIT_LINES - 1)
    asm.words(0x1039, 0x00DF, 0xF006)
    asm.label("same_line")
    asm.words(0xB039, 0x00DF, 0xF006)
    asm.branch(BEQ, "same_line")
    asm.words(0x51C9, 0xFFF0, RTS)  # dbra d1, to the line after the first

    asm.label("start_over")
    asm.words(0x3CA8, 0xFFFE, 0x50F9, "has_ended", RTS)  # what the jump replaced

    asm.label("interrupt")
    asm.words(*SAVE, 0x2079, "song", 0x2468, 8, 0x3F12)  # the position before
    asm.words(0x2F0D, 0x2F0A, 0x2068, 4, 0x4E90, 0x245F, 0x2A5F)
    asm.words(0x301F, 0xB052)  # a jump back ends a song too
    asm.branch(BHI, "song_ends")
    asm.words(0x4A39, "has_ended")
    asm.branch(BEQ, "tick_done")
    asm.label("song_ends")
    asm.words(0x4239, "has_ended", 0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("tick_done")
    asm.words(*RESTORE, RTS)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        name, files = read_game(source)
        module = build_module(GAMES[name], files)
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    songs = [song for tune in GAMES[name].tunes for song in tune.songs]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, source, name, songs)
    print(f"{target}: {len(module)} bytes, {len(songs)} songs")


if __name__ == "__main__":
    main()
