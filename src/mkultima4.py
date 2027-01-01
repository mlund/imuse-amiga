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
"""Build a DeliTracker custom module with the music of Ultima III or IV for the Amiga.

usage: mkultima4.py SOURCE OUTFILE [ULTIMA3]    (Python 3.10 or newer)

SOURCE is the SPS zip of Ultima IV (1390) or Ultima III (2800). OUTFILE is a DeliTracker
custom module. By convention its name ends in .cus.

Both games have the same player, which gets its own code, scores and sound here. All the
module adds is the end of each song, which the game repeats until it wants another.

Ultima IV looks for its one sound at the address $AAE4. That is its place in the file,
and the game forgets to add where in memory it put the file, so it plays whatever is
there. This module takes the sound from the file, as must be meant. But that is damaged
too: the sound comes in six sizes, and the headers of the smaller ones overwrite most of
the samples for the middle octaves. Ultima III has the same sound intact. Given its zip
as ULTIMA3, all songs follow once more with that.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from pathlib import Path
from typing import NamedTuple

from amigadisk import GameError, adf_tree, read_disks
from amigahunk import CHIP_MEMORY, Assembler, load_executable
from custom import (
    BNE,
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

FRAME = round(PAL_CLOCK / 60) - 1  # PAL clock; the US games count NTSC frames
WAVE_SIZES = (256, 128, 64, 32, 16, 8)  # one sound, for ever higher octaves
OCTAVES = 9  # the last four share the shortest wave


class Song(NamedTuple):
    name: str
    score: str
    number: int  # in the score
    ticks: int  # until it starts over


class Game(NamedTuple):
    key: str
    title: str
    year: int
    program: str
    contents: int  # CRC of all files used
    code: tuple[range, ...]  # the parts of the program to keep
    start: int
    tick: int
    songs: tuple[Song, ...]  # without those that come twice, and the silent ones


class Labels(NamedTuple):
    """What takes the place of the program's addresses."""

    pointers: dict[int, int]  # by where they are
    used: set[int]  # places in the kept code that need a label
    outside: dict[int, str]  # labels for what the module has elsewhere


ULTIMA4 = Game(
    key="ultima4",
    title="Ultima IV: Quest of the Avatar",
    year=1988,
    program="avatar",
    contents=0xB12C984E,
    code=(range(0x456C0, 0x46018),),
    start=0x456C0,
    tick=0x45848,
    songs=(
        Song("outdoors", "muso", 1, 5763),
        Song("combat", "muso", 2, 867),
        Song("shrines and gems", "muso", 3, 2307),
        Song("muso 4", "muso", 4, 2593),
        Song("towns", "must", 1, 7743),
        Song("shops", "must", 4, 1922),
        Song("castles", "musc", 1, 3747),
        Song("dungeons", "musd", 1, 4130),
        Song("Lord British", "musb", 1, 2882),
        Song("musb 2", "musb", 2, 241),
        Song("musb 3", "musb", 3, 241),
        Song("musb 4", "musb", 4, 241),
        Song("musb 5", "musb", 5, 321),
    ),
)
ULTIMA3 = Game(
    key="ultima3",
    title="Ultima III: Exodus",
    year=1986,
    program="exodus",
    contents=0x0F9FB36B,
    code=(
        range(0x28936, 0x28982),
        range(0x2899C, 0x28F02),
        range(0x28FDA, 0x290BC),
    ),
    start=0x28936,
    tick=0x289E8,
    songs=(
        Song("song 1", "mdta", 1, 7921),
        Song("song 2", "mdta", 2, 3841),
        Song("song 3", "mdta", 3, 2593),
        Song("song 4", "mdta", 4, 1283),
        Song("song 5", "mdta", 5, 2881),
        Song("song 6", "mdta", 6, 961),
        Song("song 7", "mdta", 7, 4491),
        Song("song 8", "mdta", 8, 961),
        Song("song 10", "mdta", 10, 961),
        Song("song 11", "mdta", 11, 1153),
    ),
)

# Places in Ultima IV
VARIABLES, LOAD_FILE = 0x2E946, 0x42392
COUNTDOWN, SPEEDS, FLAGS = 0x45DCC, 0x45DE8, 0x45DEC
STATE, STATE_SIZE = 0x45E1E, 0xF4
SONG_NOW, SONG_AFTER = STATE + 0xEB, STATE + 0xEC
SCORE, VOLUME_SHIFT, WAVES = 0x46012, 0x46256, 0x46258
SPEED_TABLES = {
    "musc": 0x45DCE,
    "musd": 0x45DD3,
    "must": 0x45DD8,
    "muso": 0x45DDD,
    "musb": 0x45DE2,
}
PLAYER_ADDRESS = 0xD94  # where among the variables it goes
SOUNDS, FIRST_WAVE = "snds", 0xAAE4

# Places in Ultima III
SCORE_3, WAVES_3 = 0x33B6E, 0x34B9E
RESET_CHIP, STATE_3, FLAGS_3 = 0x2899C, range(0x28EB2, 0x28F02), 0x28FE0
SONG_NOW_3, SONG_AFTER_3 = 0x28FDE, 0x28FDC
WAVE_FILES = [f"acc{number}" for number in range(len(WAVE_SIZES), 0, -1)]
IFF_HEADER = 48


def read_game(source: Path) -> tuple[Game, dict[str, bytes]]:
    files = {
        path.removesuffix(".bin"): data
        for path, data in adf_tree(next(read_disks(source)))
    }
    game = ULTIMA3 if ULTIMA3.program in files else ULTIMA4
    names = [game.program, *dict.fromkeys(song.score for song in game.songs)]
    names += [SOUNDS] if game is ULTIMA4 else WAVE_FILES
    used = {name: files.get(name, b"") for name in names}
    if zlib.crc32(b"".join(used.values())) != game.contents:
        raise GameError("not a supported release")
    return game, used


def read_waves(files: dict[str, bytes]) -> bytes:
    """Return the sound in all its sizes, the longest first."""
    if SOUNDS in files:
        return files[SOUNDS][FIRST_WAVE:]
    return b"".join(files[name][IFF_HEADER:] for name in WAVE_FILES)


def build_module(
    game: Game, files: dict[str, bytes], intact: bytes | None = None
) -> bytes:
    """Return the module; with intact waves, the songs come once more with those."""
    sounds = {"waves": read_waves(files)}
    if intact:
        sounds["intact waves"] = intact
    asm = Assembler()
    version = f"{game.title} (Amiga, {game.year}), custom module"
    add_header(asm, version, len(sounds) * len(game.songs))
    add_setup(asm, FRAME)
    _add_player_functions(asm, game)
    add_servers(asm, ["unused_server"] * 4)
    asm.label("unused_server")
    asm.words(RTS)
    add_texts(asm, "Ultima", game.title, "unknown")
    asm.align(2)
    asm.label("songs")
    for sound in sounds:
        for song in game.songs:
            speeds = SPEED_TABLES.get(song.score)
            asm.words(song.score, sound, _place(speeds) if speeds else "scratch")
            asm.words(song.number, song.ticks)
    asm.label("scratch")
    asm.words(0, 0)

    image, pointers = load_executable(files[game.program], 0)
    used = ENTRIES | {
        to for at, to in pointers.items() if any(at in part for part in game.code)
    }
    if game is ULTIMA4:
        _add_start(asm)
        outside = {VARIABLES: "scratch", LOAD_FILE: "unused_server"}
        asm.label(_place(VOLUME_SHIFT))
        asm.blob(image[VOLUME_SHIFT:WAVES])
        asm.label(_place(WAVES))
        asm.words(*[0] * 2 * OCTAVES)
    else:
        _add_start_3(asm)
        outside = {SCORE_3: game.songs[0].score}
        for number in range(len(WAVE_SIZES)):
            outside[WAVES_3 + sum(WAVE_SIZES[:number])] = f"waves {number}"
        asm.label("first_state")
        asm.blob(image[STATE_3.start : STATE_3.stop])
    labels = Labels(pointers, used, outside)
    for part in game.code:
        _add_code(asm, image, part, labels)

    for sound, data in sounds.items():
        asm.label(sound)
        last = len(WAVE_SIZES) - 1
        asm.words(*(f"{sound} {min(octave, last)}" for octave in range(OCTAVES)))
        for number, size in enumerate(WAVE_SIZES):
            asm.label(f"{sound} {number}")
            at = sum(WAVE_SIZES[:number])
            asm.blob(data[at : at + size])
    for name in dict.fromkeys(song.score for song in game.songs):
        asm.label(name)
        asm.blob(files[name])
    return asm.executable(CHIP_MEMORY)


def _place(address: int) -> str:
    return f"game_{address:x}"


def _add_code(asm: Assembler, image: bytes, part: range, labels: Labels) -> None:
    """Add a part of the program, with labels at the places used."""
    inside = {at for at in labels.pointers if at in part}
    places = {at for at in labels.used if at in part}
    stops = sorted({part.start, *places, *inside, *(at + 4 for at in inside)})
    for at, end in zip(stops, [*stops[1:], part.stop], strict=True):
        if at in places:
            asm.label(_place(at))
        if at in inside:
            to = labels.pointers[at]
            asm.words(labels.outside.get(to) or _place(to))
        else:
            asm.blob(image[at:end])


def _add_player_functions(asm: Assembler, game: Game) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, JSR, "silence")
    asm.words(0x302D, 44, 0x5340, 0xC0FC, 16)  # 16 * (dtg_SndNum - 1)
    asm.words(0x45F9, "songs", 0xD5C0)  # a2: the song
    asm.words(0x33EA, 14, "song_ticks", 0x33EA, 14, "ticks_left")
    asm.words(JSR, "start_song", *RESTORE, RTS)
    asm.label("song_ticks")
    asm.words(0)
    asm.label("ticks_left")
    asm.words(0)

    asm.label("end_sound")
    asm.words(*SAVE, JSR, "silence", *RESTORE, RTS)

    asm.label("silence")
    asm.words(0x41F9, 0x00DF, 0xF000, 0x7000)
    asm.words(0x317C, 0x0780, 0x009A, 0x317C, 0x000F, 0x0096)
    for volume in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, volume)
    asm.words(RTS)

    asm.label("interrupt")
    asm.words(*SAVE, 0x2F0D, JSR, _place(game.tick), 0x2A5F, 0x5379, "ticks_left")
    asm.branch(BNE, "tick_done")
    asm.words(0x33F9, "song_ticks", "ticks_left", 0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("tick_done")
    asm.words(*RESTORE, RTS)


def _add_start(asm: Assembler) -> None:
    """Add what starts the song at a2, as Ultima IV does after loading its score."""
    asm.label("start_song")
    asm.words(0x41F9, _place(STATE), 0x7000 | STATE_SIZE // 4 - 1)
    asm.words(0x4298, 0x51C8, 0xFFFC)
    asm.words(0x23D2, _place(SCORE))
    asm.words(0x206A, 4, 0x43F9, _place(WAVES), 0x7000 | OCTAVES - 1)
    asm.words(0x22D8, 0x51C8, 0xFFFC)
    asm.words(0x47F9, "scratch", 0x96FC, PLAYER_ADDRESS)  # a3: the game's variables
    asm.words(0x2F0A, JSR, _place(ULTIMA4.start), 0x245F)
    asm.words(0x23EA, 8, _place(SPEEDS))
    asm.words(0x4239, _place(COUNTDOWN), 0x13FC, 0x14, _place(FLAGS))  # no delay, on
    asm.words(0x102A, 13, 0x13C0, _place(SONG_NOW), 0x13C0, _place(SONG_AFTER), RTS)


def _add_start_3(asm: Assembler) -> None:
    """Add what starts the song at a2 in Ultima III."""
    asm.label("start_song")
    asm.words(0x41F9, "first_state", 0x43F9, _place(STATE_3.start))
    asm.words(0x7000 | len(STATE_3) // 4 - 1, 0x22D8, 0x51C8, 0xFFFC)
    asm.words(0x2F0A, JSR, _place(RESET_CHIP), JSR, _place(ULTIMA3.start), 0x245F)
    asm.words(0x13FC, 0x83, _place(FLAGS_3))  # ready, and both kinds of sound on
    asm.words(0x102A, 13, 0x13C0, _place(SONG_NOW_3), 0x13C0, _place(SONG_AFTER_3))
    asm.words(RTS)


# What the module refers to
ENTRIES = {
    *(ULTIMA4.start, ULTIMA4.tick, STATE, SCORE, COUNTDOWN, SPEEDS, FLAGS),
    *(SONG_NOW, SONG_AFTER, *SPEED_TABLES.values()),
    *(ULTIMA3.start, ULTIMA3.tick, RESET_CHIP, STATE_3.start, FLAGS_3),
    *(SONG_NOW_3, SONG_AFTER_3),
}


def main() -> None:
    if len(sys.argv) not in (3, 4):
        sys.exit(__doc__)
    source, target, *other = map(Path, sys.argv[1:])
    try:
        game, files = read_game(source)
        intact = None
        if other:
            extra, extra_files = read_game(other[0])
            if (game, extra) != (ULTIMA4, ULTIMA3):
                raise GameError("only Ultima IV takes the sound of Ultima III")
            intact = read_waves(extra_files)
        module = build_module(game, files, intact)
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    names = [song.name for song in game.songs]
    if intact:
        names += [f"{name}, intact sound" for name in names]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    places = {"program": game.program, "tick": game.tick}
    if intact:
        places["second_source"] = other[0].name
    write_info(target, source, game.key, names, **places)
    print(f"{target}: {len(module)} bytes, {len(names)} songs")


if __name__ == "__main__":
    main()
