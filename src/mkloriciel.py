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
"""Rip the music of BuilderLand, Crazy Shot and Quadrel for the Amiga.

usage: mkloriciel.py SOURCE MODULE    (Python 3.10 or newer)

SOURCE is the SPS zip of a game in the README's list. MODULE is a DeliTracker custom
module, with the game's own player.

The licence above covers this script, not the music.
"""

import re
import struct
import sys
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks, u32
from amigahunk import CHIP_MEMORY, Assembler, load_executable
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


@dataclass(frozen=True)
class Game:
    title: str
    author: str
    songs: list[str]
    blocks: list[tuple[int, int]]  # the player, in the game's program
    music: int  # pointers
    silence: int
    prepare: int  # functions
    play: int
    playing: int  # flags
    sounding: int
    restart: int  # pointer to where a song starts again


GAMES = {
    "builderland": Game(
        title="BuilderLand",
        author="unknown",
        songs=["main", "jingle 1", "jingle 2", "jingle 3", "drone"],
        blocks=[(0, 0x101C)],
        music=0x68,
        silence=0x64,
        prepare=0xC9C,
        play=0x5E8,
        playing=0x1A2,
        sounding=0xBBC,
        restart=0x1A8,
    ),
    "crazyshot": Game(
        title="Crazy Shot",
        author="unknown",
        songs=["main"],
        blocks=[(0x69C4, 0x7290), (0xB040, 0xB5A8), (0xCC28, 0xCCF2)],
        music=0xCCEE,
        silence=0xCCEA,
        prepare=0x7250,
        play=0x6C64,
        playing=0xB05A,
        sounding=0xB388,
        restart=0xB060,
    ),
    "quadrel": Game(
        title="Quadrel",
        author="unknown",
        songs=["main"],
        blocks=[(0x11D66, 0x12B60), (0x139CA, 0x139D2)],
        music=0x139CE,
        silence=0x139CA,
        prepare=0x12A06,
        play=0x12352,
        playing=0x11F08,
        sounding=0x12926,
        restart=0x11F0E,
    ),
}
# Quadrel has no files: this is where its disk has the program and the music
QUADREL_PROGRAM, QUADREL_MUSIC = 0xBB000, 0x1C600
QUADREL_MUSIC_BYTES, QUADREL_CONTENTS = 0x317A7, 0x37DD5CFA

FIRST_TIMER = 5469
SILENT_BYTES = 50
JMP, NOP = 0x4EF9, 0x4E71
SAVE_ALL = (0x48E7, 0xFFFE)
# The players differ in their addresses, but not in the code to change
TICK = re.compile(rb"\x10\x39\x00\xbf\xdd\x00\x08\x00\x00\x01\x67\x00..", re.S)
TICK_END = bytes.fromhex("08f9000000bfdf004e73")
STOP_TIMER = bytes.fromhex("08b9000000bfdf003039")
SET_TIMER = bytes.fromhex("13c300bfd60013c000bfd700")
LONG_WAIT = bytes.fromhex("323c02504e7151c9fffc")
SHORT_WAIT = bytes.fromhex("303c01004e7151c8fffc")
JUMP = bytes.fromhex("1018e148101841f000fe4e75")
RESTART = re.compile(rb"\x67\x26\x0c\x40\x00\x70")


def read_game(source: Path) -> tuple[str, bytearray, dict[int, int], bytes]:
    """Return the game, its program, the pointers in that, and the music."""
    disk = next(read_disks(source))
    try:
        files = dict(adf_tree(disk))
    except GameError:
        files = {}
    for key, program in (("builderland", "musique"), ("crazyshot", "fora.ln")):
        if program in files and "music.all" in files:
            image, pointers = load_executable(files[program], 0)
            return key, image, pointers, files["music.all"]
    music = disk[QUADREL_MUSIC : QUADREL_MUSIC + QUADREL_MUSIC_BYTES]
    image = bytearray(disk[QUADREL_PROGRAM : QUADREL_PROGRAM + 0x139D2])
    if zlib.crc32(music) != QUADREL_CONTENTS:
        raise GameError("not a supported game")
    return "quadrel", image, _find_pointers(image, GAMES["quadrel"].blocks), music


def _find_pointers(image: bytes, blocks: list[tuple[int, int]]) -> dict[int, int]:
    """Return the addresses in a player that is made for one place in memory."""
    return {
        at: target
        for start, end in blocks
        for at in range(start, end - 3, 2)
        if any(a <= (target := u32(image, at)) < b for a, b in blocks)
    }


def build_module(
    game: Game, image: bytearray, pointers: dict[int, int], music: bytes
) -> bytes:
    asm = Assembler()
    add_header(asm, f"{game.title} (Amiga), custom module", len(game.songs))
    add_setup(asm, FIRST_TIMER)
    _add_player_functions(asm, game)
    add_servers(asm, ["unused_server"] * 4)
    add_texts(asm, "Loriciel", game.title, game.author)

    links = {at: _at(target) for at, target in pointers.items()}
    links |= {game.music: "music", game.silence: "silent_sample"}
    _add_interrupt(asm, game, _change_player(game, image, links))
    for start, end in game.blocks:
        _add_game_code(asm, image, links, start, end)
    asm.align(2)
    asm.label("silent_sample")
    asm.blob(bytes(SILENT_BYTES))
    asm.label("music")
    asm.blob(music)
    return asm.executable(CHIP_MEMORY)


def _at(address: int) -> str:
    """Name a place in the game's program."""
    return f"game_{address:x}"


def _change_player(game: Game, image: bytearray, links: dict[int, str]) -> int:
    """Leave the timer and the waits to us. Return where a tick starts."""
    start, end = game.blocks[0]

    def find(code: bytes) -> int:
        if image.count(code, start, end) != 1:
            raise GameError("not a supported release")
        return image.index(code, start, end)

    def patch(at: int, *words: int | str) -> None:
        for word in words:
            if isinstance(word, str):
                links[at] = word
                at += 4
            else:
                struct.pack_into(">H", image, at, word)
                links.pop(at, None)
                at += 2

    patch(find(TICK_END), RTS)
    patch(find(STOP_TIMER), *[NOP] * 4)
    # As bytes: the high one is not from the same number, which sets the tempo
    patch(find(SET_TIMER), 0x13C3, "timer_low", 0x13C0, "timer", RTS)
    patch(find(LONG_WAIT), JSR, "long_wait", NOP, NOP)
    patch(find(SHORT_WAIT), JSR, "short_wait", NOP, NOP)
    if JUMP in image[start:end]:
        patch(find(JUMP), JMP, "jump_back")
    else:
        match = RESTART.search(image, start, end)
        if not match:
            raise GameError("not a supported release")
        at = match.start() + 2 + image[match.start() + 1]
        patch(at, JSR, "restart")
    ticks = list(TICK.finditer(image, start, end))
    if len(ticks) != 1:
        raise GameError("not a supported release")
    return ticks[0].end()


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
            asm.blob(image[at : at + 1])
            at += 1


def _add_player_functions(asm: Assembler, game: Game) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE)
    asm.words(0x08F9, 1, 0x00BF, 0xE001)  # as the game: no sound filter
    asm.words(0x33FC, 0x0780, 0x00DF, 0xF09A)  # no audio interrupts
    asm.words(0x4A79, "prepared")
    asm.branch(BNE, "is_prepared")
    asm.words(0x33FC, 1, "prepared", JSR, _at(game.prepare))
    asm.label("is_prepared")
    asm.words(0x42B9, _at(game.sounding), 0x42B9, _at(game.sounding + 4))
    asm.words(0x302D, 44, 0x5340, JSR, _at(game.play))  # dtg_SndNum - 1
    asm.words(0x3B79, "timer", 54)  # dtg_Timer
    asm.words(*RESTORE, RTS)
    asm.label("prepared")
    asm.words(0)
    asm.label("timer")
    asm.blob(bytes(1))
    asm.label("timer_low")
    asm.blob(bytes(1))

    asm.label("end_sound")
    asm.words(0x41F9, 0x00DF, 0xF000, 0x7000, 0x317C, 0x000F, 0x0096)
    for volume in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, volume)
    asm.label("unused_server")
    asm.words(RTS)


def _add_interrupt(asm: Assembler, game: Game, tick: int) -> None:
    asm.label("interrupt")
    asm.words(*SAVE, JSR, "tick", 0x3039, "timer", 0xB06D, 54)
    asm.branch(BEQ, "same_timer")
    asm.words(0x3B40, 54, 0x206D, 100, CALL_A0)  # dtg_SetTimer
    asm.label("same_timer")
    asm.words(0x4A79, "looped")
    asm.branch(BNE, "song_end")
    asm.words(0x4A79, _at(game.playing))
    asm.branch(BNE, "tick_done")
    asm.label("song_end")
    asm.words(0x4279, "looped", 0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("tick_done")
    asm.words(*RESTORE, RTS)
    asm.label("tick")  # the game restores the registers
    asm.words(*SAVE_ALL, JMP, _at(tick))

    asm.label("jump_back")
    asm.words(0x33FC, 1, "looped")
    asm.blob(JUMP)
    asm.label("looped")
    asm.words(0)
    asm.label("restart")
    asm.words(0x33FC, 1, "looped", 0x2079, _at(game.restart), RTS)

    # The game waits for channels to stop with loops, too short on a fast computer
    asm.label("long_wait")
    asm.words(0x48E7, 0xC000, 0x7213)  # 19 display lines
    asm.branch(0x6000, "wait")
    asm.label("short_wait")
    asm.words(0x48E7, 0xC000, 0x7209)
    asm.label("wait")
    asm.words(0x1039, 0x00DF, 0xF006, 0xB039, 0x00DF, 0xF006, 0x67F8)
    asm.words(0x51C9, 0xFFF0, 0x4CDF, 0x0003, RTS)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        key, *contents = read_game(source)
        module = build_module(GAMES[key], *contents)
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    game = GAMES[key]
    write_info(
        target,
        source,
        key,
        game.songs,
        code=[range(*block) for block in game.blocks],
        prepare=game.prepare,
        play=game.play,
    )
    print(f"{target}: {len(GAMES[key].songs)} songs")


if __name__ == "__main__":
    main()
