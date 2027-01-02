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
"""Build a DeliTracker custom module with the music of games written in AMOS.

usage: mkamos.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip of Amiga Cricket (3046), The Cool Croc Twins (0920), Fun School
Special - Spelling Fair (2934), Matrix (1419), Das Punica Computerspiel (1812) or
Postman Pat 3 (2614). OUTFILE is a DeliTracker custom module. By convention its name
ends in .cus.

UADE has a player for AMOS's music banks, but it ignores the volumes that AMOS sets,
takes one song only, and stays silent with some banks. So the module has AMOS's own
player, as it is in the game, with the banks.

The licence above covers this script, not the music.
"""

import re
import struct
import sys
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

import bytekiller
from amigadisk import GameError, adf_tree, read_disks, u32
from amigahunk import CHIP_MEMORY, Assembler
from custom import (
    BEQ,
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

FRAME = 14209  # the timer's value for a screen of 313 lines, which AMOS counts
BANK_HEADER = b"AmBk"
BODY = 20  # a bank's contents, after its header
LINKED_BANK = re.compile(
    rb"[\xC0\x80]\x00(..)\x00\x03\x00\x00Music   ", re.S
)  # in a program

# The player's places, which differ between AMOS and AMOS Professional
PLAY = re.compile(
    rb"\x26\x1b\x63\x00..\x2f\x0b(?:\x47\xfa..|\x26\x6d\x00\xf8)\x4a\xab\x00(.)", re.S
)
PLAY_BYTES = 0xB0
TICK = re.compile(rb"\x47\xfa(..)\x30\x2b\x00\x1c\x67\x00", re.S)
START_OVER = re.compile(rb"\x20\x6c\x00\x0c\x60")  # movea.l 12(a4),a0; bra.b
WAVE = re.compile(rb"\x41\xfa(..)\xe4\x48", re.S)
PITCHES = re.compile(rb"\x41\xfa(..)\x76\x24", re.S)
PITCHES_BYTES, WAVE_BYTES = 2 * 38, 32

# In the player's data. All but the first move up when BANK does: AMOS Professional has
# FULL_COUNT there, which AMOS has in its code
PLAYING, FULL_COUNT, BANK = 4, 0x76, 0x76
INSTRUMENTS, SONGS, PATTERNS, COUNT = 0x7E, 0x82, 0x86, 0x8A
VOLUME, VOICES, PAUSED, CHIP = 0x8C, 0x8E, 0x90, 0x92
TEMPO = 0xA2  # in the song's own data
DATA_BYTES = 0xA4 + 3 * 0xA8
DATA_POINTER = 0xF8  # in AMOS Professional's globals


@dataclass(frozen=True)
class Game:
    title: str
    author: str
    player: str  # the file with AMOS's player
    songs: dict[str, tuple[str, int]]  # the bank, and the song's number in it
    volume: int = 63  # that the game sets, or else AMOS's
    tempo: int = 0  # that the game sets, or else the song's


GAMES = {
    "amigacricket": Game(
        "Amiga Cricket",
        "unknown",
        "music",
        {"music": ("music.abk", 1), "music 2": ("music2.abk", 1)},
    ),
    "coolcroctwins": Game(
        "The Cool Croc Twins",
        "unknown",
        "cct",
        {
            "titlescreen": ("mmex.abk", 8),
            "funkyb": ("mmex.abk", 1),
            "funkyc": ("mmex.abk", 2),
            "punkyb": ("mmex.abk", 3),
            "punkyc": ("mmex.abk", 4),
            "winscreen": ("mmex.abk", 5),
            "perdu": ("mmex.abk", 6),
            "gameover": ("mmex.abk", 7),
            "stress": ("mmex.abk", 9),
            "endofgame": ("mmex.abk", 10),
        },
    ),
    "spellingfair": Game(
        "Fun School Special - Spelling Fair",
        "unknown",
        "options",
        {
            "title": ("titletune.abk", 1),
            "coconut": ("coconutshy.abk", 1),
            "word juggle": ("wordjuggle.abk", 1),
            "circus word": ("circusword.abk", 1),
            "haunted house": ("haunt.abk", 1),
            "haunted house 2": ("hauntedhouse.abk", 1),
            "mechanical grab": ("mechanicalgrab.abk", 1),
            "test your strength": ("teststrength.abk", 1),
        },
    ),
    "matrix": Game("Matrix", "unknown", "03", {"mat": ("intexa.asm", 1)}, 32),
    "punica": Game(
        "Das Punica Computerspiel",
        "unknown",
        "punica",
        {
            "startmusik": ("data9", 1),
            "orientmusik": ("data10", 1),
            "kamelmusik": ("data7", 1),
            "mumien": ("data21", 1),
            "punica": ("data20", 1),
            "song3": ("data4", 1),
            "ok": ("data5", 1),
            "soundende": ("data8", 1),
        },
        56,
    ),
    "postmanpat3": Game(
        "Postman Pat 3 - To the Rescue!", "unknown", "pp3", {"pat": ("pp3", 1)}, 56, 15
    ),
}


PACKED_TAG = b"xVdg"  # before the sizes and ByteKiller data, in a compiled program


@dataclass(frozen=True)
class Player:
    """AMOS's player, which runs at any address."""

    code: bytes
    play: int  # places in it
    tick: int
    start_over: int
    data: int
    shift: int  # of the data


def _find(
    pattern: re.Pattern[bytes], program: bytes, start: int = 0
) -> re.Match[bytes]:
    found = pattern.search(program, start)
    if not found:
        raise GameError("AMOS's player is not in the program")
    return found


def _target(found: re.Match[bytes]) -> int:
    """Return where an instruction's operand, which is relative to itself, points."""
    return found.start() + 2 + int.from_bytes(found[1], "big", signed=True)


def _unpack_parts(program: bytes) -> Iterator[bytes]:
    for found in re.finditer(PACKED_TAG, program):
        start = found.end() + 8
        size, packed_size = struct.unpack_from(">2I", program, found.end())
        if packed_size <= min(
            size, len(program) - start
        ):  # else it's the loader's code
            yield bytekiller.unpack(program[start : start + packed_size])


def find_player(program: bytes) -> Player:
    if not PLAY.search(program):
        program = next((p for p in _unpack_parts(program) if PLAY.search(p)), program)
    found = _find(PLAY, program)
    play, shift = found.start(), found[1][0] - BANK
    ticks = [_target(m) for m in TICK.finditer(program)]
    if len(ticks) != 1 or shift not in (0, 2):
        raise GameError("not a supported version of AMOS")
    tick, data = _find(TICK, program).start(), ticks[0]
    start_over = _find(START_OVER, program, tick).start()
    start = min(play, tick)
    end = max(
        play + PLAY_BYTES,
        data + DATA_BYTES + shift,
        _target(_find(PITCHES, program, tick)) + PITCHES_BYTES,
        _target(_find(WAVE, program, tick)) + WAVE_BYTES,
    )
    if not start <= start_over < data < end < start + 0x2000:
        raise GameError("not a supported version of AMOS")
    places = (place - start for place in (play, tick, start_over, data))
    return Player(program[start:end], *places, shift)


def _find_bank(data: bytes) -> bytes:
    """Return a bank, from a file of its own or from a compiled program."""
    if data.startswith(BANK_HEADER):
        return data
    if not (found := LINKED_BANK.search(data)):
        raise GameError("the music is not in AMOS's format")
    size = int.from_bytes(found[1], "big")  # with the name
    return BANK_HEADER.ljust(BODY, b"\0") + data[found.end() :][: size - 8]


def read_game(source: Path) -> tuple[str, Player, dict[str, bytes]]:
    """Return which game it is, its player and the banks of its songs."""
    files: dict[str, bytes] = {}
    for disk in read_disks(source):
        files |= {name.rpartition("/")[2]: data for name, data in adf_tree(disk)}
    for name, game in GAMES.items():
        banks = {bank for bank, _ in game.songs.values()}
        if banks | {game.player} <= files.keys():
            player = find_player(files[game.player])
            return name, player, {b: _find_bank(files[b]) for b in banks}
    raise GameError("not a supported game")


def build_module(game: Game, player: Player, banks: dict[str, bytes]) -> bytes:
    asm = Assembler()
    add_header(asm, f"{game.title} (Amiga), custom module", len(game.songs))
    add_setup(asm, FRAME)
    _add_player_functions(asm, game, player.shift)
    add_servers(asm, ["unused_server"] * 4)
    asm.label("unused_server")
    asm.words(RTS)
    add_texts(asm, game.title, game.title, game.author)
    asm.label("songs")  # the bank's parts, and the song's number
    for bank, number in game.songs.values():
        for part in ("body", "instruments", "songs", "patterns"):
            asm.words(f"{bank} {part}")
        asm.words(0, number)
    _add_player(asm, player)
    for name in sorted(banks):
        _add_bank(asm, name, banks[name])
    return asm.executable(CHIP_MEMORY)


def _add_player(asm: Assembler, player: Player) -> None:
    hook = len(player.code) + len(player.code) % 2
    code = bytearray(player.code.ljust(hook, b"\0"))
    at = player.start_over
    struct.pack_into(">Hh", code, at, 0x6100, hook - at - 2)  # bsr.w song_wrapped
    edges = sorted({0, player.play, player.tick, player.data, hook})
    names = {player.play: "play", player.tick: "tick", player.data: "data"}
    for start, end in pairwise(edges):
        if start in names:
            asm.label(names[start])
        asm.blob(bytes(code[start:end]))
    asm.words(0x206C, 0x0C)  # what the jump here replaces
    asm.words(0x50F9, "has_wrapped", RTS)


def _add_bank(asm: Assembler, name: str, bank: bytes) -> None:
    body = bank[BODY:]
    places = {0: "body"}
    places |= {
        u32(body, 4 * i): p for i, p in enumerate(("instruments", "songs", "patterns"))
    }
    edges = [*sorted(places), len(body)]
    asm.align(4)
    for start, end in pairwise(edges):
        asm.label(f"{name} {places[start]}")
        asm.blob(body[start:end])
    asm.align(2)


def _add_player_functions(asm: Assembler, game: Game, shift: int) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, JSR, "silence")
    asm.words(0x47F9, "data")  # a3
    asm.words(0x42AB, PLAYING, 0x426B, COUNT + shift, 0x426B, PAUSED + shift)
    if shift:
        asm.words(0x377C, 100, FULL_COUNT)
    asm.words(0x377C, game.volume, VOLUME + shift, 0x377C, 15, VOICES + shift)
    for channel in range(4):
        asm.words(0x277C, 0x00DF, 0xF0A0 + 16 * channel, CHIP + shift + 4 * channel)
    asm.words(0x302D, 44, 0x5340, 0xC0FC, 20)  # dtg_SndNum, 1 is the first
    asm.words(0x45F9, "songs", 0xD4C0)  # adda.w d0,a2
    for place in (BANK, INSTRUMENTS, SONGS, PATTERNS):
        asm.words(0x275A, place + shift)  # move.l (a2)+,place(a3)
    asm.words(0x264A)  # a3: the number of the song
    asm.words(0x4BF9, "globals", JSR, "play")
    if game.tempo:
        asm.words(0x47F9, "data", 0x206B, PLAYING)  # movea.l PLAYING(a3),a0
        asm.words(0x317C, game.tempo, TEMPO)
    asm.words(0x4239, "has_wrapped", *RESTORE, RTS)
    asm.label("has_wrapped")
    asm.words(0)
    asm.label("globals")
    asm.blob(bytes(DATA_POINTER))
    asm.words("data")

    asm.label("end_sound")
    asm.words(*SAVE, JSR, "silence", *RESTORE, RTS)

    asm.label("silence")
    asm.words(0x41F9, 0x00DF, 0xF000, 0x7000)
    asm.words(0x317C, 0x0780, 0x009A, 0x317C, 0x000F, 0x0096)
    for register in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, register)
    asm.words(RTS)

    asm.label("interrupt")
    asm.words(*SAVE, 0x2F0D, 0x4DF9, 0x00DF, 0xF000)  # a6: the custom chips
    asm.words(JSR, "tick", 0x2A5F)
    asm.words(0x41F9, "data", 0x4AA8, PLAYING)  # a song may also just stop
    asm.branch(BEQ, "song_ends")
    asm.words(0x4A39, "has_wrapped")
    asm.branch(BEQ, "tick_done")
    asm.label("song_ends")
    asm.words(0x4239, "has_wrapped", 0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("tick_done")
    asm.words(*RESTORE, RTS)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        name, player, banks = read_game(source)
        game = GAMES[name]
        module = build_module(game, player, banks)
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, source, name, game.songs, program=game.player)
    print(f"{target}: {len(module)} bytes, {len(game.songs)} songs")


if __name__ == "__main__":
    main()
