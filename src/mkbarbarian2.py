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
"""Build a DeliTracker custom module with the music of Barbarian II, or Axe of Rage.

usage: mkbarbarian2.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip: 2264, or 1828 and 1829 from compilations, or 2018, which is
Axe of Rage. OUTFILE is a DeliTracker custom module. By convention its name ends in
.cus.

This is the game by Palace; Psygnosis made another Barbarian II. Each level loads
samples over those of the one before, so the module has those of each song at a place of
their own. It has the game's player, changed to run at any address.

That player doesn't always wait for the sound chip to end one note before it starts the
next. Now and then the chip then plays on, and which notes that hits is up to chance.
1828 has a later version, where it's rare. Here it waits, so that every note starts.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from pathlib import Path
from typing import NamedTuple

from amigadisk import GameError, adf_tree, read_disks, u32
from amigahunk import CHIP_MEMORY, HUNK_HEADER, Assembler, load_executable
from custom import (
    BEQ,
    BNE,
    BRA,
    CALL_A0,
    JSR,
    PAL_CLOCK,
    RESTORE,
    RTS,
    SAVE,
    add_header,
    add_parts,
    add_servers,
    add_setup,
    add_texts,
    find_addresses,
)
from gameinfo import write_info

PROGRAM, LOAD = "main.bin", 0x400

# Places in the program: in all but 1828, which has a later version of the player
CODE, TABLES = range(0x408, 0x149C), range(0x14D6, 0x37C8)
PLAY, RESET, SAMPLE_STARTED, TICK = 0x408, 0x448, 0x4B2, 0x516
CHANNELS = (0xCF2, 0xD84, 0xE16, 0xEA8)
JUMPS = range(0x9A2, 0x9FA, 4)
STACKS = (0xFBA, 0x103A, 0x10BA, 0x113A)  # the last is also a flag, just above
SONG_TABLE, TRACKS, INSTRUMENTS, SILENCE = (
    0x14D6,
    range(0x2B80, 0x2F80, 4),
    0x2F80,
    0x3728,
)
VIBRATOS, ENVELOPES = 0x16DA, 0x1870
INSTRUMENT_BYTES = 14
SET_SHORT_PERIOD = 0x986  # the last step of silencing a channel, before a note
BPL = 0x6A00
SILENCER = 0  # stands for our replacement, as no place in the program is 0
IN_TABLES = (SONG_TABLE, VIBRATOS, ENVELOPES, TRACKS.start, INSTRUMENTS, SILENCE)


class _Version(NamedTuple):
    """How far its parts are from the places above, and their checksum."""

    checksum: int
    entries: int = 0
    code: int = 0
    tables: int = 0


VERSIONS = (
    _Version(0xDEFF36DB),
    _Version(0x6A41A34F, 0x32604, 0x3263A, -0x10C4),
)


class _Bank(NamedTuple):
    load: int
    contents: int


BANKS = {
    "front6": _Bank(0x37C8, 0xDFF98311),
    "alevels": _Bank(0x977E, 0x795EA0B7),
    "123lev": _Bank(0x10DEC, 0x435805D7),
    "level1stuff": _Bank(0x176BE, 0x4E97C663),
    "level2stuff": _Bank(0x176BE, 0x968D9073),
    "level3stuff": _Bank(0x15B96, 0x0828997F),
    "level4stuff": _Bank(0x10DEC, 0xE5E9C44D),
}


class _Song(NamedTuple):
    number: int
    ticks: int  # until the longest of its channels ends, or starts again
    instruments: dict[str, tuple[int, ...]]  # by bank
    rest: int = 0  # ticks without a note, to leave out at the start


SONGS = {
    "title": _Song(
        126, 1503, {"front6": (95, 96, 97, 116, 117, 118, 134, 135, 136, 137, 139)}, 45
    ),
    "level 1": _Song(82, 7389, {"level1stuff": (13,)}),
    "level 2": _Song(100, 6207, {"level2stuff": (60,)}),
    "level 3": _Song(
        124,
        5499,
        {
            "123lev": (17, 39, 44),
            "alevels": (38, 40),
            "level3stuff": (103, 108, 113),
        },
    ),
    "level 4": _Song(117, 1095, {"level4stuff": (93, 125)}),
    "character selection": _Song(127, 397, {"front6": (9, 10, 11)}),
}
BANK_STEP = 0x100000  # keeps samples apart that the game loads to the same place

# The release on one disk has its files packed
RUNS_STUB, RUNS, RUN_MARK = b"\x41\xfa\x00\x12\x43\xf8\x01\x00", 0x44, 0xF5


def build_module(files: dict[str, bytes]) -> bytes:
    program = _read_program(files[PROGRAM])
    version = _find_version(program)
    asm = Assembler()
    add_header(asm, "Barbarian II (Amiga, 1989), custom module", len(SONGS))
    add_setup(asm, PAL_CLOCK // 50)
    _add_player_functions(asm, version)
    add_servers(asm, [f"started_{channel}" for channel in range(4)])
    add_texts(
        asm, "Barbarian II", "Barbarian II - The Dungeon of Drax", "Richard Joseph"
    )

    tables = bytearray(_part(program, TABLES, version.tables))
    samples, used = _place_samples(tables, files, version.tables)
    code = range(CODE.start + version.entries, CODE.stop + version.code)
    first = TABLES.start + version.tables
    player = bytearray(program[code.start : code.stop])
    addresses = _find_code_addresses(player, code, version)
    end_note = SET_SHORT_PERIOD + version.code
    struct.pack_into(">HI", player, end_note - code.start, JSR, SILENCER)
    addresses.add(end_note + 2)
    addresses |= {
        at + version.tables for at in TRACKS if u32(tables, at - TABLES.start)
    }
    addresses |= {at + version.tables for at in used}
    parts = {code.start: bytes(player), first: bytes(tables), **samples}
    add_parts(asm, parts, addresses, _labels(version))
    return asm.executable(CHIP_MEMORY)


def _part(program: bytes, part: range, shift: int) -> bytes:
    return program[part.start + shift : part.stop + shift]


def _read_program(data: bytes) -> bytes:
    """Return the memory from address 0 on."""
    if data.startswith(RUNS_STUB):
        return bytes(LOAD) + _unpack_runs(data[RUNS:])
    if data.startswith(HUNK_HEADER.to_bytes(4, "big")):
        return bytes(LOAD) + load_executable(data, LOAD)[0]
    raise GameError("not a supported release")


def _find_version(program: bytes) -> _Version:
    for version in VERSIONS:
        code = range(CODE.start + version.entries, CODE.stop + version.code)
        parts = program[code.start : code.stop] + _part(program, TABLES, version.tables)
        if zlib.crc32(parts) == version.checksum:
            return version
    raise GameError("not a supported release")


def _labels(version: _Version) -> list[int]:
    entries = (PLAY, RESET, SAMPLE_STARTED, TICK)
    return [
        *(at + version.entries for at in entries),
        *(at + version.code for at in CHANNELS),
    ]


def _find_code_addresses(code: bytes, place: range, version: _Version) -> set[int]:
    targets = {at + version.code for at in (*CHANNELS, *STACKS)}
    targets |= {at + version.tables for at in IN_TABLES}
    jumps = {at + version.code for at in JUMPS}
    return find_addresses(code, place.start, targets) | jumps


def _place_samples(
    tables: bytearray, files: dict[str, bytes], moved: int
) -> tuple[dict[int, bytes], set[int]]:
    """Return the samples by new place, and where instruments have addresses."""
    banks = {
        name: (number * BANK_STEP, bank, _read_bank(files[name], bank))
        for number, (name, bank) in enumerate(BANKS.items(), 1)
    }
    samples, used = {}, set()
    for song in SONGS.values():
        for name, instruments in song.instruments.items():
            shift, bank, data = banks[name]
            for number in instruments:
                at = INSTRUMENTS + INSTRUMENT_BYTES * number
                _, _, words, place = struct.unpack_from(
                    ">3HI", tables, at - TABLES.start
                )
                start = place - moved - bank.load
                if start < 0 or start + 2 * words > len(data):
                    raise GameError(f"{name} lacks sample {number}")
                sample = data[start : start + 2 * words]
                samples[place + shift] = sample
                struct.pack_into(">I", tables, at + 6 - TABLES.start, place + shift)
                used |= {at + 6, at + 10}  # the sample, and its pitches
    return samples, used


def _read_bank(data: bytes, bank: _Bank) -> bytes:
    if u32(data, 0) == len(data):
        data = _unpack(data)
    if zlib.crc32(data) != bank.contents:
        raise GameError("not a supported release")
    return data


def _unpack_runs(packed: bytes) -> bytes:
    out = bytearray()
    data = iter(packed)
    for byte in data:
        if byte == RUN_MARK and (more := next(data)):
            out += bytes([next(data)]) * (more + 1)
        else:
            out.append(byte)
    return bytes(out)


def _unpack(packed: bytes) -> bytes:
    """Unpack a relative of Pack-Ice 1, which reads the bits by the byte.

    Like that one it works from the end to the start.
    """
    size = u32(packed, len(packed) - 8)
    packed = packed[-4:] + packed[4:]  # the file starts with its length instead
    at = len(packed) - 10
    at -= packed[at] >> 7  # a byte to make the length even
    bits = 0

    def take() -> int:
        nonlocal at
        at -= 1
        return packed[at]

    def read(count: int) -> int:
        nonlocal bits
        value = 0
        for _ in range(count):
            bits <<= 1
            if not bits & 0xFF:  # the last one only marks the end of a byte
                bits = take() << 1 | 1
            value = value << 1 | bits >> 8 & 1
        return value

    def choose(table: tuple[tuple[int, int], ...]) -> int:
        """Read a one for each entry to skip, and then the number for the next."""
        skip = 0
        while skip < len(table) - 1 and read(1):
            skip += 1
        count, least = table[skip]
        return least + read(count)

    def count_literals() -> int:
        if not read(1):
            return 1
        for count, least in ((2, 2), (2, 5), (3, 8)):
            if (value := read(count)) != (1 << count) - 1:
                return least + value
        return 1 + read(10)

    bits = take()  # the first byte has its own mark
    out = bytearray()
    while len(out) < size:
        if read(1):
            out += bytes(take() for _ in range(count_literals()))
            if len(out) >= size:
                break
        length = choose(((0, 2), (0, 3), (1, 4), (2, 6), (10, 1)))
        back = choose(
            ((6, 0), (9, 64)) if length == 2 else ((8, 32), (5, 0), (12, 288))
        )
        for _ in range(length):
            out.append(out[-back - length])
    return bytes(out[::-1])


def _add_player_functions(asm: Assembler, version: _Version) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    play, reset, started, tick, *channels = (f"at_{at:x}" for at in _labels(version))

    asm.label("init_sound")
    asm.words(*SAVE, JSR, reset)
    asm.words(0x302D, 44, 0x5340, 0xC0FC, 6)  # (dtg_SndNum - 1) * 6
    asm.words(0x45F9, "songs", 0xD4C0)  # its entry in a2
    asm.words(0x7000, 0x301A, 0x2F00, JSR, play, 0x588F)  # its number, on the stack
    asm.words(0x361A, 0x33D2, "ticks_left")  # d3: the rest to skip
    asm.label("skip")
    asm.words(0x4A43)
    asm.branch(BEQ, "ready")
    asm.words(JSR, tick, 0x5343)
    asm.branch(BRA, "skip")
    asm.label("ready")
    asm.words(*RESTORE, RTS)

    asm.label("end_sound")
    asm.words(*SAVE, JSR, reset, *RESTORE, RTS)

    asm.label("interrupt")
    asm.words(*SAVE, JSR, tick, 0x5379, "ticks_left")
    asm.branch(BNE, "goes_on")
    asm.words(0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("goes_on")
    asm.words(*RESTORE, RTS)

    # The chip has read a sample's place and length, and can have those of what follows.
    for channel, state in enumerate(channels):
        asm.label(f"started_{channel}")
        asm.words(*SAVE, 0x41F9, 0x00DF, 0xF000, 0x43F9, state, JSR, started)
        asm.words(*RESTORE, RTS)

    # With its DMA off and the next word written by hand, the channel asks for another
    # when it gets to that word, and stops after it.
    asm.label(f"at_{SILENCER:x}")
    asm.words(0x317C, 0x7F, 6, 0x4268, 10)  # the period, and the word
    asm.words(0x48E7, 0xC000)  # d0-d1
    asm.label("still_busy")
    asm.words(0x302D, 0x1E, 0xC06C, 6)  # INTREQR, and the channel's bit
    asm.branch(BEQ, "still_busy")
    asm.words(0x7202)  # three lines of the screen, as the word lasts more than one
    asm.label("next_line")
    asm.words(0x102D, 6)
    asm.label("same_line")
    asm.words(0xB02D, 6)
    asm.branch(BEQ, "same_line")
    asm.words(0x5341)
    asm.branch(BPL, "next_line")
    asm.words(0x3B6C, 6, 0x9C, 0x4CDF, 3, RTS)

    asm.label("ticks_left")
    asm.words(0)
    asm.label("songs")
    for song in SONGS.values():
        asm.words(song.number, song.rest, song.ticks - song.rest)


def _read_files(source: Path) -> dict[str, bytes]:
    files = {name: data for disk in read_disks(source) for name, data in adf_tree(disk)}
    if missing := {PROGRAM, *BANKS} - files.keys():
        raise GameError(f"not a supported game: no {min(missing)}")
    return files


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        module = build_module(_read_files(source))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, source, "barbarian2", SONGS, play=PLAY, tick=TICK)
    print(f"{target}: {len(module)} bytes, {len(SONGS)} subsongs")


if __name__ == "__main__":
    main()
