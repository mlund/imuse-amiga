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
"""Extract the music of a later Sierra adventure as one custom module.

usage: mksci.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip of one of the GAMES below. OUTFILE is a DeliTracker custom module.
By convention its name ends in .cus.

The songs are played by the game's own code: the part of Sierra's interpreter that reads
them, and its sound driver. Both keep to themselves, apart from how the driver gets
memory and the sound channels. Between the games, they hardly differ but for where they
are.

The licence above covers this script only, not the music it converts.
"""

import struct
import sys
import zipfile
import zlib
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple

from amigadisk import GameError, adf_tree, read_disks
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

PROGRAM, DRIVER, MAP = "prog", "amigasnd.drv", "resource.map"


class Driver(NamedTuple):
    """Places in a version of the driver."""

    memory: int  # where it asks for its buffers
    claim: int  # and where for the channels
    servers: tuple[int, int, int, int]
    call: int = 0x2E0
    buffers_size: int = 0x700


NEW_DRIVER = Driver(0x14FE, 0x1572, (0x1C90, 0x1CE4, 0x1D3C, 0x1D94))
OLD_DRIVER = Driver(0x14FE, 0x1572, (0x1C7C, 0x1CD0, 0x1D28, 0x1D80))
OLDEST_DRIVER = Driver(0x14FC, 0x1570, (0x1C56, 0x1CAA, 0x1D02, 0x1D5A))
FIRST_DRIVER = Driver(0x2D16, 0x2D92, (0x2604, 0x265C, 0x26B4, 0x270C), 0, 0x200)


class Playing(NamedTuple):
    """The interpreter's description of a playing song."""

    volume: int = 0x15E
    signal: int = 0x158


OLD_PLAYING = Playing(0x13F, 0x13A)


class Game(NamedTuple):
    key: str
    title: str
    year: int
    author: str
    contents: int  # CRC of the files it needs
    sound_code: int  # where that is in the interpreter
    variables: int  # and where its variables are
    a4_after: int  # the distance from those to where register a4 points
    driver: Driver
    songs: tuple[int, ...]  # without recordings and short signals
    sound_code_size: int = 0x22BE
    tick: int = 0x1792  # from its start
    bank: str = "9.pat"  # the instruments
    place_bits: int = 28  # in the resource map, below the number of the volume
    playing: Playing = Playing()

    @property
    def files(self) -> tuple[str, str, str, str]:
        return PROGRAM, DRIVER, self.bank, MAP


GAMES = (
    Game(
        key="hoyle3",
        title="Hoyle's Book of Games Volume 3",
        year=1992,
        author="Rob Atesalp (composer), Aubrey Hodges (Amiga)",
        contents=0x59F0B33F,
        sound_code=0x17B56,
        variables=0x1210,
        a4_after=0x705E,
        driver=NEW_DRIVER,
        songs=(801, 800, 802, 803, 804, 805, 806, 807, 810, 1, 906, 908, 910),
    ),
    Game(
        key="spacequest4",
        title="Space Quest IV",
        year=1992,
        author="Ken Allen, Rob Atesalp & Mark Seibert (composers), "
        "Aubrey Hodges & Robert Holmes (Amiga)",
        contents=0x59996DB1,
        sound_code=0x17A8E,
        variables=0x11FC,
        a4_after=0x7072,
        driver=OLD_DRIVER,
        songs=(
            1,
            2,
            4,
            12,
            13,
            14,
            15,
            16,
            17,
            19,
            20,
            21,
            22,
            41,
            42,
            43,
            44,
            45,
            46,
            47,
            48,
            49,
            50,
            51,
            52,
            53,
            54,
            55,
            56,
            57,
            59,
            60,
            72,
            73,
            74,
            75,
            76,
            77,
            128,
            355,
            371,
            381,
            396,
            406,
            535,
            800,
            801,
            802,
            803,
            804,
            805,
            814,
            815,
            819,
            821,
            822,
            823,
            826,
            829,
            837,
            867,
            868,
            869,
            870,
            871,
            872,
            878,
            890,
        ),
    ),
    Game(
        key="spacequest1",
        title="Space Quest I",
        year=1992,
        author="Ken Allen, Mark Seibert & Orpheus Hanley (composers)",
        contents=0x63067DDE,
        sound_code=0x17B56,
        variables=0x1210,
        a4_after=0x705E,
        driver=OLD_DRIVER,
        songs=(
            1,
            2,
            3,
            300,
            301,
            302,
            319,
            322,
            323,
            326,
            332,
            336,
            340,
            353,
            354,
            355,
            356,
            357,
            359,
            367,
            370,
            371,
            400,
            401,
            404,
            413,
            414,
            415,
            420,
            421,
            422,
            431,
            434,
            436,
            437,
            439,
            440,
            448,
            458,
            459,
            463,
            465,
            472,
            473,
            500,
            501,
            507,
            508,
            509,
            510,
            519,
            520,
            532,
            533,
            536,
            538,
            600,
            601,
            605,
            607,
            608,
            610,
            611,
            612,
            613,
            623,
            624,
            630,
            701,
            807,
            900,
        ),
    ),
    Game(
        key="kingsquest5",
        title="King's Quest V",
        year=1991,
        author="Mark Seibert & Ken Allen (composers), Paul Aleman (Amiga)",
        contents=0xD29A23CD,
        sound_code=0x1786A,
        variables=0x11EA,
        a4_after=0x7070,
        driver=OLDEST_DRIVER,
        songs=(
            1,
            4,
            5,
            6,
            7,
            8,
            9,
            10,
            11,
            12,
            13,
            14,
            15,
            16,
            17,
            19,
            20,
            21,
            22,
            24,
            25,
            26,
            29,
            30,
            31,
            32,
            33,
            34,
            40,
            41,
            42,
            43,
            44,
            45,
            46,
            47,
            48,
            49,
            54,
            60,
            61,
            63,
            66,
            67,
            72,
            80,
            81,
            86,
            87,
            90,
            91,
            92,
            93,
            97,
            101,
            102,
            103,
            106,
            109,
            110,
            112,
            117,
            118,
            119,
            120,
            128,
            129,
            133,
            135,
            141,
            142,
            143,
            144,
            146,
            147,
            148,
            149,
            500,
            699,
            785,
            787,
            800,
            801,
            802,
            807,
            809,
            812,
            814,
            815,
            816,
            817,
            818,
            820,
            822,
            823,
            824,
            825,
            826,
            827,
            829,
            831,
            832,
            833,
            834,
            835,
            836,
            837,
            840,
            841,
            842,
            843,
            844,
            845,
            846,
            847,
            849,
            850,
            887,
            890,
            891,
            894,
            895,
            896,
        ),
        sound_code_size=0x2194,
        tick=0x1668,
    ),
    Game(
        key="policequest3",
        title="Police Quest III",
        year=1992,
        author="Rob Atesalp & Mark Seibert (composers), Dan Kehler (Amiga)",
        contents=0x0369807A,
        sound_code=0x17A42,
        variables=0x11FC,
        a4_after=0x7072,
        driver=OLD_DRIVER,
        songs=(
            50,
            51,
            120,
            130,
            132,
            150,
            160,
            163,
            170,
            200,
            210,
            231,
            240,
            250,
            252,
            270,
            271,
            278,
            282,
            289,
            290,
            291,
            292,
            294,
            300,
            301,
            302,
            320,
            350,
            351,
            352,
            380,
            410,
            411,
            450,
            460,
            470,
            500,
            501,
            502,
            504,
            510,
            511,
            512,
            521,
            530,
            550,
            551,
            556,
            557,
            706,
            707,
            880,
            913,
            936,
            939,
            960,
        ),
    ),
    Game(
        key="larry5",
        title="Leisure Suit Larry 5",
        year=1991,
        author="Craig Safan, Chris Braymen & Al Lowe (composers)",
        contents=0x01015A8E,
        sound_code=0x17AB2,
        variables=0x11FC,
        a4_after=0x7072,
        driver=NEW_DRIVER,
        songs=(
            100,
            120,
            130,
            140,
            150,
            160,
            210,
            215,
            220,
            230,
            294,
            315,
            320,
            330,
            345,
            346,
            350,
            370,
            375,
            380,
            390,
            391,
            405,
            410,
            420,
            425,
            450,
            451,
            452,
            453,
            454,
            458,
            460,
            461,
            462,
            463,
            465,
            466,
            470,
            500,
            501,
            502,
            510,
            535,
            538,
            600,
            620,
            640,
            641,
            642,
            643,
            661,
            663,
            700,
            710,
            738,
            740,
            790,
            800,
            801,
            802,
            905,
            910,
            920,
        ),
    ),
    Game(
        key="longbow",
        title="Conquests of the Longbow",
        year=1992,
        author="Mark Seibert, Aubrey Hodges, Chris Braymen, Ken Allen & "
        "Orpheus Hanley (composers)",
        contents=0xD3F990CE,
        sound_code=0x17C1A,
        variables=0x1220,
        a4_after=0x705E,
        driver=NEW_DRIVER,
        songs=(
            3,
            2,
            4,
            5,
            6,
            7,
            8,
            9,
            10,
            11,
            12,
            13,
            14,
            15,
            24,
            25,
            26,
            28,
            100,
            101,
            102,
            103,
            104,
            115,
            120,
            124,
            125,
            126,
            127,
            128,
            154,
            161,
            162,
            171,
            172,
            173,
            180,
            181,
            210,
            211,
            212,
            215,
            217,
            218,
            250,
            251,
            280,
            362,
            390,
            391,
            392,
            393,
            400,
            401,
            455,
            490,
            500,
            505,
            506,
            530,
            542,
            560,
            580,
            582,
            630,
            631,
            900,
            901,
            902,
            920,
            1,
        ),
    ),
    Game(
        key="drbrain",
        title="Castle of Dr. Brain",
        year=1992,
        author="Ken Allen, Mark Seibert, Chris Braymen, Rob Atesalp & "
        "Orpheus Hanley (composers), Aubrey Hodges (Amiga)",
        contents=0xF4858E48,
        sound_code=0x17BA6,
        variables=0x1210,
        a4_after=0x705E,
        driver=OLD_DRIVER,
        songs=(
            100,
            120,
            180,
            220,
            243,
            260,
            280,
            320,
            360,
            380,
            420,
            421,
            422,
            440,
            480,
            954,
            966,
            1,
        ),
    ),
    Game(
        key="questforglory2",
        title="Quest for Glory II",
        year=1991,
        author="Mark Seibert & Chris Braymen (composers)",
        contents=0x500ECDEE,
        sound_code=0x15048,
        variables=0x21832,
        a4_after=0x7568,
        driver=FIRST_DRIVER,
        songs=(
            50,
            52,
            53,
            54,
            55,
            100,
            106,
            109,
            112,
            130,
            171,
            180,
            200,
            210,
            211,
            215,
            220,
            250,
            260,
            290,
            293,
            305,
            340,
            361,
            380,
            397,
            410,
            420,
            430,
            431,
            470,
            480,
            500,
            520,
            530,
            550,
            560,
            570,
            580,
            600,
            620,
            640,
            642,
            643,
            645,
            660,
            661,
            750,
            756,
            757,
            770,
            790,
            792,
            795,
            800,
            802,
            803,
            820,
            821,
            830,
            831,
            832,
            865,
            10,
            11,
        ),
        sound_code_size=0x2066,
        tick=0x156C,
        bank="patch.005",
        place_bits=26,
        playing=OLD_PLAYING,
    ),
    Game(
        key="kingsquest1",
        title="King's Quest I",
        year=1991,
        author="Ken Allen (composer)",
        contents=0xCC648672,
        sound_code=0x15336,
        variables=0x21A22,
        a4_after=0x7568,
        driver=FIRST_DRIVER,
        songs=(
            1,
            2,
            3,
            4,
            6,
            7,
            8,
            10,
            11,
            17,
            28,
            30,
            31,
            32,
            34,
            35,
            36,
            39,
            40,
            41,
            42,
            44,
            45,
            47,
            48,
            50,
            52,
            53,
            54,
            55,
            57,
            60,
            61,
            64,
            66,
            67,
            68,
            72,
            73,
            75,
            81,
            82,
            84,
            85,
            88,
            93,
            94,
            98,
            101,
            102,
        ),
        sound_code_size=0x2066,
        tick=0x156C,
        bank="patch.005",
        place_bits=26,
        playing=OLD_PLAYING,
    ),
    Game(
        key="spacequest3de",
        title="Space Quest III (German)",
        year=1989,
        author="Bob Siebenberg (composer)",
        contents=0xD0040D0A,
        sound_code=0x141D4,
        variables=0x22DF2,
        a4_after=0x7360,
        driver=FIRST_DRIVER,
        songs=(
            1,
            10,
            11,
            12,
            13,
            14,
            16,
            22,
            23,
            24,
            25,
            26,
            30,
            58,
            64,
            66,
            69,
            73,
            81,
            86,
            93,
            99,
            102,
        ),
        sound_code_size=0x217C,
        tick=0x1650,
        bank="patch.005",
    ),
    Game(
        key="larry1",
        title="Leisure Suit Larry 1",
        year=1991,
        author="Chris Braymen & Al Lowe (composers)",
        contents=0xDB09BD70,
        sound_code=0x17A8E,
        variables=0x11FC,
        a4_after=0x7072,
        driver=OLD_DRIVER,
        songs=(
            110,
            103,
            120,
            135,
            141,
            142,
            143,
            144,
            145,
            146,
            147,
            148,
            150,
            165,
            170,
            171,
            190,
            195,
            197,
            199,
            206,
            265,
            302,
            310,
            320,
            351,
            352,
            381,
            390,
            395,
            396,
            410,
            411,
            510,
            610,
            611,
            700,
            800,
            812,
        ),
    ),
)

MAP_ENTRY = struct.Struct("<HI")  # type and number, volume and place
PACKED = struct.Struct("<4H")  # a resource: type and number, sizes, method
SOUND_TYPE, MAP_END = 4 << 11, 0xFFFF
STORED, LZW = 0, 2
CLEAR, END, FIRST_FREE = 0x100, 0x101, 0x102
LONGEST_CODE = 12

# In the interpreter
VARIABLES_SIZE = 0x1F8

# In the driver, and what replaces its requests to the system: the memory for its
# buffers, and a way around the claiming of the channels.
SKIP_CLAIM = (0x6000, 0x0134)

PLAYING_SIZE, HANDLE, ENDED = 0x168, 8, 0xFF

# The interpreter replaces the start of a song by a table of where its voices are.
REPLACED = 36
# It counts sixtieths of a second. On a PAL Amiga it is slower.
TIMER = 709379 // 60 - 1

# What the interpreter's sound code can be asked
SET_DRIVER, SET_BANK, RESUME, SOUND_ON, MASTER_VOLUME, PLAY = 0, 1, 3, 4, 6, 8


def read_game(source: Path) -> tuple[Game, dict[str, bytes], dict[int, bytes]]:
    """Return the game, its files, and its songs by number."""
    disk_files = {}
    for disk in read_disks(source):
        for name, data in adf_tree(disk):
            disk_files.setdefault(name.rpartition("/")[2], data)
    for game in GAMES:
        files = {name: disk_files.get(name, b"") for name in game.files}
        if zlib.crc32(b"".join(files.values())) == game.contents:
            return game, files, read_sounds(disk_files, game.songs, game.place_bits)
    raise GameError("not a supported game or release")


def read_sounds(
    files: dict[str, bytes], numbers: Iterable[int], place_bits: int = 28
) -> dict[int, bytes]:
    sounds = {}
    for key, place in MAP_ENTRY.iter_unpack(files[MAP]):
        if key == MAP_END:
            break
        if (number := key - SOUND_TYPE) not in numbers or number in sounds:
            continue
        volume = files[f"resource.{place >> place_bits:03}"]
        at = place % (1 << place_bits)
        _, packed, size, method = PACKED.unpack_from(volume, at)
        data = volume[at + PACKED.size :][: packed - 4]
        if method not in (STORED, LZW):
            raise GameError("a sound is packed in an unknown way")
        sounds[number] = _unpack(data, size) if method == LZW else data
    return {number: sounds[number] for number in numbers}


def _unpack(packed: bytes, size: int) -> bytes:
    bits, left = int.from_bytes(packed, "big"), 8 * len(packed)
    out, strings, last, width = bytearray(), [], b"", 9
    while len(out) < size:
        left -= width
        if left < 0:
            raise GameError("a sound is cut short")
        code = bits >> left & (1 << width) - 1
        if code in (CLEAR, END):
            strings, last, width = [], b"", 9
            continue
        if code < CLEAR:
            string = bytes([code])
        elif code - FIRST_FREE < len(strings):
            string = strings[code - FIRST_FREE]
        else:
            string = last + last[:1]
        if last:
            strings.append(last + string[:1])
        out += string
        last = string
        if FIRST_FREE + len(strings) + 1 >= 1 << width and width < LONGEST_CODE:
            width += 1
    return bytes(out)


def build_module(
    game: Game, files: dict[str, bytes], sounds: dict[int, bytes]
) -> bytes:
    asm = Assembler()
    add_header(asm, f"{game.title} (Amiga, {game.year}), custom module", len(sounds))
    add_setup(asm, TIMER)
    add_servers(asm, [f"driver {at}" for at in game.driver.servers])
    add_texts(asm, "Sierra SCI", game.title, game.author)
    _add_functions(asm, game, sounds)

    program, pointers = load_executable(files[PROGRAM], 0)
    code = range(game.sound_code, game.sound_code + game.sound_code_size)
    variables = range(game.variables, game.variables + VARIABLES_SIZE)
    if any(at in code or at in variables for at in pointers):
        raise GameError("the sound code does not keep to itself")
    asm.align(2)
    asm.label("sound code")
    asm.blob(program[code.start : code.start + game.tick])
    asm.label("tick")
    asm.blob(program[code.start + game.tick : code.stop])
    _add_state(
        asm,
        game.driver,
        game.playing,
        files[DRIVER],
        program[variables.start : variables.stop],
    )

    asm.align(4)
    asm.label("bank")
    asm.blob(files[game.bank][2:])
    for number, sound in sounds.items():
        asm.align(4)
        asm.label(f"start {number}")
        asm.blob(sound[:REPLACED])
        asm.label(f"song {number}")
        asm.blob(sound)
    return asm.executable(CHIP_MEMORY)


def _add_state(
    asm: Assembler, places: Driver, song: Playing, driver: bytes, variables: bytes
) -> None:
    """Add all that changes while playing, and a copy of how it is before.

    The driver keeps its variables among its code, so that is part of it.
    """
    image, pointers = load_executable(driver, 0)
    pointers = {at: f"driver {to}" for at, to in pointers.items()}
    labels = {to: f"driver {to}" for to in (0, places.call, *places.servers)}
    labels |= {int(name.split()[1]): name for name in pointers.values()}
    size = len(image)
    image += variables
    labels[size] = "variables"
    playing = (len(image) + 3) // 4 * 4
    image += bytes(playing - len(image) + PLAYING_SIZE)
    labels |= {playing: "playing", playing + song.signal: "signal"}
    image[playing + song.volume] = 127
    pointers[playing + HANDLE] = "handle"

    for at, words in (
        (places.memory, (0x203C, 0, 0, 0x600C)),
        (places.claim, SKIP_CLAIM),
    ):
        struct.pack_into(f">{len(words)}H", image, at, *words)
    pointers[places.memory + 2] = "buffers"

    asm.align(4)
    asm.label("state before")
    done = 0
    for at in sorted(pointers):
        if at < done:
            raise GameError("unexpected pointers in the driver")
        asm.blob(image[done:at])
        asm.words(pointers[at])
        done = at + 4
    asm.blob(image[done:])
    asm.align(4)
    asm.label("state")
    done = 0
    for at in sorted(labels):
        asm.blob(bytes(at - done))
        asm.label(labels[at])
        done = at
    asm.blob(bytes(len(image) - done))
    asm.align(4)
    asm.label("handle")
    asm.words(0, 0)
    asm.label("buffers")
    asm.blob(bytes(places.buffers_size))


def _add_functions(asm: Assembler, game: Game, sounds: Iterable[int]) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, JSR, "silence")
    asm.words(0x41F9, "state before", 0x43F9, "state", 0x203C, "state", 0x90BC)
    asm.words("state before", 0xE488, 0x5340)  # d0: size in longs, less one
    asm.words(0x22D8, 0x51C8, 0xFFFC)
    asm.words(0x302D, 44, 0x5340, 0xE748)  # 8 * (dtg_SndNum - 1)
    asm.words(0x41F9, "songs", 0x2470, 0x0000, 0x2670, 0x0004)  # a2, a3
    asm.words(0x23CA, "handle", 0x7000 | REPLACED // 4 - 1, 0x24DB, 0x51C8, 0xFFFC)
    asm.words(JSR, "find variables")
    for _ in range(3):  # for three answers nobody reads
        asm.words(0x4879, "answers")
    asm.words(0x4879, f"driver {game.driver.call}")
    _add_request(asm, SET_DRIVER, 18)
    asm.words(0x4879, "bank")
    _add_request(asm, SET_BANK, 6)
    for request, value in ((RESUME, 1), (MASTER_VOLUME, 15), (SOUND_ON, 1)):
        asm.words(0x3F3C, value)
        _add_request(asm, request, 4)
    asm.words(0x4267, 0x4879, "playing")
    _add_request(asm, PLAY, 8)
    asm.words(0x3B7C, TIMER, 54, 0x206D, 100, CALL_A0)  # dtg_Timer, dtg_SetTimer
    asm.words(0x33FC, 1, "active", *RESTORE, RTS)
    asm.label("songs")
    for number in sounds:
        asm.words(f"song {number}", f"start {number}")
    asm.label("answers")
    asm.words(0)
    asm.label("active")
    asm.words(0)

    asm.label("find variables")
    asm.words(0x49F9, "variables", 0xD9FC, 0, game.a4_after, RTS)

    asm.label("end_sound")
    asm.words(*SAVE, JSR, "silence", *RESTORE, RTS)

    asm.label("silence")
    asm.words(0x4279, "active", 0x41F9, 0x00DF, 0xF000, 0x7000)
    asm.words(0x317C, 0x0780, 0x009A, 0x317C, 0x000F, 0x0096)
    for volume in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, volume)
    asm.words(RTS)

    asm.label("interrupt")
    asm.words(*SAVE, 0x4A79, "active")
    asm.branch(BEQ, "tick_done")
    # The driver's interrupts wait for the tick. In its middle, they bring back notes
    # that it has just ended. In the game, that depends on chance.
    asm.words(0x40E7, 0x007C, 0x0700)
    asm.words(JSR, "find variables", JSR, "tick", 0x46DF)
    asm.words(0x0C39, ENDED, "signal")
    asm.branch(BNE, "tick_done")
    asm.words(JSR, "silence", 0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("tick_done")
    asm.words(*RESTORE, RTS)


def _add_request(asm: Assembler, request: int, arguments: int) -> None:
    """Add a call of the interpreter's sound code; the last argument says what for."""
    asm.words(0x3F3C, request, JSR, "sound code", 0x4FEF, arguments)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        game, files, sounds = read_game(source)
        module = build_module(game, files, sounds)
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, source, game.key, [f"sound {number}" for number in sounds])
    print(f"{target}: {len(module)} bytes, {len(sounds)} songs")


if __name__ == "__main__":
    main()
