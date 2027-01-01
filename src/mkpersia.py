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
"""Build a DeliTracker custom module from Prince of Persia for the Amiga.

usage: mkpersia.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip: the British (1823), German (0082) or American (1407) release of
Prince of Persia, or the French Prince de Perse (2290). OUTFILE is a DeliTracker custom
module, played by the game's own code. By convention its name ends in .cus.

The songs are MIDI files. The game plays them with waveforms of six words that it makes
from random numbers, always the same ones, and changes while they sound.

The licence above covers this script, not the music.
"""

import functools
import operator
import struct
import sys
import zipfile
import zlib
from bisect import bisect
from itertools import pairwise
from pathlib import Path
from typing import NamedTuple

from amigadisk import GameError, ipf_blocks, read_images, u32
from amigahunk import CHIP_MEMORY, Assembler
from custom import (
    BEQ,
    BNE,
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

# A track is one block: a mark, a checksum, the track's number and the data
TRACK_BYTES = 6144
CHECKSUM, NUMBER, DATA = 1, 5, 9
SPREAD = [int(f"{b:b}", 4) for b in range(256)]  # a gap after every bit

LOADER_TRACKS, LOADER = range(1, 2), 0x7E800  # and where they load
PROGRAM_TRACKS, PROGRAM = range(2, 49), 0x1000
EXTRA_TRACKS, EXTRA = range(49, 84), 0xC00000
PACKED = 2
WINDOW = 0x400
MIDI = 2  # a kind of sound; the others are samples


class Block(NamedTuple):
    """A part of the program, with its place in the British release."""

    start: int
    size: int
    pointers: int = 0


BLOCKS = {
    "tables": Block(0x5C5A, 0x546),
    "messages": Block(0x7BC8, 0xF6),
    "playing": Block(0x8106, 0x58, pointers=2),
    "midi": Block(0x84FE, 0xDA6, pointers=86),
    "chip": Block(0x1A3E6, 0x108E, pointers=202),
    "random": Block(0x1B928, 0x9C, pointers=5),
    "maths": Block(0x1ED00, 0x962),
}
VARIABLES = {"song state": Block(0x46E62, 0x26C), "chip state": Block(0x49DBE, 0x68)}
OUTSIDE = {  # what the code calls in the rest of the program
    0x5410: "interrupts_off",
    0x541A: "interrupts_on",
    0x195B8: "never",  # error messages
    0x1A3D2: "never",  # a wait when the game stops a song
}
IS_PLAYING, START, MAKE_WAVES, CHANGE_WAVES = 0x8106, 0x84FE, 0x8B46, 0x8F94
TIMER_DONE, SAMPLE_DONE = 0x1A6AC, 0x1B1FE
MUSIC_ON, INSTRUMENTS = 0x46F42, 0x4708E  # variables


class Release(NamedTuple):
    moves: dict[int, int]  # how far all from an address on is from the British place
    groups: int = 0  # the same for the loader's list of sounds


RELEASES = {  # by CRC of the program
    0xA8FFE721: Release({0: 0}),
    0xEC625BF9: Release({0: 0, 0x7BC8: -4}),
    0xDAB915F5: Release({0: 0, 0x7BC8: -46, 0x195B8: -40}),
    0xFD97B1F3: Release(
        {0: 0, 0x7BC8: 4, 0x195B8: -50, 0x1ED00: -44, 0x46E62: -216}, groups=4
    ),
}
GROUPS = {0: 0x7FEA2, 50: 0x7FF42, 56: 0x7FF62}  # by the number of the first sound
SONGS = {  # by number in the game; the names are ours
    54: "title",
    55: "story 1",
    50: "story 2",
    53: "story 3",
    52: "story 4",
    25: "first level",
    37: "sword or victory",
    41: "end of a level",
    27: "the princess 1",
    35: "the princess 2",
    40: "the princess 3",
    29: "facing Jaffar",
    43: "victory over Jaffar",
    26: "rescue",
    56: "ending",
    36: "out of time",
    28: "death in a fight",
    24: "death",
    32: "death, by the shadow",
    30: "large potion",
    33: "small potion",
    39: "potion of lightness",
}
SONGS_CRC = 0x5CE131EF
# These don't choose all their instruments, and get those of the tune before
LEFT_OVER = {37: (5, 4, 2, 2), 43: (2, 7, 2, 11)}  # from 25 and 29
CHANNELS = 16

FRAME = 313 * 227 // 5  # a PAL picture, in the timer's units
TIMER_VECTOR = 0x78
CHIP = {  # the game's timer, and the same one in the chip that UADE leaves free
    0xBFE601: 0xBFD600,
    0xBFE701: 0xBFD700,
}


def read_game(source: Path) -> tuple[Release, bytes, dict[int, bytes]]:
    """Return the release, its program in memory and the songs."""
    tracks = dict(ipf_blocks(next(read_images(source))))

    def read(numbers: range) -> bytes:
        return b"".join(_read_track(tracks[n], n) for n in numbers)

    program = read(PROGRAM_TRACKS)
    release = RELEASES.get(zlib.crc32(program))
    if not release:
        raise GameError("not a supported release")
    memory = {
        LOADER: read(LOADER_TRACKS),
        PROGRAM: program,
        EXTRA: read(EXTRA_TRACKS),
    }
    sounds = {}
    for first, group in GROUPS.items():
        data = _read_group(memory, group + release.groups)
        for number in SONGS:
            if first <= number < first + u32(data, 0) // 2:
                sounds[number] = _read_midi(data, number - first)
    songs = {number: sounds[number] for number in SONGS}
    if zlib.crc32(b"".join(songs.values())) != SONGS_CRC:
        raise GameError("the songs differ from the supported releases")
    return release, bytes(PROGRAM) + program, songs


def _read_track(block: bytes, number: int) -> bytes:
    words = struct.unpack(f">{(DATA - NUMBER + TRACK_BYTES) // 2}H", block[NUMBER:])
    if (
        functools.reduce(operator.xor, words) != u32(block, CHECKSUM)
        or u32(join_halves(block, NUMBER, 4), 0) != number
    ):
        raise GameError(f"damaged track {number}")
    return join_halves(block, DATA, TRACK_BYTES)


def join_halves(block: bytes, at: int, size: int) -> bytes:
    """Return data whose odd bits are stored before its even bits."""
    middle, end = at + size // 2, at + size
    pairs = zip(block[at:middle], block[middle:end], strict=True)
    return b"".join(
        (SPREAD[odd] << 1 | SPREAD[even]).to_bytes(2, "big") for odd, even in pairs
    )


def _read_group(memory: dict[int, bytes], at: int) -> bytes:
    """Return a group of sounds: a list of where they are, and then the sounds."""
    at -= LOADER
    packing, place, _, packed_size, size = struct.unpack_from(">5I", memory[LOADER], at)
    base = max(start for start in memory if start <= place)
    data = memory[base][place - base :][:packed_size]
    return unpack(data, size) if packing == PACKED else data


def unpack(data: bytes, size: int) -> bytes:
    """Undo the packing: new bytes, or a copy from up to 1 KB back."""
    out, at = bytearray(), 0
    while len(out) < size:
        if data[at] & 0x80:
            code = int.from_bytes(data[at : at + 2], "big")
            start = len(out) - WINDOW + code % WINDOW
            for i in range(start, start + (code >> 10 & 31) + 3):
                out.append(out[i])
            at += 2
        else:
            end = at + data[at] + 2
            out += data[at + 1 : end]
            at = end
    return bytes(out)


def _read_midi(data: bytes, index: int) -> bytes:
    at = u32(data, 4 * index) * 2 + 2
    kind, tag, _, _, tracks = struct.unpack_from(">I4sIHH", data, at)
    if kind != MIDI or tag != b"MThd":
        raise GameError("a song is not where it should be")
    start = end = at + 4
    for _ in range(1 + tracks):
        end += 8 + u32(data, end + 4)
    return data[start:end]


def build_module(release: Release, memory: bytes, songs: dict[int, bytes]) -> bytes:
    asm = Assembler()
    add_header(asm, "Prince of Persia (Amiga, 1991), custom module", len(songs))
    add_setup(asm, FRAME - 1)
    _add_functions(asm)
    add_servers(asm, [_at(SAMPLE_DONE)] * 4)
    add_texts(asm, "Prince of Persia", "Prince of Persia", "Tom Rettig")
    _add_program(asm, release, memory)
    asm.align(2)
    asm.label("songs")
    for number in songs:
        asm.words(f"song {number}", f"instruments {number}")
    for number, midi in songs.items():
        asm.label(f"instruments {number}")
        asm.blob(bytes(LEFT_OVER.get(number, ())).ljust(CHANNELS, b"\0"))
        asm.label(f"song {number}")
        asm.blob(midi)
        asm.align(2)
    return asm.executable(CHIP_MEMORY)


def _at(address: int) -> str:
    return f"game {address:x}"


def _add_program(asm: Assembler, release: Release, memory: bytes) -> None:
    """Add parts of the program. Labels are for places in the British release."""
    starts = [*release.moves]
    moves = [*release.moves.values()]

    def place(address: int) -> int:
        return address + moves[bisect(starts, address) - 1]

    everything = BLOCKS | VARIABLES
    british = {
        place(at): at
        for block in everything.values()
        for at in range(block.start, block.start + block.size)
    }
    labels = {place(at): name for at, name in OUTSIDE.items()}
    targets = {IS_PLAYING, START, MAKE_WAVES, CHANGE_WAVES, TIMER_DONE, SAMPLE_DONE}
    targets |= {MUSIC_ON, INSTRUMENTS, *(block.start for block in VARIABLES.values())}
    names, parts = {}, {block: bytes(block.size) for block in VARIABLES.values()}
    for name, block in BLOCKS.items():
        data = bytearray(memory[place(block.start) :][: block.size])
        found = 0
        for at in range(block.start, block.start + block.size - 2, 2):
            to = u32(data, at - block.start)
            if to in labels and block.pointers:
                names[at] = labels[to]
            elif to in british and block.pointers:
                names[at] = _at(british[to])
                targets.add(british[to])
                found += 1
            elif other := CHIP.get(to):
                struct.pack_into(">I", data, at - block.start, other)
        if found != block.pointers:
            raise GameError(f"{found} addresses in {name}, not {block.pointers}")
        parts[block] = bytes(data)
    for block, data in parts.items():
        _add_block(asm, block, data, names, targets)


def _add_block(
    asm: Assembler, block: Block, data: bytes, names: dict[int, str], targets: set[int]
) -> None:
    """Add a part with labels at targets, and addresses for names."""
    asm.align(4, block.start % 4)
    cuts = {at - block.start for at in {*targets, *names, *(at + 4 for at in names)}}
    cuts = sorted({0, block.size} | {cut for cut in cuts if 0 < cut < block.size})
    for start, stop in pairwise(cuts):
        at = block.start + start
        if at in targets:
            asm.label(_at(at))
        if at in names:
            asm.words(names[at])
        else:
            asm.blob(data[start:stop])


def _add_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals, and the timer."""
    asm.label("init_sound")
    asm.words(*SAVE)
    for block in VARIABLES.values():
        asm.words(0x41F9, _at(block.start), 0x303C, block.size // 2 - 1)
        asm.words(0x4258, 0x51C8, 0xFFFC)
    asm.words(0x302D, 44, 0x5340, 0xE748)  # 8 * (dtg_SndNum - 1)
    asm.words(0x41F9, "songs", 0x41F0, 0x0000, 0x23D8, "song", 0x2050)
    asm.words(0x43F9, _at(INSTRUMENTS), 0x7000 | CHANNELS - 1)
    asm.words(0x7200, 0x1218, 0x22C1, 0x51C8, 0xFFF8)
    asm.words(0x52B9, _at(MUSIC_ON), 0x42B9, "started", JSR, _at(MAKE_WAVES))
    asm.words(0x23F8, TIMER_VECTOR, "old_vector", 0x21FC, "timer", TIMER_VECTOR)
    asm.words(0x13FC, 0x0008, 0x00BF, 0xDF00)  # the timer runs once each time
    asm.words(0x13FC, 0x0082, 0x00BF, 0xDD00, 0x33FC, 0xA000, 0x00DF, 0xF09A)
    asm.words(*RESTORE, RTS)

    asm.label("end_sound")
    asm.words(0x13FC, 0x0002, 0x00BF, 0xDD00, 0x13FC, 0x0000, 0x00BF, 0xDF00)
    asm.words(0x21F9, "old_vector", TIMER_VECTOR)
    asm.words(0x33FC, 0x0780, 0x00DF, 0xF09A, 0x33FC, 0x000F, 0x00DF, 0xF096)
    for volume in (0xF0A8, 0xF0B8, 0xF0C8, 0xF0D8):
        asm.words(0x4279, 0x00DF, volume)
    asm.label("never")
    asm.words(RTS)

    # For each picture. The timer's interrupt can't come in between, as in the game.
    asm.label("interrupt")
    asm.words(*SAVE, 0x40E7, 0x007C, 0x0700, 0x4A79, "started")
    asm.branch(BNE, "playing")
    asm.words(0x5279, "started", 0x2F39, "song", JSR, _at(START), 0x588F)
    asm.branch(BRA, "done")
    asm.label("playing")
    asm.words(JSR, _at(CHANGE_WAVES), 0x4A79, "ended")
    asm.branch(BNE, "done")
    asm.words(JSR, _at(IS_PLAYING), 0x4A80)
    asm.branch(BNE, "done")
    asm.words(0x5279, "ended", 0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("done")
    asm.words(0x46DF, *RESTORE, RTS)

    asm.label("timer")
    asm.words(0x48E7, 0xE0C0, 0x1439, 0x00BF, 0xDD00, 0x33FC, 0x2000, 0x00DF, 0xF09C)
    asm.words(0x0802, 1)
    asm.branch(BEQ, "other_reason")
    asm.words(JSR, _at(TIMER_DONE))
    asm.label("other_reason")
    asm.words(0x4CDF, 0x0307, 0x4E73)

    asm.label("interrupts_off")  # the game keeps the status at a fixed address
    asm.words(0x40F9, "status", 0x007C, 0x0700, RTS)
    asm.label("interrupts_on")
    asm.words(0x46F9, "status", RTS)

    for name in ("song", "old_vector"):
        asm.label(name)
        asm.words(0, 0)
    for name in ("started", "ended", "status"):
        asm.label(name)
        asm.words(0)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        release, memory, songs = read_game(source)
        module = build_module(release, memory, songs)
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(
        target,
        source,
        "princeofpersia",
        [f"{name} ({number})" for number, name in SONGS.items()],
        start=START,
        tick=CHANGE_WAVES,
        timer=TIMER_DONE,
        samples=SAMPLE_DONE,
    )
    print(f"{target}: {len(module)} bytes, {len(songs)} songs")


if __name__ == "__main__":
    main()
