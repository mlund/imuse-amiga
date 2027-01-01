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
"""Build a DeliTracker custom module from a game by Dynamix for the Amiga.

usage: mkdynamix.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip of a game in GAMES. OUTFILE is a DeliTracker custom module. By
convention its name ends in .cus.

The player is two programs. One reads the song and shares out the voices, and is part of
the game. The other is a driver for the Amiga, in a file of its own. They are the same
in every game.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks
from amigahunk import CHIP_MEMORY, Assembler, load_executable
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
from imploder import explode

DRIVER = "amigasnd.drv"

# Places in the player, from its start
CODE_SIZE, VARIABLES_SIZE = 0x2486, 0x1FC
FIND_DRIVER, START_DRIVER, PLAY, TICK = 0, 0x3A, 0x262, 0x1788

# Places in the driver. STATE is what it changes as it plays.
STATE = range(0x298), range(0x14B4, 0x14BA), range(0x14DA, 0x14F2)
BUFFERS, BUFFER_SIZE = range(0x14BA, 0x14DA, 4), 224
INTERRUPTS = 0x1C90, 0x1CE4, 0x1D3C, 0x1D94
# It asks the system for memory and the sound chip. The module has seen to both.
ASK_SYSTEM, ASKED = 0x14FC, 0x16A8

# What the game knows of a song
RECORD = 0x180
SONG_POINTER, PRIORITY, LOOPS, VOLUME, SONG_DATA = 0xC, 0x160, 0x161, 0x162, 0x16E
TIME, STATUS = 0x158, 0x15C
OVER = 0xFF  # in STATUS
FULL_VOLUME = 127

BLS = 0x6300
CONTAINER = 1 << 31  # in a part's size: it has more parts inside
RUNS, LZW = 1, 2  # ways of packing
FIRST_STRING, MOST_BITS = 0x101, 12
VOLUME_ENTRY = struct.Struct("<13sI")  # name and size of a file in volume.*
NO_FILE = 0xFFFFFFFF


@dataclass(frozen=True)
class Game:
    key: str
    title: str
    year: int
    author: str
    program: str
    releases: dict[int, tuple[int, int]]  # CRC of the files: variables and code
    timer: int
    sounds: str
    songs: dict[str, str]  # file and title


GAMES = (
    Game(
        key="nova9",
        title="Nova 9: The Return of Gir Draxon",
        year=1992,
        author="unknown",
        program="ttl",
        releases={0xA6D14D43: (0xE430, 0x10492)},
        timer=12500,
        sounds="nova9.pch",
        songs={"nova9.sng": "Title"},
    ),
    Game(
        key="willybeamish",
        title="The Adventures of Willy Beamish",
        year=1992,
        author="Chris Stevens, Don Latarski & Jan Paul Moorhead (composers), "
        "Ken Rogers & Jan Paul Moorhead (Amiga)",
        program="willy",
        releases={0xE80B8D0D: (0x1AD64, 0x1B20A)},
        timer=12100,
        sounds="patches.big",
        songs={
            "w1001.sng": "w1001",
            "w1002.sng": "w1002",
            "w1003.sng": "w1003",
            "w1004.sng": "w1004",
            "w1005.sng": "w1005",
            "w1006.sng": "w1006",
            "w1007.sng": "w1007",
            "w1008.sng": "w1008",
            "w1009.sng": "w1009",
            "w1010.sng": "w1010",
            "w1011.sng": "w1011",
            "w1012.sng": "w1012",
            "w1013.sng": "w1013",
            "w1015.sng": "w1015",
            "w1016.sng": "w1016",
            "w1017.sng": "w1017",
            "w1018.sng": "w1018",
            "w1019.sng": "w1019",
            "w1020.sng": "w1020",
            "w1021.sng": "w1021",
            "w1022.sng": "w1022",
            "w1023.sng": "w1023",
            "w1025.sng": "w1025",
            "w1026.sng": "w1026",
            "w1027.sng": "w1027",
            "w1028.sng": "w1028",
            "w1029.sng": "w1029",
            "w1030.sng": "w1030",
            "w1031.sng": "w1031",
            "w1032.sng": "w1032",
            "w1033.sng": "w1033",
            "w1035.sng": "w1035",
            "w1036.sng": "w1036",
            "w1037.sng": "w1037",
            "w1038.sng": "w1038",
            "w1039.sng": "w1039",
            "w1040.sng": "w1040",
            "w1041.sng": "w1041",
            "w1042.sng": "w1042",
            "w1043.sng": "w1043",
            "w1044.sng": "w1044",
            "w1046.sng": "w1046",
            "w1047.sng": "w1047",
            "w1049.sng": "w1049",
            "w1052.sng": "w1052",
            "w1057.sng": "w1057",
            "w1058.sng": "w1058",
            "w1059.sng": "w1059",
            "w1060.sng": "w1060",
            "w1061.sng": "w1061",
            "w1062.sng": "w1062",
            "w1063.sng": "w1063",
            "w1064.sng": "w1064",
            "w1065.sng": "w1065",
            "w1066.sng": "w1066",
            "w1067.sng": "w1067",
            "w1069.sng": "w1069",
            "w1070.sng": "w1070",
            "w1071.sng": "w1071",
            "w1072.sng": "w1072",
            "w1073.sng": "w1073",
            "w1074.sng": "w1074",
            "w1075.sng": "w1075",
            "w1077.sng": "w1077",
            "w1078.sng": "w1078",
            "w1079.sng": "w1079",
            "w1081.sng": "w1081",
            "w1082.sng": "w1082",
            "w1083.sng": "w1083",
            "w1084.sng": "w1084",
            "w1086.sng": "w1086",
            "w1087.sng": "w1087",
            "w1089.sng": "w1089",
            "w1090.sng": "w1090",
            "w1091.sng": "w1091",
            "w1092.sng": "w1092",
            "w1096.sng": "w1096",
            "w1098.sng": "w1098",
            "w1099.sng": "w1099",
            "w1100.sng": "w1100",
            "w1101.sng": "w1101",
            "w1102.sng": "w1102",
            "w1103.sng": "w1103",
            "w1104.sng": "w1104",
            "w1106.sng": "w1106",
            "w1108.sng": "w1108",
            "w1109.sng": "w1109",
            "w1111.sng": "w1111",
            "w1112.sng": "w1112",
            "w1113.sng": "w1113",
            "w1114.sng": "w1114",
            "w1115.sng": "w1115",
            "w1116.sng": "w1116",
            "w1117.sng": "w1117",
            "w1118.sng": "w1118",
            "w1119.sng": "w1119",
            "w1120.sng": "w1120",
            "w1121.sng": "w1121",
            "w1122.sng": "w1122",
            "w1124.sng": "w1124",
            "w1126.sng": "w1126",
            "w1127.sng": "w1127",
            "w1128.sng": "w1128",
            "w1129.sng": "w1129",
            "w1130.sng": "w1130",
            "w1131.sng": "w1131",
            "w1132.sng": "w1132",
            "w1133.sng": "w1133",
            "w1134.sng": "w1134",
            "w1135.sng": "w1135",
        },
    ),
    Game(
        key="redbaron",
        title="Red Baron",
        year=1992,
        author="Cayanie Music (composer), Ken Rogers (Amiga)",
        program="ps",
        releases={0x01BB1D26: (0x30060, 0x30506), 0x5D202277: (0x30E34, 0x312DA)},
        timer=12000,
        sounds="patches.pch",
        songs={
            "title.sng": "title",
            "dynamix.sng": "dynamix",
            "credits.sng": "credits",
            "board.sng": "board",
            "warend1.sng": "warend1",
            "medal.sng": "medal",
            "promote.sng": "promote",
            "timepass.sng": "timepass",
            "death.sng": "death",
        },
    ),
)


def read_game(source: Path) -> tuple[Game, int, int, dict[str, bytes]]:
    """Return the game, where its variables and player are, and its files."""
    files = {}
    for disk in read_disks(source):
        for name, data in adf_tree(disk):
            files[name] = data
            if name.startswith("volume.0"):
                files |= _read_volume(data)
    for game in GAMES:
        names = (game.program, DRIVER, game.sounds, *game.songs)
        if all(name in files for name in names):
            used = {name: files[name] for name in names}
            contents = zlib.crc32(b"".join(used.values()))
            if contents in game.releases:
                return game, *game.releases[contents], used
    raise GameError("not a supported release")


def _read_volume(volume: bytes) -> Iterator[tuple[str, bytes]]:
    at = 0
    while at + VOLUME_ENTRY.size <= len(volume):
        name, size = VOLUME_ENTRY.unpack_from(volume, at)
        at += VOLUME_ENTRY.size
        if size != NO_FILE:
            name = name.split(b"\0")[0].decode("latin-1").lower()
            yield name, volume[at : at + size]
            at += size


def unpack(file: bytes) -> bytes:
    """Return the contents of the first part that isn't a container."""
    at = 8
    while (size := struct.unpack_from("<I", file, at - 4)[0]) & CONTAINER:
        at += 8
    method, length = struct.unpack_from("<BI", file, at)
    packed = file[at + 5 : at + size]
    data = {RUNS: _unpack_runs, LZW: _unpack_lzw}[method](packed)
    if len(data) != length:
        raise GameError("damaged file")
    return data[2 + data[1] :]  # after a header


def _unpack_runs(packed: bytes) -> bytes:
    out, at = bytearray(), 0
    while at < len(packed):
        count, at = packed[at], at + 1
        if count & 0x80:
            out += packed[at : at + 1] * (count & 0x7F)
            at += 1
        else:
            out += packed[at : at + count]
            at += count
    return bytes(out)


def _unpack_lzw(packed: bytes) -> bytes:
    """Undo LZW with codes of 9 bits or more, the lowest bit first."""
    bits, left = int.from_bytes(packed, "little"), 8 * len(packed)
    strings = {code: bytes([code]) for code in range(256)}
    out, last, width, new = bytearray(), b"", 9, FIRST_STRING - 1
    while left >= width:
        code = bits & (1 << width) - 1
        bits, left = bits >> width, left - width
        if last:
            strings[new] = last + strings.get(code, last)[:1]
        last = strings[code]
        out += last
        new += 1
        if new == 1 << width and width < MOST_BITS:
            width += 1
    return bytes(out)


def build_module(
    game: Game, variables: int, code: int, files: dict[str, bytes]
) -> bytes:
    asm = Assembler()
    add_header(
        asm, f"{game.title} (Amiga, {game.year}), custom module", len(game.songs)
    )
    add_setup(asm, game.timer)
    _add_player_functions(asm, game, code)
    add_servers(asm, [f"driver_{at:x}" for at in INTERRUPTS])
    add_texts(asm, "Dynamix", game.title, game.author)
    asm.align(2)
    asm.label("record")
    asm.blob(bytes(RECORD))

    program, pointers = explode(files[game.program], 0)
    names = {at: f"game_{to:x}" for at, to in pointers.items()}
    state = range(variables, variables + VARIABLES_SIZE)
    for part in (state, range(code, code + CODE_SIZE)):
        _add_part(asm, "game", program, part, names)
    driver, pointers = load_executable(files[DRIVER], 0)
    struct.pack_into(">2H", driver, ASK_SYSTEM, 0x6000, ASKED - ASK_SYSTEM - 2)
    names = {at: f"driver_{to:x}" for at, to in pointers.items()}
    names |= {at: f"buffer {number}" for number, at in enumerate(BUFFERS)}
    _add_part(asm, "driver", driver, range(len(driver)), names)

    # What playing changes, which a new start needs as it was
    asm.label("fresh")
    changed = [(f"game_{variables:x}", program, state)]
    changed += [(f"driver_{part.start:x}", driver, part) for part in STATE]
    for name, image, part in changed:
        asm.words(name, len(part) - 1)
        asm.blob(image[part.start : part.stop])
    asm.words(0, 0)
    for number in range(len(BUFFERS)):
        asm.label(f"buffer {number}")
        asm.blob(bytes(BUFFER_SIZE))

    asm.label("songs")
    for name in game.songs:
        loops, priority = files[name][-2:]
        asm.words(name, priority << 8 | loops, 0)
    for name in (game.sounds, *game.songs):
        asm.align(2)
        asm.label(name)
        asm.blob(unpack(files[name]))
    return asm.executable(CHIP_MEMORY)


def _add_player_functions(asm: Assembler, game: Game, code: int) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    find_driver, start_driver, play, tick = (
        f"game_{code + at:x}" for at in (FIND_DRIVER, START_DRIVER, PLAY, TICK)
    )
    asm.label("init_sound")
    asm.words(*SAVE, JSR, "silence")
    asm.words(0x41F9, "fresh")
    asm.label("next_part")
    asm.words(0x2018)
    asm.branch(BEQ, "fresh_done")
    asm.words(0x2240, 0x3018)  # a1: the data to replace, d0: its size less one
    asm.label("next_byte")
    asm.words(0x12D8, 0x51C8, 0xFFFC)
    asm.branch(BRA, "next_part")
    asm.label("fresh_done")
    asm.words(0x33FC, 0, "last_time")
    asm.words(0x43F9, "record", 0x2049, 0x303C, RECORD // 4 - 1, 0x7200)  # a1, a0
    asm.words(0x20C1, 0x51C8, 0xFFFC)
    asm.words(0x302D, 44, 0x5340, 0xE748)  # 8 * (dtg_SndNum - 1)
    asm.words(0x41F9, "songs", 0xD0C0)
    asm.words(0x2350, SONG_DATA, 0x3368, 4, PRIORITY)  # with LOOPS
    asm.words(0x137C, FULL_VOLUME, VOLUME)
    asm.words(0x41E9, SONG_DATA, 0x2348, SONG_POINTER)
    asm.words(0x41F9, "driver_0", JSR, find_driver)
    asm.words(0x41F9, game.sounds, JSR, start_driver)
    asm.words(0x41F9, "record", 0x7001, JSR, play)
    asm.words(*RESTORE, RTS)

    asm.label("end_sound")
    asm.words(*SAVE, JSR, "silence", *RESTORE, RTS)

    asm.label("silence")
    asm.words(0x41F9, 0x00DF, 0xF000, 0x7000)
    asm.words(0x317C, 0x0780, 0x009A, 0x317C, 0x000F, 0x0096)
    for volume in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, volume)
    asm.words(RTS)

    # Most songs repeat until the game stops them. They are over when their clock goes
    # back. The driver's interrupts wait for the tick. In its middle, they bring back
    # notes that it has just ended. In the game, that depends on chance.
    asm.label("interrupt")
    asm.words(*SAVE, 0x2F0D, 0x40E7, 0x007C, 0x0700, JSR, tick, 0x46DF, 0x2A5F)
    asm.words(0x43F9, "record", 0x41F9, "last_time", 0x3210)
    asm.words(0x30A9, TIME, 0x0C29, OVER, STATUS)
    asm.branch(BEQ, "song_over")
    asm.words(0xB250)
    asm.branch(BLS, "tick_done")
    asm.label("song_over")
    asm.words(0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("tick_done")
    asm.words(*RESTORE, RTS)
    asm.label("last_time")
    asm.words(0)


def _add_part(
    asm: Assembler, program: str, image: bytes, part: range, pointers: dict[int, str]
) -> None:
    """Add a part of a program, with a label at every address."""
    at = part.start
    while at < part.stop:
        asm.label(f"{program}_{at:x}")
        if at in pointers:
            asm.words(pointers[at])
            at += 4
        else:
            asm.blob(image[at : at + 1])
            at += 1


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        game, variables, code, files = read_game(source)
        module = build_module(game, variables, code, files)
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(
        target,
        source,
        game.key,
        list(game.songs.values()),
        program=game.program,
        start=code + PLAY,
        tick=code + TICK,
        driver=DRIVER,
        interrupts=INTERRUPTS,
    )
    print(f"{target}: {len(module)} bytes, {len(game.songs)} songs")


if __name__ == "__main__":
    main()
