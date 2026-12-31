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
"""Build a DeliTracker custom module with the music of EbonStar for the Amiga.

usage: mkebonstar.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (0915). OUTFILE is a DeliTracker custom module, played by the
game's own code. By convention its name ends in .cus.

The game has no fixed song. It has ten tracks, of which it starts with four, and then
it picks four at random about every 36 seconds, with random waveforms. The module does
the same with the game's random numbers. The game takes their seed from the clock; here
it is always the same, and so is the music.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks, u32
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

PROGRAM, SCORE, SOUNDS, WAVES = "es", "score", "soundeffects", "wavememory"
CONTENTS = 0x8940B9B4  # of the four files

# Where things are in the game's program
PLAYER = (0xCF28, 0xDB06)
ADD_TRACK, TICK, CHANNEL_INTERRUPT = 0xD7BA, 0xD284, 0xDA74
RANDOM = (0x64D4, 0x64E6)
RANDOM_CALLS = (0xD770, 0xD7DC)
# Calls of exec's Disable and Enable, not needed in our interrupt
DISABLE, ENABLE = bytes.fromhex("4eac81ee"), bytes.fromhex("4eac81fa")

# The game keeps its data around an address in a4. These are relative to that.
A4 = 0x16ACE
DATA = (-0x205C, 0x1D0C)
FREE_NOTES, WAVE_POINTER, END_TIME = -0x2054, -0x2048, -0x2040
TABLES = ((0x886, 0x8C4), (0xA26, 0xC3A))  # envelopes, tracks, lengths and pitches
TRACK_TABLE, SOUND_TABLE = 0xA26, 0xDDC  # entries of six bytes
VOLUMES = -0x2032  # of notes under way and of new ones
FLAGS, MUSIC_AND_SOUND_ON = 0xC43, 0x14
SEED, OUR_SEED = 0xC44, 3  # one with which all tracks are heard
CHANNELS, CHANNEL_BYTES = 0x1148, 0x5C
NOTES, NOTE_BYTES, NOTE_COUNT = 0x17F8, 0x34, 25

TRACK_COUNT, SOUND_COUNT, CHANNEL_COUNT = 10, 4, 4
FIRST_TRACKS = (0, 7, 2, 3)
PART_TIME = 0x69000  # until it picks new tracks
PARTS = 8  # until we say that the song ends; it goes on for ever
FRAME = round(PAL_CLOCK / 60)  # PAL clock; the US game counts NTSC frames
JMP, NOP = 0x4EF9, 0x4E71


def read_files(source: Path) -> dict[str, bytes]:
    files = dict(adf_tree(next(read_disks(source))))
    names = (PROGRAM, SCORE, SOUNDS, WAVES)
    if zlib.crc32(b"".join(files.get(name, b"") for name in names)) != CONTENTS:
        raise GameError("not a supported release")
    return {name: files[name] for name in names}


def build_module(files: dict[str, bytes]) -> bytes:
    asm = Assembler()
    add_header(asm, "EbonStar (Amiga, 1988), custom module", 1)
    add_setup(asm, FRAME)
    _add_player_functions(asm)
    channels = {i: CHANNELS + i * CHANNEL_BYTES for i in range(CHANNEL_COUNT)}
    add_servers(asm, [f"server_{i}" for i in channels])
    for i in channels:
        asm.label(f"server_{i}")
        asm.words(0x41F9, 0x00DF, 0xF000, 0x43F9, f"channel_{i}")
        asm.words(JMP, "channel_interrupt")
    add_texts(asm, "EbonStar", "EbonStar", "unknown")

    image, _ = load_executable(files[PROGRAM], 0)
    _add_player(asm, image)

    score, tracks = files[SCORE], {}
    for i, at in enumerate(_find_chunks(score, b"TRAK")):
        tracks[at] = f"track_{i}"
    sounds, bodies = files[SOUNDS], {}
    for i, at in enumerate(_find_chunks(sounds, b"BODY")):
        bodies[at] = f"sound_{i}"
    lengths = [u32(sounds, at) // 2 for at in _find_chunks(sounds, b"VHDR")]
    if (len(tracks), len(bodies)) != (TRACK_COUNT, SOUND_COUNT):
        raise GameError("not a supported release")

    data, pointers = _prepare_data(image, lengths)
    places = {0: "game_a4"} | {at: f"channel_{i}" for i, at in channels.items()}
    places |= {NOTES + i * NOTE_BYTES: f"note_{i}" for i in range(NOTE_COUNT)}
    asm.label("data")
    _add_block(asm, data, {at - DATA[0]: name for at, name in places.items()}, pointers)
    # The game changes its data, so every start needs a fresh copy.
    asm.label("first_data")
    _add_block(asm, data, {}, pointers)
    _add_block(asm, score, tracks, {})
    _add_block(asm, sounds, bodies, {})
    _add_block(asm, files[WAVES], {0: "waves"}, {})
    return asm.executable(CHIP_MEMORY)


def _find_chunks(data: bytes, kind: bytes) -> list[int]:
    """Return where the contents of an IFF file's chunks of a kind start."""
    found, at = [], 0
    while at < len(data):
        if data[at : at + 4] == b"FORM":
            at += 12
            continue
        if data[at : at + 4] == kind:
            found.append(at + 8)
        size = u32(data, at + 4)
        at += 8 + size + size % 2
    return found


def _add_block(
    asm: Assembler, data: bytes, labels: dict[int, str], pointers: dict[int, str]
) -> None:
    asm.align(2)
    at = 0
    for stop in sorted({*labels, *pointers, len(data)}):
        asm.blob(data[at:stop])
        at = stop
        if stop in labels:
            asm.label(labels[stop])
        if stop in pointers:
            asm.words(pointers[stop])
            at += 4


def _add_player(asm: Assembler, image: bytearray) -> None:
    start, end = PLAYER
    size = RANDOM[1] - RANDOM[0]
    image[end : end + size] = image[slice(*RANDOM)]
    for at in RANDOM_CALLS:
        struct.pack_into(">h", image, at + 2, end - at - 2)
    code = bytes(image[start : end + size])
    for call in (DISABLE, ENABLE):
        code = code.replace(call, struct.pack(">2H", NOP, NOP))
    labels = {
        ADD_TRACK: "add_track",
        TICK: "tick",
        CHANNEL_INTERRUPT: "channel_interrupt",
    }
    _add_block(asm, code, {at - start: name for at, name in labels.items()}, {})


def _prepare_data(
    image: bytes, sound_lengths: list[int]
) -> tuple[bytes, dict[int, str]]:
    """Return the data as the game has it when the music starts, and its pointers."""
    data, pointers = bytearray(DATA[1] - DATA[0]), {}

    def put(at: int, layout: str, *values: int) -> None:
        struct.pack_into(">" + layout, data, at - DATA[0], *values)

    def point(at: int, name: str) -> None:
        pointers[at - DATA[0]] = name

    for start, end in TABLES:
        data[start - DATA[0] : end - DATA[0]] = image[A4 + start : A4 + end]
    put(VOLUMES, "2b", -1, -1)  # full
    put(FLAGS, "B", MUSIC_AND_SOUND_ON)
    put(SEED, "I", OUR_SEED)
    put(END_TIME, "I", PART_TIME)
    point(WAVE_POINTER, "waves")
    for i in range(TRACK_COUNT):
        point(TRACK_TABLE + 6 * i, f"track_{i}")
    for i, length in enumerate(sound_lengths):
        point(SOUND_TABLE + 6 * i, f"sound_{i}")
        put(SOUND_TABLE + 6 * i + 4, "H", length)

    point(FREE_NOTES, "note_0")
    for i in range(NOTE_COUNT):  # a ring
        at = NOTES + i * NOTE_BYTES
        point(at + 0x28, f"note_{(i + 1) % NOTE_COUNT}")
        point(at + 0x2C, f"note_{(i - 1) % NOTE_COUNT}")
    for i in range(CHANNEL_COUNT):
        at = CHANNELS + i * CHANNEL_BYTES
        put(at, "h2xHI2H", -2, 0x80 << i, 0xDFF000 + 16 * i, 0x40, 0x200)
        point(at + 0x10, "waves")
        put(at + 0x14, "bxH", -1, 1 << i)
        for envelope in (0x1E, 0x2E, 0x3E, 0x4E):
            put(at + envelope, "h", -1)
    return bytes(data), pointers


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, JSR, "silence")
    asm.words(0x41F9, "first_data", 0x43F9, "data")
    asm.words(0x303C, (DATA[1] - DATA[0]) // 4 - 1)
    asm.words(0x22D8, 0x51C8, 0xFFFC)  # copy
    asm.words(0x33FC, PARTS, "parts_left")
    asm.words(0x23FC, *divmod(PART_TIME, 0x10000), "part_end")
    asm.words(0x49F9, "game_a4")
    for track in FIRST_TRACKS:
        asm.words(0x3F3C, 0xFFFF - track, JSR, "add_track", 0x544F)
    asm.words(*RESTORE, RTS)
    asm.label("parts_left")
    asm.words(0)
    asm.label("part_end")
    asm.words(0, 0)

    asm.label("end_sound")
    asm.words(*SAVE, JSR, "silence", *RESTORE, RTS)

    asm.label("silence")
    asm.words(0x41F9, 0x00DF, 0xF000, 0x7000)
    asm.words(0x317C, 0x0780, 0x009A, 0x317C, 0x0780, 0x009C, 0x317C, 0x000F, 0x0096)
    for volume in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, volume)
    asm.words(RTS)

    asm.label("interrupt")
    asm.words(*SAVE, 0x49F9, "game_a4", JSR, "tick")
    asm.words(0x202C, END_TIME & 0xFFFF, 0xB0B9, "part_end")
    asm.branch(BEQ, "tick_done")
    asm.words(0x23C0, "part_end", 0x5379, "parts_left")
    asm.branch(BNE, "tick_done")
    asm.words(0x33FC, PARTS, "parts_left", 0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("tick_done")
    asm.words(*RESTORE, RTS)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        module = build_module(read_files(source))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(
        target,
        source,
        "ebonstar",
        ["EbonStar"],
        program=PROGRAM,
        code=[range(*PLAYER), range(*RANDOM)],
        add_track=ADD_TRACK,
        tick=TICK,
        audio_interrupt=CHANNEL_INTERRUPT,
        data_register_a4=A4,
    )
    print(f"{target}: {len(module)} bytes")


if __name__ == "__main__":
    main()
