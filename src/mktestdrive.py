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
"""Build a DeliTracker custom module with the music of Test Drive for the Amiga.

usage: mktestdrive.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (0089). OUTFILE is a DeliTracker custom module, played by the
game's own code. By convention its name ends in .cus.

The songs are in the format of Sonix, but would not sound right there: the game ignores
their tempo and instruments. It plays all with a synthesizer and one or two drums. The
drums are sound effects to it, and in fast rolls it loses about every other one.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from pathlib import Path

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

PROGRAM, SYNTH, DRUM, DRUM2 = "td", "buzzsynth", "drum", "drum2"
# What a song is called, and how the program plays it: number of drums and volume
SONGS = {
    "test2.iff.sng": ("select", 1, 0x16),
    "testgas.iff.sng": ("gas", 1, 0x16),
    "endsuccess.iff.sng": ("success", 1, 0x16),
    "loser.iff.sng": ("game over", 1, 0x16),
    # Last, as it is mostly drums and would make a poor first impression
    "testdrive.iff.sng": ("test drive", 2, 0x20),
}
# By number of drums: each voice's sound, which are drums, and the voices that aren't
BANDS = {
    1: ((SYNTH, SYNTH, DRUM, SYNTH), (0, 0, 1, 0), 0b0011),
    2: ((SYNTH, DRUM2, DRUM, SYNTH), (0, 1, 1, 0), 0b0001),
}
SIXTEENTH = 6  # screens
CONTENTS = 0x63E4165C  # CRC of these files

# Where things are in the game's program
PLAYER = range(0x29A2, 0x3264)
SET_INTERRUPTS, PLAY_DRUM, STOP_DRUMS = 0x29A2, 0x29DA, 0x2A9A
DRUM_INTERRUPT = 0x2B8E  # past the setting of a4
DRUM_TICK, SET_VOLUME, START, TICK = 0x2C1E, 0x2EB2, 0x2F2A, 0x2FC4
ENTRIES = (SET_INTERRUPTS, PLAY_DRUM, STOP_DRUMS, DRUM_INTERRUPT)
ENTRIES += (DRUM_TICK, SET_VOLUME, START, TICK)
INTERRUPT_END = 0x2C1C

# The game keeps its data around an address in a4. These are relative to that.
A4 = 0x1017A
DATA = range(-0x7F08, -0x6100)
CALL_PLAY_DRUM, CALL_DIVIDE = -0x7F08, -0x7E48  # jumps
DRUMS_ON, MUSIC_ON = -0x7BBA, -0x7B32
PERIODS = range(-0x7AFE, -0x791E)
STATE, STARTING = -0x78CC, 1  # once started, only when the song is over and repeats
TIES, VOICES, VOICE_BYTES = -0x78AE, 4, 0x18

FRAME = round(PAL_CLOCK / 60)  # PAL clock; the US game counts NTSC frames
JMP, RTE = 0x4EF9, 0x4E73
SAVE_MOST, RESTORE_MOST = (0x48E7, 0xF8CA), (0x4CDF, 0x531F)  # as the interrupt does
SET_A4 = (0x49F9, "data", 0xD9FC, 0, -DATA.start)


def read_files(source: Path) -> dict[str, bytes]:
    files = dict(adf_tree(next(read_disks(source))))
    names = (PROGRAM, SYNTH, DRUM, DRUM2, *SONGS)
    if zlib.crc32(b"".join(files.get(name, b"") for name in names)) != CONTENTS:
        raise GameError("not a supported release")
    return {name: files[name] for name in names}


def build_module(files: dict[str, bytes]) -> bytes:
    asm = Assembler()
    add_header(asm, "Test Drive (Amiga, 1987), custom module", len(SONGS))
    add_setup(asm, FRAME)
    _add_init(asm)
    _add_player_functions(asm)
    add_servers(asm, ["drum_server"] * VOICES)
    add_texts(asm, "Test Drive", "Test Drive", "Patrick Payne, Rick Millson")
    _add_program(asm, files[PROGRAM])

    for name in (SYNTH, DRUM, DRUM2):
        asm.align(2)
        asm.label(name)
        asm.blob(files[name])
    for name in SONGS:
        asm.align(2)
        # The game's file loader leaves the size here, and the player looks it up
        asm.blob(struct.pack(">I12x", len(files[name])))
        asm.label(name)
        asm.blob(files[name])
    asm.align(2)
    return asm.executable(CHIP_MEMORY)


def _add_program(asm: Assembler, exe: bytes) -> None:
    """Add the player and its data, which is empty but for what the player needs."""
    image, pointers = load_executable(exe, 0)
    if any(at in PLAYER for at in pointers):
        raise GameError("not a supported release")
    # Here it's the system that handles the interrupt
    if struct.unpack_from(">H", image, INTERRUPT_END)[0] != RTE:
        raise GameError("not a supported release")
    struct.pack_into(">H", image, INTERRUPT_END, RTS)
    asm.align(2)
    for at, end in zip(ENTRIES, (*ENTRIES[1:], PLAYER.stop), strict=True):
        asm.label(f"game_{at:x}")
        asm.blob(image[at:end])

    data = bytearray(len(DATA))
    table = slice(PERIODS.start - DATA.start, PERIODS.stop - DATA.start)
    data[table] = image[A4 + PERIODS.start : A4 + PERIODS.stop]
    for flag in (DRUMS_ON, MUSIC_ON):
        struct.pack_into(">H", data, flag - DATA.start, 1)
    asm.label("data")
    asm.words(JMP, f"game_{PLAY_DRUM:x}")
    asm.blob(data[6 : CALL_DIVIDE - DATA.start])
    asm.words(JMP, "divide")
    asm.blob(data[CALL_DIVIDE - DATA.start + 6 :])


def _add_init(asm: Assembler) -> None:
    """Add what starts a song, as the game does once it has loaded one."""
    asm.label("init_sound")
    asm.words(*SAVE, JSR, "silence", *SET_A4)
    asm.words(0x302D, 44, 0x5340, 0xE948)  # 16 * (dtg_SndNum - 1)
    asm.words(0x47F9, "songs", 0xD6C0)  # to a3
    asm.words(JSR, f"game_{STOP_DRUMS:x}")
    asm.words(0x3F2B, 12, JSR, f"game_{SET_INTERRUPTS:x}", 0x544F)
    asm.words(0x42A7, 0x3F2B, 14, JSR, f"game_{SET_VOLUME:x}", 0x5C4F)
    for i in range(VOICES):
        asm.words(0x426C, TIES + i * VOICE_BYTES & 0xFFFF)  # from the song before
    asm.words(0x2053, 0x226B, 4, 0x246B, 8, 0x7000 | SIXTEENTH)
    asm.words(JSR, f"game_{START:x}", *RESTORE, RTS)
    asm.label("songs")
    for name, (_, drums, volume) in SONGS.items():
        asm.words(name, f"sounds_{drums}", f"drums_{drums}", BANDS[drums][2], volume)
    for drums, (sounds, are_drums, _) in BANDS.items():
        asm.label(f"sounds_{drums}")
        asm.words(*sounds)
        asm.label(f"drums_{drums}")
        asm.words(*are_drums)


def _add_player_functions(asm: Assembler) -> None:
    """Add the rest of what DeliTracker calls with a5 pointing at its globals."""
    asm.label("end_sound")
    asm.words(*SAVE, JSR, "silence", *RESTORE, RTS)

    asm.label("silence")
    asm.words(0x41F9, 0x00DF, 0xF000, 0x7000)
    asm.words(0x317C, 0x0780, 0x009A, 0x317C, 0x000F, 0x0096)
    for volume in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, volume)
    asm.words(RTS)

    asm.label("interrupt")
    asm.words(*SAVE, *SET_A4)
    asm.words(0x224C, JSR, f"game_{TICK:x}")
    asm.words(0x41F9, 0x00DF, 0xF000, 0x224C, JSR, f"game_{DRUM_TICK:x}")
    asm.words(0x0C6C, STARTING, STATE & 0xFFFF)
    asm.branch(BNE, "tick_done")
    asm.words(0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("tick_done")
    asm.words(*RESTORE, RTS)

    asm.label("drum_server")
    asm.words(*SAVE_MOST, *SET_A4, JMP, f"game_{DRUM_INTERRUPT:x}")

    asm.label("divide")  # the compiler's, for a 16-bit result
    asm.words(0x80C1, RTS)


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
        "testdrive",
        [name for name, *_ in SONGS.values()],
        program=PROGRAM,
        code=PLAYER,
        start=START,
        tick=TICK,
        drum_tick=DRUM_TICK,
        drum_interrupt=DRUM_INTERRUPT,
        data_register_a4=A4,
    )
    print(f"{target}: {len(module)} bytes, {len(SONGS)} songs")


if __name__ == "__main__":
    main()
