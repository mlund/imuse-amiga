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
"""Build a DeliTracker custom module with the music of Space Ranger for the Amiga.

usage: mkspaceranger.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (0763). OUTFILE is a DeliTracker custom module, played by the
game's own code. By convention its name ends in .cus.

The songs are in the format of Sonix, but would not sound right there: the game has
tempos of its own and plays the notes left and right in turn, each ringing on into the
next.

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

PROGRAM, INSTRUMENT = "spaceranger", "elecbass"
# By level, after which the game starts over: what the song calls itself, and how many
# screens a whole note takes. The program has the latter; the songs' tempo is ignored.
# There is a level3.smus too, but it is the same as the first.
SONGS = {"level0.smus": ("desert", 0x70), "level1.smus": ("ice", 0x80)}
SONGS |= {"level2.smus": ("level 2", 0xC0)}
CONTENTS = 0x9D4EBD58  # of these files

# Where things are in the game's program
PLAYER = (0x4CB4, 0x50E8)
TICK = 0x4DBC
CHANNEL_INTERRUPTS = (0x5050, 0x5064, 0x5078, 0x508C)

# The game keeps its data around an address in a4. These are relative to that.
A4 = 0x1144E
DATA = (-0x7EB0, -0x78F0)
MUSIC_ON = -0x7EAF
INSTRUMENTS, TRACKS = -0x7AE0, -0x7A90
WHOLE_NOTE, PITCHES, FIRST_CHANNEL = -0x7A14, -0x7A0C, -0x79F4
LOOPS, LOOP_BYTES, SILENCE = -0x7978, 14, -0x7930
TRACK_LEFT, TRACK_SIZE = TRACKS + 0xC, TRACKS + 0xE  # in notes, in bytes
PITCH_BYTES = 24
VOICES, TRACK_BYTES = 4, 0x18
VOLUME = 0x20  # unless the song sets it

FRAME = round(PAL_CLOCK / 60)  # PAL clock; the US game counts NTSC frames
JMP = 0x4EF9
# The player gets the address for a4 in a1.
TO_A1 = (0x43F9, "data", 0xD3FC, 0, -DATA[0])


def read_files(source: Path) -> dict[str, bytes]:
    files = dict(adf_tree(next(read_disks(source))))
    names = (PROGRAM, INSTRUMENT, *SONGS)
    if zlib.crc32(b"".join(files.get(name, b"") for name in names)) != CONTENTS:
        raise GameError("not a supported release")
    return {name: files[name] for name in names}


def build_module(files: dict[str, bytes]) -> bytes:
    asm = Assembler()
    add_header(asm, "Space Ranger (Amiga, 1987), custom module", len(SONGS))
    add_setup(asm, FRAME)
    _add_player_functions(asm)
    add_servers(asm, [f"server_{i}" for i in range(VOICES)])
    for i, at in enumerate(CHANNEL_INTERRUPTS):
        asm.label(f"server_{i}")
        asm.words(*TO_A1, JMP, f"game_{at:x}")
    add_texts(asm, "Space Ranger", "Space Ranger", "David Schroeder")

    image, pointers = load_executable(files[PROGRAM], 0)
    start, end = PLAYER
    if any(start <= at < end for at in pointers):
        raise GameError("not a supported release")
    asm.align(2)
    for at in sorted({TICK, *CHANNEL_INTERRUPTS}):
        asm.blob(image[start:at])
        asm.label(f"game_{at:x}")
        start = at
    asm.blob(image[start:end])

    asm.align(2)
    asm.label("data")
    asm.blob(bytes(INSTRUMENTS - DATA[0]))
    asm.label("instrument")
    asm.blob(bytes(SILENCE - INSTRUMENTS))
    asm.label("silent_sample")
    asm.blob(bytes(DATA[1] - SILENCE))
    sample = _read_chunks(files[INSTRUMENT])
    for i, (name, (_, whole_note)) in enumerate(SONGS.items()):
        track = _read_chunks(files[name])[b"TRAK"]
        asm.label(f"song_{i}")
        data, pointers = _prepare_data(image, sample, len(track), whole_note)
        at = 0
        for stop, label in sorted(pointers.items()):
            asm.blob(data[at:stop])
            asm.words(label or f"track_{i}")
            at = stop + 4
        asm.blob(data[at:])
        asm.label(f"track_{i}")
        asm.blob(track)
        asm.align(2)
    asm.label("sample")
    asm.blob(sample[b"BODY"])
    return asm.executable(CHIP_MEMORY)


def _read_chunks(data: bytes) -> dict[bytes, bytes]:
    chunks, at = {}, 12
    while at < len(data):
        size = u32(data, at + 4)
        chunks[data[at : at + 4]] = data[at + 8 : at + 8 + size]
        at += 8 + size + size % 2
    return chunks


def _prepare_data(
    image: bytes, sample: dict[bytes, bytes], track_size: int, whole_note: int
) -> tuple[bytes, dict[int, str]]:
    """Return the data as the game has it when it starts a song, and its pointers.

    Those to the song itself have no name.
    """
    data, pointers = bytearray(DATA[1] - DATA[0]), {}

    def put(at: int, layout: str, *values: int) -> None:
        struct.pack_into(">" + layout, data, at - DATA[0], *values)

    def point(at: int, name: str) -> None:
        pointers[at - DATA[0]] = name

    put(MUSIC_ON, "B", 1)
    put(WHOLE_NOTE, "I", whole_note)
    pitches = slice(PITCHES - DATA[0], PITCHES - DATA[0] + PITCH_BYTES)
    data[pitches] = image[A4 + PITCHES : A4 + PITCHES + PITCH_BYTES]
    at = INSTRUMENTS - DATA[0]
    data[at : at + 20] = sample[b"VHDR"]
    put(INSTRUMENTS + 0xC, "H", len(sample[b"BODY"]))
    point(INSTRUMENTS + 0x10, "sample")
    point(TRACKS, "")
    point(TRACKS + 4, "instrument")
    point(TRACKS + 8, "")
    put(TRACK_LEFT, "2H", track_size // 2, track_size)
    put(TRACKS + 0x16, "H", VOLUME)
    for i in range(VOICES):
        put(LOOPS + i * LOOP_BYTES, "H", 8)
        point(LOOPS + i * LOOP_BYTES + 10, "silent_sample")

    return bytes(data), pointers


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, JSR, "silence")
    asm.words(0x302D, 44, 0x5340, 0xE548)  # 4 * (dtg_SndNum - 1)
    asm.words(0x41F9, "songs", 0x2070, 0x0000, 0x43F9, "data")
    asm.words(0x303C, (DATA[1] - DATA[0]) // 4 - 1)
    asm.words(0x22D8, 0x51C8, 0xFFFC)  # copy, as the game changes its data
    asm.words(0x41F9, 0x00DF, 0xF0A0, 0x7003)
    asm.label("next_channel")
    asm.words(0x20BC, "silent_sample", 0x317C, 0x0010, 4)
    asm.words(0x41E8, 0x10, 0x51C8, 0xFFEE)
    asm.words(0x33FC, 0x820F, 0x00DF, 0xF096)
    asm.words(*RESTORE, RTS)
    asm.label("songs")
    asm.words(*(f"song_{i}" for i in range(len(SONGS))))

    asm.label("end_sound")
    asm.words(*SAVE, JSR, "silence", *RESTORE, RTS)

    asm.label("silence")
    asm.words(0x41F9, 0x00DF, 0xF000, 0x7000)
    asm.words(0x317C, 0x0780, 0x009A, 0x317C, 0x000F, 0x0096)
    for volume in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, volume)
    asm.words(RTS)

    asm.label("interrupt")
    asm.words(*SAVE, *TO_A1, JSR, f"game_{TICK:x}")
    # The song has ended when all of its notes are left again.
    asm.words(0x49F9, "data", 0xD9FC, 0, -DATA[0])  # to a4
    asm.words(0x302C, TRACK_SIZE & 0xFFFF, 0xE248, 0xB06C, TRACK_LEFT & 0xFFFF)
    asm.branch(BNE, "tick_done")
    asm.words(0x206D, 92, CALL_A0)  # dtg_SongEnd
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
    except (IndexError, KeyError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(
        target,
        source,
        "spaceranger",
        [name for name, _ in SONGS.values()],
        program=PROGRAM,
        code=range(*PLAYER),
        tick=TICK,
        audio_interrupts=CHANNEL_INTERRUPTS,
        data_register_a4=A4,
    )
    print(f"{target}: {len(module)} bytes, {len(SONGS)} songs")


if __name__ == "__main__":
    main()
