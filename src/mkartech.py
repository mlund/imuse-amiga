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
"""Build DeliTracker custom modules with the music of three games for the Amiga: Blue
Angels, Das Boot and Power Boat USA.

usage: mkartech.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (1467, 1996 or 1852). OUTFILE is a DeliTracker custom module,
played by the game's own code. By convention its name ends in .cus.

The games share a player for MIDI files, but each has its own version. A note is not
as loud in all of them, and may be moved to another octave.

The games get the length of a score wrong if its last byte is above 127: they stop 256
bytes early. Each song cut short so is there again in full, after those of the game.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from pathlib import Path
from typing import NamedTuple

from amigadisk import GameError, adf_tree, read_disks, u32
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

TIMER = PAL_CLOCK // 360  # the score's ticks; the games ignore its tempo
DRIVER_TICKS = 6  # between two calls of what fades the notes

NEAR_CALLS, RTE = (0x4EBA, 0x6100), 0x4E73
CHANNELS = 4
SILENCE = 32  # bytes
SAMPLE_HEADER = 16
FIRST_TUNE = 0x5000
TRACK, TRACK_SIZE, EVENTS = 14, 18, 22  # in a score
THE_END = 2


class Variables(NamedTuple):
    """Where the program keeps the state of a song. All of it is in this order."""

    instruments: int
    channels: int  # the instrument of each
    score_end: int
    state: int
    score_place: int
    fading: int  # a byte for each channel
    stop: int


class Game(NamedTuple):
    key: str
    title: str
    author: str
    year: int
    program: str
    archives: tuple[str, ...]
    contents: int  # CRC of the program and these
    tunes: dict[int, str]  # as the scores call themselves
    a4: int
    play: int  # called for each tick
    drive: int  # fades the notes
    interrupt: int
    code: tuple[range, ...]  # all that these need
    pitches: range  # with a pointer to the sound chip
    silence: int
    variables: Variables


GAMES = (
    Game(
        key="blueangels",
        title="Blue Angels",
        author="unknown",
        year=1989,
        program="ba",
        archives=("ba.dat",),
        contents=0xA635EDE5,
        tunes={0: "merged orchestra", 1: "more melodic bolero!"},
        a4=0x1C6C0,
        play=0xF066,
        drive=0x105BE,
        interrupt=0x10726,
        code=(
            range(0xEC90, 0xECCC),
            range(0xF066, 0xF29C),
            range(0x10074, 0x106E4),
            range(0x10716, 0x1080E),
        ),
        pitches=range(0x162B0, 0x162FC),
        silence=0x215FC,
        variables=Variables(
            0x20D96, 0x20DEE, 0x20DFE, 0x20E06, 0x20E2A, 0x20FC4, 0x20FCC
        ),
    ),
    Game(
        key="powerboat",
        title="Power Boat USA",
        author="unknown",
        year=1990,
        program="pbopen",
        archives=("powerboat.dat",),
        contents=0xBE508467,
        tunes={0: "more melodic bolero!"},
        a4=0x14EAC,
        play=0x7C50,
        drive=0xA932,
        interrupt=0xAAEE,
        code=(
            range(0x77C8, 0x7804),
            range(0x7C50, 0x7E86),
            range(0xA3E8, 0xAA58),
            range(0xAADE, 0xABD6),
        ),
        pitches=range(0xD9A8, 0xD9F4),
        silence=0xCE6C,
        variables=Variables(
            0x1866E, 0x186C6, 0x186D6, 0x186DE, 0x18702, 0x18DE0, 0x18DE8
        ),
    ),
    Game(
        key="dasboot",
        title="Das Boot",
        author="Paul Butler",
        year=1991,
        program="sub",
        archives=("dasboot-1.dat", "dasboot-2.dat"),
        contents=0x820E9604,
        tunes={0: "fanfare"},
        a4=0x27174,
        play=0x1266,
        drive=0x18D2E,
        interrupt=0x18672,
        code=(
            range(0xECE, 0xF1A),
            range(0x1266, 0x1490),
            range(0x14B0, 0x14BC),
            range(0x18662, 0x1875A),
            range(0x18878, 0x18E54),
            range(0x1EAB0, 0x1EB94),
            range(0x1EC38, 0x1EC42),
        ),
        pitches=range(0x244EC, 0x24538),
        silence=0x1F108,
        variables=Variables(
            0x28DC6, 0x28F2E, 0x28F3E, 0x28F46, 0x28F6A, 0x2A77C, 0x2A784
        ),
    ),
)


def read_game(source: Path) -> tuple[Game, bytes, dict[int, bytes]]:
    """Return the game, its program, and by number what is in its archives."""
    files = {name: data for disk in read_disks(source) for name, data in adf_tree(disk)}
    for game in GAMES:
        names = (game.program, *game.archives)
        contents = b"".join(files.get(name, b"") for name in names)
        if zlib.crc32(contents) == game.contents:
            archives = [files[name] for name in game.archives]
            read = read_archives if len(archives) > 1 else read_archive
            return game, files[game.program], read(*archives)
    raise GameError("not a supported release")


def read_archive(data: bytes) -> dict[int, bytes]:
    entries = struct.iter_unpack(">HIIH", data[1 : 1 + 12 * data[0]])
    return {number: data[at : at + size] for number, at, size, _ in entries}


def read_archives(*archives: bytes) -> dict[int, bytes]:
    """Read those of Das Boot, where the first lists what is in both."""
    found = {}
    for i in range(u32(archives[0], 0x48)):
        number, at, size, full_size, _, disk = struct.unpack_from(
            ">HIIIBB", archives[0], 0x4C + 16 * i
        )
        if size == full_size:  # the pictures are packed
            found[number] = archives[disk - 1][at : at + size]
    return found


class Tune(NamedTuple):
    title: str
    score: bytes
    end: int  # of what is played of the score
    channels: bytes
    samples: tuple[int, ...]  # by instrument


def read_tunes(game: Game, resources: dict[int, bytes]) -> list[Tune]:
    """Return the tunes as the game plays them, then in full those that it cuts."""
    tunes, in_full = [], []
    for number, title in game.tunes.items():
        tune = resources[FIRST_TUNE + number]
        score_number, channels, sounds = struct.unpack_from(">H16sH", tune)
        (count,) = struct.unpack_from(">H", resources[sounds])
        samples = struct.unpack_from(f">{count}H", resources[sounds], 2)
        score = resources[score_number]
        # The first wait is zero, which the module takes for granted
        if score[TRACK:TRACK_SIZE] != b"MTrk" or score[EVENTS]:
            raise GameError("not a supported release")
        # The game adds up the bytes as numbers with a sign
        *_, high, low = struct.unpack_from(">4b", score, TRACK_SIZE)
        end = EVENTS + (high << 8) + low
        tunes.append(Tune(title, score, end, channels, samples))
        if end < len(score):
            full = Tune(f"{title} (in full)", score, len(score), channels, samples)
            in_full.append(full)
    return tunes + in_full


def build_module(
    game: Game, program: bytes, resources: dict[int, bytes], tunes: list[Tune]
) -> bytes:
    asm = Assembler()
    version = f"{game.title} (Amiga, {game.year}), custom module"
    add_header(asm, version, len(tunes))
    add_setup(asm, TIMER)
    _add_player_functions(asm, game, len(tunes))
    add_servers(asm, [_at(game.interrupt)] * CHANNELS)
    add_texts(asm, game.title, game.title, game.author)
    _add_program(asm, game, program)

    for song, tune in enumerate(tunes):
        asm.align(2)
        asm.label(f"state {song}")
        _add_state(asm, game.variables, song, tune, resources)
        asm.blob(tune.score[: EVENTS + 1])
        asm.label(f"first event {song}")
        asm.blob(tune.score[EVENTS + 1 : tune.end])
        asm.label(f"score end {song}")
        asm.blob(tune.score[tune.end :])
        # The player reads one event past the end. In the game that is whatever the
        # memory holds; here it does nothing.
        asm.blob(bytes(8))
    for number in sorted({number for tune in tunes for number in tune.samples}):
        asm.align(2)
        asm.label(f"sample {number}")
        asm.blob(resources[number][SAMPLE_HEADER:])
    return asm.executable(CHIP_MEMORY)


def _at(address: int) -> str:
    return f"game {address:x}"


def _add_program(asm: Assembler, game: Game, program: bytes) -> None:
    """Add the player, and the data that it reaches from a4."""
    image, pointers = load_executable(program, 0)
    blank = range(game.pitches.stop, game.variables.stop)
    image[blank.start : blank.stop] = bytes(len(blank))  # for the rest of the game
    _link_code(image, game.code)
    end = next(part.stop for part in game.code if game.interrupt in part) - 2
    if image[end : end + 2] == RTE.to_bytes(2, "big"):
        # The game replaces the system's interrupt; here the system calls this one
        image[end : end + 2] = RTS.to_bytes(2, "big")

    used = {at: to for at, to in pointers.items() if any(at in p for p in game.code)}
    labels = {game.play, game.drive, game.interrupt, game.a4, *game.variables}
    labels |= set(used.values())
    data = range(game.pitches.start, game.variables.stop)
    for part in (*game.code, data, range(game.silence, game.silence + SILENCE)):
        at = part.start
        for place in sorted(x for x in labels | used.keys() if x in part):
            asm.blob(image[at:place])
            at = place
            if place in labels:
                asm.label(_at(place))
            if place in used:
                asm.words(_at(used[place]))
                at += 4
        asm.blob(image[at : part.stop])


def _link_code(image: bytearray, parts: tuple[range, ...]) -> None:
    """Correct the calls from part to part, as what was between them is left out."""
    shifts, size = {}, 0
    for part in parts:
        shifts[part] = size - part.start
        size += len(part)
    for part in parts:
        for at in range(part.start, part.stop - 2, 2):
            opcode, distance = struct.unpack_from(">Hh", image, at)
            target = at + 2 + distance
            if opcode in NEAR_CALLS and target not in part:
                (other,) = (other for other in parts if target in other)
                distance += shifts[other] - shifts[part]
                struct.pack_into(">h", image, at + 2, distance)


def _add_state(
    asm: Assembler,
    places: Variables,
    song: int,
    tune: Tune,
    resources: dict[int, bytes],
) -> None:
    """Add the variables as the game has them when it starts a tune."""
    state = bytearray(places.stop - places.instruments)
    pointers = {
        places.score_end: f"score end {song}",
        places.score_place: f"first event {song}",
    }
    for i, number in enumerate(tune.samples):
        header = resources[number][:SAMPLE_HEADER]
        state[i * SAMPLE_HEADER : (i + 1) * SAMPLE_HEADER] = header
        (loop_size,) = struct.unpack_from(">H", header, 2)
        struct.pack_into(">H", state, i * SAMPLE_HEADER + 2, loop_size // 2)
        pointers[places.instruments + i * SAMPLE_HEADER + 10] = f"sample {number}"
    channels = places.channels - places.instruments
    state[channels : channels + len(tune.channels)] = tune.channels
    at = 0
    for place, name in sorted(pointers.items()):
        asm.blob(state[at : place - places.instruments])
        asm.words(name)
        at = place - places.instruments + 4
    asm.blob(state[at:])


def _add_player_functions(asm: Assembler, game: Game, songs: int) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    places = game.variables
    asm.label("init_sound")
    asm.words(*SAVE, JSR, "silence")
    asm.words(0x302D, 44, 0x5340, 0xE548)  # 4 * (dtg_SndNum - 1)
    asm.words(0x41F9, "states", 0x2070, 0x0000, 0x43F9, _at(places.instruments))
    asm.words(0x303C, (places.stop - places.instruments) // 2 - 1)
    asm.words(0x32D8, 0x51C8, 0xFFFC)  # copy, as the player changes it
    asm.words(0x33FC, DRIVER_TICKS, "wait", *RESTORE, RTS)
    asm.label("states")
    asm.words(*(f"state {song}" for song in range(songs)))
    asm.label("wait")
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
    # In the game no sound interrupt comes between, as its timer has a higher level
    asm.words(0x40E7, 0x007C, 0x0600)  # move sr,-(sp); ori #$600,sr
    asm.words(*SAVE, 0x49F9, _at(game.a4))
    asm.words(0x5379, "wait")
    asm.branch(BNE, "play")
    asm.words(0x33FC, DRIVER_TICKS, "wait", JSR, _at(game.drive))
    asm.label("play")
    asm.words(JSR, _at(game.play))
    asm.words(0x0C79, THE_END, _at(places.state))
    asm.branch(BNE, "tick_done")
    asm.words(0x4AB9, _at(places.fading))
    asm.branch(BNE, "tick_done")
    asm.words(0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("tick_done")
    asm.words(*RESTORE, 0x46DF, RTS)  # move (sp)+,sr


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        game, program, resources = read_game(source)
        tunes = read_tunes(game, resources)
        module = build_module(game, program, resources, tunes)
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(
        target,
        source,
        game.key,
        [tune.title for tune in tunes],
        program=game.program,
        code=game.code,
        tick=game.play,
        fade=game.drive,
        audio_interrupt=game.interrupt,
        data_register_a4=game.a4,
    )
    print(f"{target}: {len(module)} bytes, {len(tunes)} songs")


if __name__ == "__main__":
    main()
