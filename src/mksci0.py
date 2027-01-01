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
"""Extract the music of an earlier Sierra adventure as one custom module.

usage: mksci0.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip of a game in GAMES. OUTFILE is a DeliTracker custom module. By
convention its name ends in .cus.

The songs are played by the game's own sound driver, which reads them itself. The game
only loads the instruments and counts the time. Later Sierra games work differently: see
mksci.py.

The licence above covers this script, not the music.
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

DRIVER, BANK, MAP = FILES = ("amigasnd.drv", "bank.001", "resource.map")

# 60 steps a second, as on an American Amiga. The game counts pictures on the screen.
TIMER = 11823

# The driver's functions, by the number that asks for each
START_DRIVER, START_SONG, TICK = 0x04, 0x0C, 0x10
FUNCTIONS = 10  # the first pointers in the driver; after them, three for each voice
VOICE, SERVER = 1, 2  # of those three, the second and third
# Its calls to the system for memory and interrupts. The module has seen to both.
SYSTEM_CALLS = b"\x4e\xae\xff\x3a", b"\x4e\xae\xff\x5e"
NO_ANSWER = b"\x70\x00\x4e\x71"  # moveq #0,d0; nop
# The newest drivers keep a note's fine tuning in the top byte of the next voice's
# address. A 68000 ignores that byte, but UADE doesn't.
PUT_TUNING, GET_TUNING = b"\x13\x6e\x00\x20\x00\x08", b"\x16\x29\x00\x08"
PUT_ELSEWHERE, GET_ELSEWHERE = b"\x19\x6e\x00\x20", b"\x16\x2c"  # and the distance

# What the game tells the driver at its start, and about a song
SETTINGS_SIZE, INSTRUMENTS = 0x2A, 0x20
SONG_SIZE, HANDLE, SIGNAL, VOLUME = 0x80, 0x08, 0x18, 0x1A
FULL_VOLUME = 15
OVER = 0xFFFF  # in SIGNAL

BANK_MAGIC = b"X0iUo123"
BANK_HEADER = struct.Struct(">8s30sH")  # magic, name and number of instruments
INSTRUMENT = struct.Struct(">H30sHBHIHIH12s")
NUMBERS = 128

SOUND = 4  # a type of resource
MAP_ENTRY, MAP_END = struct.Struct("<HI"), 0xFFFF
NUMBER_BITS, PLACE_BITS = 11, 26
PACKED = struct.Struct("<4H")  # key, packed and full size, and method
STORED, LZW, HUFFMAN = range(3)
CLEAR, END, FIRST_FREE = 0x100, 0x101, 0x102
LONGEST_CODE = 12
PATCH_HEADER = 2  # bytes before a sound in a file of its own


class Game(NamedTuple):
    key: str
    title: str
    year: int
    author: str
    contents: int  # CRC of FILES
    songs: tuple[int, ...]  # without recordings and short signals
    cuts_ends: bool = False  # of the samples, as it loads them


GAMES = (
    Game(
        key="spacequest3",
        title="Space Quest III",
        year=1989,
        author="Bob Siebenberg (composer)",
        contents=0x30C8BE48,
        songs=(
            1,
            10,
            11,
            12,
            13,
            14,
            16,
            23,
            24,
            25,
            26,
            64,
            66,
            69,
            72,
            73,
            86,
            87,
            93,
            99,
        ),
        cuts_ends=True,
    ),
    Game(
        key="herosquest",
        title="Hero's Quest",
        year=1989,
        author="Mark Seibert (composer)",
        contents=0xD3A5A83B,
        songs=(
            1,
            2,
            3,
            8,
            11,
            12,
            13,
            20,
            21,
            22,
            23,
            24,
            25,
            26,
            32,
            37,
            38,
            39,
            40,
            41,
            48,
            49,
            50,
            51,
            61,
            64,
            67,
            70,
            73,
            76,
            77,
            79,
            80,
            82,
            88,
            93,
            96,
            97,
            98,
            99,
        ),
    ),
    Game(
        key="larry2",
        title="Leisure Suit Larry 2",
        year=1989,
        author="Al Lowe (composer), Mark Seibert (Amiga)",
        contents=0x42A568B4,
        songs=(
            3,
            9,
            101,
            102,
            103,
            104,
            105,
            106,
            107,
            108,
            109,
            110,
            111,
            112,
            113,
            114,
            115,
            116,
            117,
        ),
    ),
    Game(
        key="larry3",
        title="Leisure Suit Larry 3",
        year=1990,
        author="Mike Dana (composer)",
        contents=0xE1A946AD,
        songs=(
            8,
            10,
            32,
            110,
            120,
            206,
            261,
            265,
            299,
            323,
            330,
            331,
            332,
            335,
            340,
            341,
            380,
            390,
            395,
            399,
            430,
            431,
            432,
            435,
            451,
            452,
            453,
            454,
            455,
            480,
            481,
            483,
            484,
            485,
            486,
            487,
            488,
            489,
            490,
            491,
            492,
            499,
            500,
            501,
            502,
            503,
            531,
            535,
            536,
            540,
            560,
            599,
            600,
            610,
            630,
            640,
            699,
            2,
            6,
        ),
    ),
    Game(
        key="policequest2",
        title="Police Quest II",
        year=1990,
        author="Mark Seibert (composer)",
        contents=0x480A9B8C,
        songs=(
            1,
            2,
            3,
            4,
            5,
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
            18,
            21,
            24,
            27,
            29,
            32,
            33,
            35,
            36,
            38,
            40,
            47,
            48,
        ),
    ),
    Game(
        key="camelot",
        title="Conquests of Camelot",
        year=1990,
        author="Mark Seibert (composer)",
        contents=0x4EE04EBB,
        songs=(
            1,
            2,
            3,
            4,
            5,
            9,
            12,
            15,
            16,
            17,
            18,
            20,
            22,
            23,
            24,
            26,
            27,
            28,
            31,
            32,
            34,
            35,
            36,
            37,
            38,
            41,
            42,
            43,
            44,
            45,
            46,
            55,
            59,
            60,
            61,
            63,
            69,
            70,
            71,
            72,
            73,
            74,
            75,
            85,
            86,
            87,
            88,
            91,
            92,
            94,
            97,
            99,
            100,
            101,
            102,
            107,
            108,
            109,
            110,
            114,
            115,
            116,
            117,
            118,
            119,
            120,
            122,
        ),
    ),
    Game(
        key="colonelsbequest",
        title="The Colonel's Bequest",
        year=1990,
        author="Ken Allen (composer)",
        contents=0x0E956A10,
        songs=(
            1,
            3,
            4,
            5,
            6,
            8,
            9,
            10,
            13,
            16,
            18,
            19,
            20,
            24,
            27,
            31,
            33,
            34,
            38,
            46,
            52,
            53,
            54,
            56,
            57,
            61,
            62,
            63,
            64,
            70,
            85,
            92,
            100,
            117,
            118,
            119,
            120,
            130,
            200,
            201,
            202,
            203,
            204,
            220,
            221,
            223,
            224,
            225,
            226,
            229,
        ),
    ),
    Game(
        key="iceman",
        title="Code-Name: Iceman",
        year=1990,
        author="unknown",
        contents=0x6DC85113,
        songs=(
            1,
            2,
            5,
            6,
            7,
            8,
            14,
            29,
            56,
            57,
            59,
            60,
            63,
            64,
            65,
            66,
            67,
            69,
            70,
            71,
            73,
            74,
            78,
            79,
            80,
            81,
            82,
            83,
            84,
            90,
            92,
            93,
            99,
        ),
    ),
    Game(
        key="hoyle2",
        title="Hoyle's Book of Games 2",
        year=1990,
        author="Rob Atesalp (composer)",
        contents=0xB9A9A45D,
        songs=(4, 7, 9, 10, 17, 20),
    ),
    Game(
        key="kingsquest4",
        title="King's Quest IV",
        year=1990,
        author="William Goldstein (composer), Rob Atesalp (Amiga)",
        contents=0x510C5871,
        songs=(
            1,
            2,
            5,
            6,
            7,
            8,
            9,
            10,
            11,
            12,
            14,
            15,
            16,
            17,
            18,
            19,
            20,
            21,
            22,
            23,
            24,
            25,
            26,
            27,
            28,
            29,
            30,
            31,
            32,
            33,
            34,
            35,
            36,
            37,
            39,
            41,
            43,
            44,
            46,
            47,
            49,
            50,
            52,
            54,
            55,
            56,
            57,
            58,
            60,
            61,
            62,
            64,
            66,
            67,
            69,
            77,
            78,
            79,
            103,
            104,
            105,
            106,
            200,
            201,
            202,
            203,
            606,
            607,
            608,
            609,
        ),
    ),
    Game(
        key="hoyle1",
        title="Hoyle's Book of Games 1",
        year=1990,
        author="Rob Atesalp (composer)",
        contents=0x78EC8D4F,
        songs=(
            4,
            5,
            7,
            8,
            9,
            10,
            12,
            13,
            14,
            15,
            17,
            18,
            20,
            21,
            22,
            23,
            24,
            25,
            26,
            27,
            28,
            1,
            2,
            3,
        ),
    ),
)


def read_game(source: Path) -> tuple[Game, dict[str, bytes], dict[int, bytes]]:
    """Return the game, its files, and its songs by number."""
    files = {}
    for disk in read_disks(source):
        for name, data in adf_tree(disk):
            files.setdefault(name.rpartition("/")[2], data)
    if any(name not in files for name in FILES):
        raise GameError("not a supported game")
    contents = zlib.crc32(b"".join(files[name] for name in FILES))
    for game in GAMES:
        if contents == game.contents:
            return game, files, read_sounds(files, game.songs)
    raise GameError("not a supported release")


def read_sounds(files: dict[str, bytes], numbers: Iterable[int]) -> dict[int, bytes]:
    """Return sounds by number. A file of its own goes before one in a volume."""
    places = {}
    for key, place in MAP_ENTRY.iter_unpack(files[MAP]):
        if key == MAP_END:
            break
        places.setdefault(key, place)
    sounds = {}
    for number in numbers:
        if patch := files.get(f"sound.{number:03}"):
            sounds[number] = patch[PATCH_HEADER:]
            continue
        place = places[SOUND << NUMBER_BITS | number]
        volume = files[f"resource.{place >> PLACE_BITS:03}"]
        at = place % (1 << PLACE_BITS)
        _, packed, size, method = PACKED.unpack_from(volume, at)
        data = volume[at + PACKED.size :][: packed - 4]
        unpack = {STORED: bytes, LZW: _unpack_lzw, HUFFMAN: _unpack_huffman}[method]
        sounds[number] = unpack(data)
        if len(sounds[number]) != size:
            raise GameError("a sound is damaged")
    return sounds


def _unpack_lzw(packed: bytes) -> bytes:
    """Undo LZW. A new code stands for the last string and the byte after it."""
    bits, left = int.from_bytes(packed, "little"), 8 * len(packed)
    out, strings, width = bytearray(), [], 9
    while left >= width:
        code = bits & (1 << width) - 1
        bits, left = bits >> width, left - width
        if code == END:
            break
        if code == CLEAR:
            strings, width = [], 9
            continue
        start = len(out)
        if code < CLEAR:
            out.append(code)
        else:
            first, last = strings[code - FIRST_FREE]
            for at in range(first, last + 1):
                out.append(out[at])
        full = FIRST_FREE + len(strings) == 1 << width
        if full and width < LONGEST_CODE:
            width, full = width + 1, False
        if not full:
            strings.append((start, len(out)))
    return bytes(out)


def _unpack_huffman(packed: bytes) -> bytes:
    """Undo Huffman codes. Values that aren't in the tree follow as they are."""
    count, end = packed[0], packed[1]
    tree, data = packed[2 : 2 + 2 * count], packed[2 + 2 * count :]
    bits, left = int.from_bytes(data, "big"), 8 * len(data)
    out = bytearray()
    while True:
        node = 0
        while branches := tree[2 * node + 1]:
            left -= 1
            step = branches & 15 if bits >> left & 1 else branches >> 4
            if not step:
                left -= 8
                value = bits >> left & 0xFF
                if value == end:
                    return bytes(out)
                break
            node += step
        else:
            value = tree[2 * node]
        out.append(value)


def build_module(
    game: Game, files: dict[str, bytes], sounds: dict[int, bytes]
) -> bytes:
    asm = Assembler()
    add_header(asm, f"{game.title} (Amiga, {game.year}), custom module", len(sounds))
    add_setup(asm, TIMER)
    image, pointers = load_executable(files[DRIVER], 0)
    for call in SYSTEM_CALLS:
        image = image.replace(call, NO_ANSWER)
    if PUT_TUNING in image:
        spare = struct.pack(">H", len(image))
        image = image.replace(PUT_TUNING, PUT_ELSEWHERE + spare)
        image = image.replace(GET_TUNING, GET_ELSEWHERE + spare) + bytes(4)
    _add_functions(asm, len(image))
    places = [pointers[at] for at in sorted(pointers)][FUNCTIONS:]
    voices = [places[3 * voice : 3 * voice + 3] for voice in range(4)]
    for number, voice in enumerate(voices):
        asm.label(f"server {number}")
        asm.words(0x43F9, f"driver {voice[VOICE]}")
        asm.words(0x4EF9, f"driver {voice[SERVER]}")
    add_servers(asm, [f"server {number}" for number in range(4)])
    add_texts(asm, "Sierra SCI", game.title, game.author)

    asm.align(2)
    for name, size in (("active", 2), ("settings", SETTINGS_SIZE), ("song", SONG_SIZE)):
        asm.label(name)
        asm.blob(bytes(size))
    asm.label("handle")
    asm.words(0, 0)
    asm.label("songs")
    for number in sounds:
        asm.words(f"sound {number}")

    for name in ("driver", "fresh"):  # the driver keeps its state among its code
        at = 0
        asm.align(4)
        while at < len(image):
            asm.label(f"{name} {at}")
            if at in pointers:
                asm.words(f"driver {pointers[at]}")
                at += 4
            else:
                asm.blob(image[at : at + 1])
                at += 1
    _add_instruments(asm, files[BANK], game.cuts_ends)
    for number, sound in sounds.items():
        asm.align(2)
        asm.label(f"sound {number}")
        asm.blob(sound)
    return asm.executable(CHIP_MEMORY)


def _add_functions(asm: Assembler, driver_size: int) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, JSR, "silence")
    asm.words(0x41F9, "fresh 0", 0x43F9, "driver 0", 0x303C, driver_size // 4 - 1)
    asm.words(0x22D8, 0x51C8, 0xFFFC)
    asm.words(0x41F9, "song", 0x303C, SONG_SIZE // 2 - 1)
    asm.words(0x4258, 0x51C8, 0xFFFC)
    asm.words(0x302D, 44, 0x5340, 0xE548)  # 4 * (dtg_SndNum - 1)
    asm.words(0x41F9, "songs", 0x23F0, 0x0000, "handle")
    asm.words(0x41F9, "settings", 0x217C, "instruments", INSTRUMENTS)
    asm.words(0x7000 | START_DRIVER, JSR, "driver 0")
    asm.words(0x41F9, "song", 0x217C, "handle", HANDLE)
    asm.words(0x317C, FULL_VOLUME, VOLUME)
    asm.words(0x7000 | START_SONG, JSR, "driver 0")
    asm.words(0x33FC, 1, "active", *RESTORE, RTS)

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
    asm.words(0x2F0D, 0x40E7, 0x007C, 0x0700)
    asm.words(0x41F9, "song", 0x7000 | TICK, JSR, "driver 0", 0x46DF, 0x2A5F)
    asm.words(0x41F9, "song", 0x0C68, OVER, SIGNAL)
    asm.branch(BNE, "tick_done")
    asm.words(0x4279, "active", 0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("tick_done")
    asm.words(*RESTORE, RTS)


def _add_instruments(asm: Assembler, bank: bytes, cuts_ends: bool) -> None:
    """Add the instruments as the game has them after loading."""
    magic, _, count = BANK_HEADER.unpack_from(bank)
    if magic != BANK_MAGIC:
        raise GameError("unknown instruments")
    at, numbers, samples = BANK_HEADER.size, {}, []
    for index in range(count):
        number, _, *values = INSTRUMENT.unpack_from(bank, at)
        at += INSTRUMENT.size
        flags, transpose, attack, loop_at, loop, tail_at, tail, envelope = values
        # The last part may be -1 words long, and the game counts in 16 bits
        size, skipped = 2 * (attack + loop + tail) & 0xFFFF, 0
        if cuts_ends and envelope[0]:
            size, skipped, tail = 2 * (attack + loop + 1), 2 * (tail - 1), 2
        asm.align(2)
        asm.label(f"instrument {index}")
        asm.words(flags, attack, loop_at >> 16, loop_at & 0xFFFF, loop)
        asm.words(tail_at >> 16, tail_at & 0xFFFF, tail, f"sample {index}")
        asm.blob(bytes([transpose]) + envelope)
        samples.append(bank[at : at + size])
        at += size + skipped
        numbers[number] = index
    asm.align(2)
    asm.label("instruments")
    asm.blob(bytes(0x20))
    for number in range(NUMBERS):  # the first stands in for those that are missing
        asm.words(f"instrument {numbers.get(number, 0)}")
    for index, sample in enumerate(samples):
        asm.align(2)
        asm.label(f"sample {index}")
        asm.blob(sample)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        game, files, sounds = read_game(source)
        module = build_module(game, files, sounds)
    except (GameError, OSError, zipfile.BadZipFile) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, source, game.key, [f"Sound {number}" for number in sounds])
    print(f"{target}: {len(module)} bytes, {len(sounds)} songs")


if __name__ == "__main__":
    main()
