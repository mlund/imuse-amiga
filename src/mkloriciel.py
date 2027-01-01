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
"""Rip the music of Loriciel's games with their own player, for the Amiga.

usage: mkloriciel.py SOURCE MODULE    (Python 3.10 or newer)

SOURCE is the SPS zip of BuilderLand, Crazy Shot, Magician, Quadrel, Skweek (the
compilation Les Stars release), Tennis Cup (the French compilation NRJ release), Tennis
Cup II or Thunder Burner. MODULE is a DeliTracker custom module, with the game's own
player.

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
    restart: int | None = None  # pointer to where a song starts again
    # The later games differ in how a song is chosen and where the music comes from
    numbers: tuple[int, ...] = ()  # the game's number of each subsong, if not 0, 1...
    number_at: int | None = None  # where the game's player reads that number
    # A later version of the player: it has another way to end a song too, and the first
    # ticks come too fast unless the timer is worked out before them
    later: bool = False
    music_in_a6: bool = False  # prepare takes the music in a6, not from a pointer
    tables: int | None = None  # two pointers that prepare leaves for the player
    files: tuple[int, ...] = ()  # the music file of each subsong, if not the only one
    flag_at: int | None = None  # what else the game sets before a song
    flags: tuple[int, ...] = ()  # for each subsong
    code: tuple[int, ...] = ()  # where two instructions look like a pointer
    # The earliest version: a song's only way back is a command, and one wait differs
    early: bool = False
    enable: int | None = None  # flag without which a tick does nothing


@dataclass(frozen=True)
class Disk:
    """Where a game without files keeps what we need."""

    number: int
    base: int  # of address 0 of the program
    player: int  # CRC of the player's blocks
    music: tuple[tuple[int, int, int], ...]  # offset, bytes if not packed, CRC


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
        author="Michel Winogradoff",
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
    "magician": Game(
        title="The Magician",
        author="unknown",
        songs=["tune 1", "tune 2"],
        # The flag is far from the rest of the player
        blocks=[(0x149E8, 0x15886), (0xD96E, 0xD970)],
        music=0x1587E,
        silence=0x1587A,
        prepare=0x15616,
        play=0x14F6E,
        restart=0x14B2C,
        later=True,
        playing=0x14B26,
        sounding=0x15536,
        tables=0x15688,
        files=(0, 1),
        # The game doubles the volumes of its first tune only
        flag_at=0xD96E,
        flags=(0, 1),
        code=(0x14FD0,),
    ),
    "skweek": Game(
        title="Skweek",
        author="Michel Winogradoff",
        # The two that loop, first the one the game starts with, then the two that end
        songs=["main", "second tune", "jingle 1", "jingle 2"],
        blocks=[(0xC3A6, 0xD0C0)],
        music=0xC3A6,
        silence=0xCD74,  # not a variable: the address in an instruction
        prepare=0xCF22,
        play=0xC8F8,
        playing=0xC4B0,
        sounding=0xCE1C,
        restart=0xC4B8,
        numbers=(1, 0, 2, 3),
        early=True,
        enable=0xC4B2,
    ),
    "tenniscup": Game(
        title="Tennis Cup",
        author="unknown",
        # The title tune, then the anthems in the order of the game's countries
        songs=["title"],
        # With the game's pause flag, far from the rest of the player
        blocks=[(0x1130E, 0x126C4), (0xFAE8, 0xFAEA)],
        music=0x11312,
        silence=0x1130E,
        prepare=0x1206C,
        play=0x1190E,
        restart=0x114C0,
        later=True,
        playing=0x114BA,
        sounding=0x11F20,
        numbers=(16, *range(16)),
        number_at=0x124CC,
        tables=0x120FA,
        files=(0,) + (1,) * 16,
        code=(0x11A56,),
    ),
    "tenniscup2": Game(
        title="Tennis Cup II",
        author="unknown",
        songs=[],
        # Without the title tune: its file is not on the disks
        blocks=[(0x41EE8, 0x43232)],
        music=0x41EEC,
        silence=0x41EE8,
        prepare=0x42BE0,
        play=0x424F8,
        restart=0x420AA,
        later=True,
        playing=0x420A4,
        sounding=0x42B00,
        numbers=tuple(range(16)),
        number_at=0x43040,
    ),
    "thunderburner": Game(
        title="Thunder Burner",
        author="Michel Winogradoff",
        songs=["main", "jingle"],
        # The pointer to the silent sample is far from the rest of the player
        blocks=[(0xA5BC, 0xB2C0), (0x16D84, 0x16D88)],
        music=0xA5C0,  # not read: this prepare takes the music in a6
        silence=0x16D84,
        prepare=0xB148,
        play=0xAB28,
        restart=0xA6B4,
        later=True,
        playing=0xA6AE,
        sounding=0xB07E,
        music_in_a6=True,
    ),
}
# The countries, in the order of the game's list of their names
ANTHEMS = [
    "Argentina", "Australia", "Austria", "Czechoslovakia", "France", "Holland",
    "Israel", "Italy", "Mexico", "New Zealand", "Spain", "Sweden", "Switzerland",
    "USA", "Germany", "Yugoslavia",
]  # fmt: skip
for _key in ("tenniscup", "tenniscup2"):
    GAMES[_key].songs.extend(f"anthem of {country}" for country in ANTHEMS)

DISKS = {
    "magician": Disk(
        0, 0xAAE20, 0x176DC014, ((0xC600, 0, 0xDAA1DCA8), (0xA0800, 0xA600, 0x2BCC1C06))
    ),
    "tenniscup": Disk(
        0, 0xBA020, 0xF1C35330, ((0x50600, 0, 0x3EEBA6F9), (0x79800, 0, 0x7A0AFC95))
    ),
    "tenniscup2": Disk(1, 0x6AB50, 0xBF1915FC, ((0xADD82, 0x1D8EE, 0x7A0AFC95),)),
    "thunderburner": Disk(0, 0x8620, 0x53B0EBFD, ((0x45800, 0, 0x35BD9D14),)),
}
# Quadrel has no files: this is where its disk has the program and the music
QUADREL_PROGRAM, QUADREL_MUSIC = 0xBB000, 0x1C600
QUADREL_MUSIC_BYTES, QUADREL_CONTENTS = 0x317A7, 0x37DD5CFA
# Skweek has none either, and reads one side of the disk at a time: these are places
# on the first side
TRACK = 11 * 512
SKWEEK_PROGRAM, SKWEEK_PROGRAM_BYTES = 2 * TRACK, 0x120E9
SKWEEK_LOADED_AT, SKWEEK_MUSIC = 8, 59 * TRACK
SKWEEK_PLAYER, SKWEEK_CONTENTS = 0x14DDBACF, 0x70B05245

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
MIDDLE_WAIT = bytes.fromhex("323c01504e7151c9fffc")
SHORT_WAIT = bytes.fromhex("303c01004e7151c8fffc")
JUMP = bytes.fromhex("1018e148101841f000fe4e75")
RESTART = re.compile(rb"\x67\x26\x0c\x40\x00\x70")
LATER_RESTART = re.compile(rb"\x67\x00..\x0c\x40\x00\x70", re.S)


def read_game(source: Path) -> tuple[str, bytearray, dict[int, int], list[bytes]]:
    """Return the game, its program, the pointers in that, and the music files."""
    disks = list(read_disks(source))
    disk = disks[0]
    try:
        files = dict(adf_tree(disk))
    except GameError:
        files = {}
    for key, program in (("builderland", "musique"), ("crazyshot", "fora.ln")):
        if program in files and "music.all" in files:
            image, pointers = load_executable(files[program], 0)
            return key, image, pointers, [files["music.all"]]
    for key, where in DISKS.items():
        if where.number < len(disks) and (found := _read_disk(key, disks, where)):
            return key, *found
    if found := _read_skweek(disk):
        return "skweek", *found
    music = disk[QUADREL_MUSIC : QUADREL_MUSIC + QUADREL_MUSIC_BYTES]
    image = bytearray(disk[QUADREL_PROGRAM : QUADREL_PROGRAM + 0x139D2])
    if zlib.crc32(music) != QUADREL_CONTENTS:
        raise GameError("not a supported game")
    return "quadrel", image, _find_pointers(image, GAMES["quadrel"].blocks), [music]


def _read_skweek(disk: bytes) -> tuple[bytearray, dict[int, int], list[bytes]] | None:
    """Return Skweek's player and music, or None if it isn't this game."""
    side = b"".join(disk[at : at + TRACK] for at in range(0, len(disk), 2 * TRACK))
    stored = side[SKWEEK_PROGRAM : SKWEEK_PROGRAM + SKWEEK_PROGRAM_BYTES]
    # The program is stored with each byte's bits rotated and inverted
    program = bytes(~(b << 2 | b >> 6) & 0xFF for b in stored)
    blocks = GAMES["skweek"].blocks
    image = bytearray(SKWEEK_LOADED_AT) + program[: blocks[0][1] - SKWEEK_LOADED_AT]
    if zlib.crc32(image[blocks[0][0] :]) != SKWEEK_PLAYER:
        return None
    # A file has a header of 28 bytes, then its bytes under another cipher
    (size,) = struct.unpack_from(">I", side, SKWEEK_MUSIC + 2)
    start = SKWEEK_MUSIC + 28
    music = bytes(((b ^ 0xB7) - 0x23) & 0xFF for b in side[start : start + size])
    if zlib.crc32(music) != SKWEEK_CONTENTS:
        raise GameError("not a supported release")
    return image, _find_pointers(image, blocks), [music]


def _read_disk(
    key: str, disks: list[bytes], where: Disk
) -> tuple[bytearray, dict[int, int], list[bytes]] | None:
    """Return what a game keeps at fixed places, or None if it isn't this game."""
    disk, blocks = disks[where.number], GAMES[key].blocks
    image = bytearray(disk[where.base : where.base + max(end for _, end in blocks)])
    # The silent sample's pointer is set by the game, so leave it out
    player = b"".join(bytes(image[start:end]) for start, end in blocks[:1])
    if zlib.crc32(player) != where.player:
        return None
    music = []
    for at, size, crc in where.music:
        music.append(disk[at : at + size] if size else _unpack(disk, at))
        if zlib.crc32(music[-1]) != crc:
            raise GameError("not a supported release")
    pointers = _find_pointers(image, blocks)
    for at in GAMES[key].code:
        del pointers[at]
    return image, pointers, music


def _unpack(disk: bytes, at: int) -> bytes:
    """Unpack a file of the games' own packer, by the one method their music uses."""
    size, total, method = struct.unpack_from(">IIH", disk, at)
    if method != 0x800A:  # the only layer, method 10
        raise GameError("not a supported release")
    # Delta coding for samples: a byte stands for itself, unless it is the escape.
    # After that come differences, some bits wide, up to the one that ends them.
    escape, bits, count = struct.unpack_from(">BBH", disk, at + 12)
    # Where the escape byte occurs as itself
    literal = set(struct.unpack_from(f">{count}I", disk, at + 16))
    source = iter(disk[at + 16 + 4 * count : at + 16 + 4 * count + 2 * size])
    out = bytearray([next(source)])
    held = width = 0

    def read(n: int) -> int:
        nonlocal held, width
        while width < n:
            held = held << 8 | next(source)
            width += 8
        width -= n
        value, held = held >> width, held & ((1 << width) - 1)
        return value

    last, end = out[0], 1 << (bits - 1)
    while len(out) < size:
        if len(out) in literal:
            out.append(escape)
        elif (byte := read(8)) != escape:
            out.append(byte)
            last = byte
        else:
            while len(out) < size and (step := read(bits)) != end:
                if step > end:
                    step -= 1 << bits
                last = (last - step) & 0xFF
                out.append(last)
    whole = size & ~15
    check = sum(struct.unpack_from(f">{whole // 4}I", out)) + sum(out[whole:])
    if check & 0xFFFFFFFF != total:
        raise GameError("damaged music")
    return bytes(out)


def _find_pointers(image: bytes, blocks: list[tuple[int, int]]) -> dict[int, int]:
    """Return the addresses in a player that is made for one place in memory."""
    return {
        at: target
        for start, end in blocks
        for at in range(start, end - 3, 2)
        if any(a <= (target := u32(image, at)) < b for a, b in blocks)
    }


def build_module(
    game: Game, image: bytearray, pointers: dict[int, int], music: list[bytes]
) -> bytes:
    links = {at: _at(target) for at, target in pointers.items()}
    links |= {game.music: "music", game.silence: "silent_sample"}
    tick, set_timer = _change_player(game, image, links)
    asm = Assembler()
    add_header(asm, f"{game.title} (Amiga), custom module", len(game.songs))
    add_setup(asm, FIRST_TIMER)
    _add_player_functions(asm, game, len(music), set_timer)
    add_servers(asm, ["unused_server"] * 4)
    add_texts(asm, "Loriciel", game.title, game.author)

    _add_interrupt(asm, game, tick)
    for start, end in game.blocks:
        _add_game_code(asm, image, links, start, end)
    asm.align(2)
    asm.label("silent_sample")
    asm.blob(bytes(SILENT_BYTES))
    for i, data in enumerate(music):
        asm.align(2)
        asm.label(f"music{i}" if i else "music")
        asm.blob(data)
    return asm.executable(CHIP_MEMORY)


def _at(address: int) -> str:
    """Name a place in the game's program."""
    return f"game_{address:x}"


def _change_player(
    game: Game, image: bytearray, links: dict[int, str]
) -> tuple[int, int]:
    """Leave the timer and the waits to us.

    Return where a tick starts, and the routine that works out the timer.
    """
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
    set_timer = find(STOP_TIMER)
    patch(set_timer, *[NOP] * 4)
    # As bytes: the high one is not from the same number, which sets the tempo
    patch(find(SET_TIMER), 0x13C3, "timer_low", 0x13C0, "timer", RTS)
    if game.early:
        patch(find(MIDDLE_WAIT), JSR, "middle_wait", NOP, NOP)
    else:
        patch(find(LONG_WAIT), JSR, "long_wait", NOP, NOP)
    patch(find(SHORT_WAIT), JSR, "short_wait", NOP, NOP)
    if game.early:  # movea.l restart,a0
        patch(find(struct.pack(">HI", 0x2079, game.restart)), JSR, "restart")
    elif JUMP in image[start:end]:
        patch(find(JUMP), JMP, "jump_back")
    else:
        match = RESTART.search(image, start, end)
        if not match:
            raise GameError("not a supported release")
        at = match.start() + 2 + image[match.start() + 1]
        patch(at, JSR, "restart")
    if game.later:  # a song's command for "from the top", as well as the jump
        match = LATER_RESTART.search(image, start, end)
        if not match:
            raise GameError("not a supported release")
        (distance,) = struct.unpack_from(">h", image, match.start() + 2)
        patch(match.start() + 2 + distance, JSR, "restart")
    ticks = list(TICK.finditer(image, start, end))
    if len(ticks) != 1:
        raise GameError("not a supported release")
    return ticks[0].end(), set_timer


def _add_game_code(
    asm: Assembler,
    image: bytes,
    links: dict[int, str],
    start: int,
    end: int,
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


def _add_player_functions(
    asm: Assembler, game: Game, files: int, set_timer: int
) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE)
    asm.words(0x08F9, 1, 0x00BF, 0xE001)  # as the game: no sound filter
    asm.words(0x33FC, 0x0780, 0x00DF, 0xF09A)  # no audio interrupts
    asm.words(0x4A79, "prepared")
    asm.branch(BNE, "is_prepared")
    asm.words(0x33FC, 1, "prepared")
    _add_prepare(asm, game, files)
    asm.label("is_prepared")
    asm.words(0x42B9, _at(game.sounding), 0x42B9, _at(game.sounding + 4))
    asm.words(0x302D, 44, 0x5340)  # dtg_SndNum - 1
    if files > 1:
        _add_choose_file(asm, game)
    if game.flag_at:
        # move.w flags(d0*2),flag
        asm.words(0x3200, 0xD241, 0x41F9, "flags", 0x33F0, 0x1000, _at(game.flag_at))
    if game.numbers:
        # move.w numbers(d0*2),d0
        asm.words(0xD040, 0x41F9, "numbers", 0x3030, 0x0000)
    if game.number_at:
        asm.words(0x33C0, _at(game.number_at))
    asm.words(JSR, _at(game.play))
    if game.enable:
        asm.words(0x33FC, 1, _at(game.enable))
    if game.later or game.early:
        asm.words(JSR, _at(set_timer))
    asm.words(0x3B79, "timer", 54)  # dtg_Timer
    asm.words(*RESTORE, RTS)
    if game.numbers:
        asm.label("numbers")
        asm.words(*game.numbers)
    if game.flags:
        asm.label("flags")
        asm.words(*game.flags)
    if files > 1:
        asm.label("files")
        asm.words(*game.files)
    for i in range(files if files > 1 else 0):
        for name in (f"tables{i}", f"tables{i}_4"):
            asm.label(name)
            asm.words(0, 0)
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


def _add_prepare(asm: Assembler, game: Game, files: int) -> None:
    """Have the game's code make the music's offsets into pointers, once."""
    for i in range(files):
        name = f"music{i}" if i else "music"
        if game.music_in_a6:
            asm.words(0x4DF9, name)  # lea name,a6
        if files > 1:
            asm.words(0x23FC, name, _at(game.music))
        asm.words(JSR, _at(game.prepare))
        if files > 1:
            for long in (0, 4):
                asm.words(
                    0x23F9,
                    _at(game.tables + long),
                    f"tables{i}" + ("_4" if long else ""),
                )


def _add_choose_file(asm: Assembler, game: Game) -> None:
    """Give the player what prepare made of the subsong's file. It is in d0, from 0."""
    asm.words(0x3200, 0xD241, 0x41F9, "files", 0x3230, 0x1000)  # d1 = files[d0]
    asm.words(0xE749, 0x41F9, "tables0", 0xD0C1)  # a0 = tables0 + 8 * d1
    for long in (0, 4):
        asm.words(0x23D8, _at(game.tables + long))  # move.l (a0)+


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
    if game.restart is not None:
        asm.label("restart")
        asm.words(0x33FC, 1, "looped", 0x2079, _at(game.restart), RTS)

    # The game waits for channels to stop with loops, too short on a fast computer
    asm.label("long_wait")
    asm.words(0x48E7, 0xC000, 0x7213)  # 19 display lines
    asm.branch(0x6000, "wait")
    asm.label("short_wait")
    asm.words(0x48E7, 0xC000, 0x7209)
    if game.early:
        asm.branch(0x6000, "wait")
        asm.label("middle_wait")
        asm.words(0x48E7, 0xC000, 0x720A)  # 11 lines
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
