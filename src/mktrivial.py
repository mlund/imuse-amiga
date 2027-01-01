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
"""Extract the tunes of the two Trivial Pursuit games as a custom module.

usage: mktrivial.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip of Trivial Pursuit (German or French) or of Trivial Pursuit - A
New Beginning (English). OUTFILE is a DeliTracker custom module. By convention its name
ends in .cus.

The tunes belong to the music questions and are stored among them. Both games have the
same scores, but each has a player of its own. The module runs the game's player.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import NamedTuple

from amigadisk import GameError, adf_tree, read_disks
from amigahunk import CHIP_MEMORY, Assembler, load_executable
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
    add_servers,
    add_setup,
    add_texts,
)
from gameinfo import write_info

RATE = 50  # both games call their player once a frame
STOP_LINES = 10  # screen lines for a channel to stop
ANY_PERIOD = 0x0400


class Release(NamedTuple):
    game: str  # its key in games.json
    program: str
    blocks: str  # the last letters of the files with questions
    victory: int  # the tune for the winner, in the program
    shift: int = 0  # of the first game's player


RELEASES = {  # by the CRC of the program and the questions
    0x049B7AD9: Release("trivial", " ", "12345678", 0xBF90),
    0x7CFFDB3E: Release("trivial", " ", "12345678", 0xBFE6, 0x56),
    0x9CEABE26: Release("trivial2", "g2", "abcdefghijklmnop", 0xC2F0),
}
TITLES = {
    "trivial": ("Trivial Pursuit", 1986),
    "trivial2": ("Trivial Pursuit - A New Beginning", 1988),
}

# A file with questions
COUNT = 0x1B0  # of questions in each category; the letters' code comes next
LETTERS = (COUNT + 1, COUNT + 0x3F)  # where to go for a 0 and for a 1
LEAF = 0x40  # marks that there is more to read
QUESTIONS = 0x22D
CATEGORIES = 6
WORDS, FIRST_WORD = 17, 0x2E  # common words, and the code of the first
CAPITAL = 0x3F
SIGNS = ":; ,\"'%-."
HAS_TUNE, BACKWARDS, HAS_PICTURE = 1, 2, 0x40
VOICE_END = b"\xff"
# A tune played backwards runs into what is before it, until the other voice ends
BEFORE = 64

# Places in the first game's program, which is loaded at its ORIGIN
ORIGIN = 0x400
PLAYER = range(0x5D50, 0x605C)
PITCH = range(0x8D36, 0x8D68)
START, TICK, CALL_PITCH = 0x5D50, 0x5E66, 0x5FC6
DURATIONS = range(0x605C, 0x606C)
TABLE = range(0x606C, 0x6098)  # pointers to the instruments
INSTRUMENTS, WAVES = range(0x6098, 0x6148), range(0x6148, 0x6168)
INSTRUMENT_SIZE = 16
# One tune has an instrument just past the end of the table. The next game does have it,
# and the module adds it with a number that no tune uses.
NO_INSTRUMENT, ADDED_INSTRUMENT = 11, 12
ADDED_WAVE = 0x6160
ADDED_ENVELOPE = (0x1000, 0x3F00, 0x1000, 0x3000, 0, 0x0200)
LONG_ADDRESS = (0x41F9, 0x43F9, 0x4EF9)  # instructions with one
# The player keeps its variables at fixed addresses. These instructions find them from
# a4 instead, which it does not use otherwise.
VARIABLES = range(0x500, 0xC00)
FROM_A4 = {
    0x3038: 0x302C,
    0x31C0: 0x3940,
    0x31FC: 0x397C,
    0x21FC: 0x297C,
    0x4278: 0x426C,
    0x43F8: 0x43EC,
    0x4A78: 0x4A6C,
    0x4BF8: 0x4BEC,
    0xD1F8: 0xD1EC,
}
QUESTION_KIND, PLAYING = 0x50A, 0x72A
BUSY = (0xB9A, 0xBA0, 0xBB4, 0xBBA)  # not 0 while a voice sounds or has notes left

# Places in the second game's program
SECOND_PARTS = (
    range(0x9B8E, 0x9E50),  # start, tick and stop
    range(0xA8E2, 0xA994),  # note and volume
    range(0xE93A, 0xEA50),  # voices, instruments, lengths
    range(0xEB72, 0xEBEC),  # waves and periods
    range(0xF29A, 0xF29E),
    range(0x10F1E, 0x10F22),
)
SECOND_START, SECOND_TICK = 0x9B8E, 0x9C34
SONG, CHANNELS, CHANNELS_SIZE = 0xF29A, 0xE93A, 36
SECOND_BUSY = (0xEA4E, 0xE948, 0xE95A)
ENTRIES = {START, TICK, SECOND_START, SECOND_TICK, SONG, CHANNELS, *SECOND_BUSY}
# These go through the system's audio device, so the module has its own
TO_SYSTEM = {0x9EDC: "play_wave", 0x9F62: "change_wave"}


class Song(NamedTuple):
    title: str
    data: bytes
    start: int = 0  # of the tune in data
    backwards: bool = False


def read_game(source: Path) -> tuple[Release, bytes, list[Song]]:
    """Return the release, its program and the tunes."""
    files = {}
    for disk in read_disks(source):
        files.update(adf_tree(disk))
    for crc, release in RELEASES.items():
        names = [release.program, *(f"block.{x}" for x in release.blocks)]
        data = [files.get(name, b"") for name in names]
        if zlib.crc32(b"".join(data)) == crc:
            break
    else:
        raise GameError("not a supported release")
    program, *blocks = data
    image = program
    if release.game == "trivial2":
        image = bytes(load_executable(program, 0)[0])
    songs = [Song("For the winner", _tune(image, release.victory))]
    known = {songs[0][1:]}
    for block in blocks:
        for song in _read_questions(block):
            # Two questions may share a tune
            key = (_tune(song.data, song.start), song.backwards)
            if key not in known:
                known.add(key)
                songs.append(song)
    if release.game == "trivial":
        songs += [_mend(song) for song in songs if NO_INSTRUMENT in _voices(song)]
    return release, program, songs


def _voices(song: Song) -> tuple[int, int]:
    """Return the instruments."""
    return song.data[song.start] >> 4, song.data[song.start] & 15


def _mend(song: Song) -> Song:
    data = bytearray(song.data)
    first, second = (
        ADDED_INSTRUMENT if number == NO_INSTRUMENT else number
        for number in _voices(song)
    )
    data[song.start] = first << 4 | second
    return song._replace(title=f"{song.title} (corrected)", data=bytes(data))


def _tune(data: bytes, at: int) -> bytes:
    """Return the score of two voices, after two bytes of settings."""
    middle = data.index(VOICE_END, at + 2)
    return data[at : data.index(VOICE_END, middle + 1) + 1]


def _read_questions(block: bytes) -> Iterator[Song]:
    """Yield the tunes, each with the question and its answer for a title."""
    at, words = QUESTIONS, []
    for _ in range(WORDS):
        end = at
        while 0 < block[end] < 0x80:
            end += 1
        words.append(block[at : end + 1])
        at = end + 1
    for _ in range(CATEGORIES * block[COUNT]):
        size, here = block[at], at + 1
        if not size:
            size, here = 256 + block[here], here + 1
        kind, here = block[here], here + 1
        if kind & HAS_PICTURE:
            here += 1 + block[here]
        if kind & HAS_TUNE:
            tune = _tune(block, here)
            title = _read_text(block, here + len(tune), words)
            if kind & BACKWARDS:
                # The game plays it forwards once the answer is there
                data = block[here - BEFORE : here] + tune
                yield Song(f"{title} (backwards)", data, BEFORE, True)
            yield Song(title, tune)
        at += size


def _read_text(block: bytes, at: int, words: list[bytes]) -> str:
    """Return a question and its answer."""
    letters = _read_letters(block, at + 2)
    return " ".join(
        "".join(_spell([next(letters) for _ in range(length)], words)).strip() + end
        for length, end in zip(block[at : at + 2], "?.", strict=True)
    )


def _read_letters(block: bytes, at: int) -> Iterator[int]:
    """Decode letters that take fewer bits the more common they are."""
    bits = (byte >> bit & 1 for byte in block[at:] for bit in range(7, -1, -1))
    while True:
        place = 0x3D
        while (letter := block[LETTERS[next(bits)] + place]) & LEAF:
            place = letter & 0x3F
        yield letter


def _spell(codes: list[int], words: list[bytes], capital: bool = True) -> Iterator[str]:
    for code in codes:
        if code == CAPITAL:
            capital = True
        elif code >= FIRST_WORD:
            word = [letter & 0x7F for letter in words[code - FIRST_WORD]]
            yield from _spell(word, words, capital)
            yield " "
            capital = False
        else:
            letter = _letter(code)
            yield letter.upper() if capital else letter
            capital = False


def _letter(code: int) -> str:
    if code < 0x1B:
        return chr(code + 0x60) if code else " "
    return chr(code + 0x15) if code < 0x25 else SIGNS[code - 0x25]


def build_module(release: Release, program: bytes, songs: list[Song]) -> bytes:
    title, year = TITLES[release.game]
    asm = Assembler()
    add_header(asm, f"{title} (Amiga, {year}), custom module", len(songs))
    add_setup(asm, PAL_CLOCK // RATE)
    if release.game == "trivial":
        _add_first_player(asm, program, release.shift)
    else:
        _add_second_player(asm, program)
    _add_functions(asm)
    add_servers(asm, ["unused_server"] * 4)
    asm.label("unused_server")
    asm.words(RTS)
    add_texts(asm, title, title, "unknown")
    asm.label("active")
    asm.words(0)
    asm.label("songs")
    for number, song in enumerate(songs):
        asm.words(f"song {number}", 0, BACKWARDS if song.backwards else 0)
    for number, song in enumerate(songs):
        asm.blob(song.data[: song.start])
        asm.label(f"song {number}")
        asm.blob(song.data[song.start :])
    return asm.executable(CHIP_MEMORY)


def _add_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, JSR, "silence")
    asm.words(0x302D, 44, 0x5340, 0xE748)  # 8 * (dtg_SndNum - 1)
    asm.words(0x41F9, "songs", 0xD0C0, 0x2018, 0x2218, 0x2040)  # a0: song, d1: kind
    asm.words(JSR, "start", 0x33FC, 1, "active", *RESTORE, RTS)

    asm.label("end_sound")
    asm.words(*SAVE, 0x4279, "active", JSR, "silence", *RESTORE, RTS)

    asm.label("interrupt")
    asm.words(*SAVE, 0x4A79, "active")
    asm.branch(BEQ, "tick_done")
    asm.words(0x2F0D, JSR, "tick", 0x2A5F, 0x4A40)  # d0: 0 at the end
    asm.branch(BNE, "tick_done")
    asm.words(0x4279, "active", JSR, "silence", 0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("tick_done")
    asm.words(*RESTORE, RTS)

    asm.label("silence")
    asm.words(0x41F9, 0x00DF, 0xF000, 0x7000)
    asm.words(0x317C, 0x0780, 0x009A, 0x317C, 0x000F, 0x0096)  # no interrupts
    for volume in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, volume)
    asm.words(RTS)


def _add_first_player(asm: Assembler, program: bytes, shift: int) -> None:
    asm.label("start")
    asm.words(0x49F9, "variables")  # a4
    # The player starts the channels before it has a pitch, and UADE can't play period 0
    for period in (0xF0C6, 0xF0D6):
        asm.words(0x33FC, ANY_PERIOD, 0x00DF, period)
    asm.words(0x3941, QUESTION_KIND - VARIABLES.start, JSR, f"game {START}")
    asm.words(0x397C, 1, PLAYING - VARIABLES.start, RTS)
    asm.label("tick")
    asm.words(0x49F9, "variables", JSR, f"game {TICK}", 0x7000)
    for place in BUSY:
        asm.words(0x806C, place - VARIABLES.start)
    asm.words(RTS)
    asm.label("variables")
    asm.blob(bytes(len(VARIABLES)))

    image, pointers = bytearray(program[shift:]), {}
    for code in (PLAYER, PITCH):
        pointers |= _free_code(image, code, shift)
    # The second piece of code moves up to the first
    struct.pack_into(">H", image, CALL_PITCH + 2, PLAYER.stop - CALL_PITCH - 2)
    for at in (*TABLE[::4], *INSTRUMENTS[::INSTRUMENT_SIZE]):
        pointers[at] = _first_target(image, at, shift)
    _add_parts(asm, image, pointers, (PLAYER, PITCH, DURATIONS, TABLE))
    # What follows the table in the game: the first instrument, which starts with a wave
    asm.words(f"game {pointers[INSTRUMENTS.start]}", "added_instrument")
    _add_parts(asm, image, pointers, (INSTRUMENTS, WAVES))
    asm.label("added_instrument")
    asm.words(f"game {ADDED_WAVE}", *ADDED_ENVELOPE)


def _free_code(image: bytearray, code: range, shift: int) -> dict[int, int]:
    """Make code run anywhere. Return its pointers."""
    pointers, at = {}, code.start
    while at < code.stop:
        opcode = struct.unpack_from(">H", image, at)[0]
        if opcode in LONG_ADDRESS:
            pointers[at + 2] = _first_target(image, at + 2, shift)
            at += 4
        elif opcode in FROM_A4:
            struct.pack_into(">H", image, at, FROM_A4[opcode])
            # A constant comes before the address
            at += {0x31FC: 4, 0x21FC: 6}.get(opcode, 2)
            address = struct.unpack_from(">H", image, at)[0]
            struct.pack_into(">H", image, at, address - VARIABLES.start)
        at += 2
    return pointers


def _first_target(image: bytes, at: int, shift: int) -> int:
    return struct.unpack_from(">I", image, at)[0] - ORIGIN - shift


def _add_parts(
    asm: Assembler, image: bytes, pointers: dict[int, int], parts: Iterable[range]
) -> None:
    """Add parts of a program, with a label for each place that a pointer leads to."""
    targets = {*ENTRIES, *pointers.values()}
    for part in parts:
        at = part.start
        while at < part.stop:
            if at in targets:
                asm.label(f"game {at}")
            if at in pointers:
                asm.words(TO_SYSTEM.get(pointers[at], f"game {pointers[at]}"))
                at += 4
            else:
                asm.blob(image[at : at + 1])
                at += 1


def _add_second_player(asm: Assembler, program: bytes) -> None:
    image, pointers = load_executable(program, 0)
    _add_parts(asm, image, pointers, SECOND_PARTS)
    asm.label("start")
    asm.words(0x23C8, f"game {SONG}", 0x43F9, f"game {CHANNELS}")
    asm.words(*[0x4299] * (CHANNELS_SIZE // 4), JSR, f"game {SECOND_START}", RTS)
    asm.label("tick")
    asm.words(JSR, f"game {SECOND_TICK}", 0x7000)
    for place in SECOND_BUSY:
        asm.words(0x8079, f"game {place}")
    asm.words(RTS)

    # As C calls it: wave, voice, period, volume. The game has voice 2 on channel 3.
    asm.label("play_wave")
    asm.words(0x48E7, 0x3000, 0x7005, 0x906F, 16, 0x7201, 0xE169, 0xE948)
    asm.words(0x41F9, 0x00DF, 0xF0A0, 0xD0C0, 0x33C1, 0x00DF, 0xF096)
    asm.words(0x7400 | STOP_LINES - 1)
    asm.words(0x1639, 0x00DF, 0xF006, 0xB639, 0x00DF, 0xF006, 0x67F8, 0x51CA, 0xFFF0)
    asm.words(0x226F, 12, 0x2029, 2, 0x5C89, 0x2089, 0xE288, 0x3140, 4)
    asm.words(0x316F, 18, 6, 0x316F, 20, 8)
    asm.words(0x0041, 0x8000, 0x33C1, 0x00DF, 0xF096, 0x4CDF, 0x000C, RTS)
    # The system changes nothing on a voice without a note, which here has no period
    asm.label("change_wave")
    asm.words(0x4A6F, 6)
    asm.branch(BEQ, "not_changed")
    asm.words(0x7005, 0x906F, 4, 0xE948, 0x41F9, 0x00DF, 0xF0A0, 0xD0C0)
    asm.words(0x316F, 6, 6, 0x316F, 8, 8)
    asm.label("not_changed")
    asm.words(RTS)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        release, program, songs = read_game(source)
        module = build_module(release, program, songs)
    except (GameError, OSError, zipfile.BadZipFile) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    start = SECOND_START if release.game == "trivial2" else START + release.shift
    write_info(target, source, release.game, [x.title for x in songs], start=start)
    print(f"{target}: {len(module)} bytes, {len(songs)} songs")


if __name__ == "__main__":
    main()
