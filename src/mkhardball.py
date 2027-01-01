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
"""Build a DeliTracker custom module with the music of HardBall! for the Amiga.

usage: mkhardball.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (0490). OUTFILE is a DeliTracker custom module, played by the
game's own code. By convention its name ends in .cus.

The songs are in the format of Sonix, but would not sound right there: the game ignores
their tempo, dots and instruments, and plays all with an organ and a drum.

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

PROGRAM, ORGAN, DRUM = "hardball", "organ", "drum"
# What a song is called, and how many screens a sixteenth takes. The program has the
# latter.
SONGS = {
    "title.sng": ("title", 9),
    "impatient.sng": ("impatient", 7),
    "charge1.sng": ("charge 1", 8),
    "charge2.sng": ("charge 2", 6),
}
CONTENTS = 0x6BF93088  # CRC of these files

# Where things are in the game's program
PLAYER = range(0xB554, 0xBF4C)
START = 0xB554
TICK = 0xB6D8  # past the fading of the crowd's noise
DRUM_INTERRUPT = 0xBE62  # past the setting of a4
INTERRUPT_END = 0xBF4A

# The game keeps its data around an address in a4. These are relative to that.
A4 = 0x1797A
DATA = range(-0x7BCC, -0x4510)
SONG_ENDED = -0x7BCC  # a jump to what follows a song
PERIODS = range(-0x5A92, -0x5912)
MUSIC_ON = -0x58A4

FRAME = round(PAL_CLOCK / 60)  # PAL clock; the US game counts NTSC frames
JMP, RTE = 0x4EF9, 0x4E73
SAVE_ALL, RESTORE_ALL = (0x48E7, 0xFFF8), (0x4CDF, 0x1FFF)  # as the interrupt does
SET_A4 = (0x49F9, "data", 0xD9FC, 0, -DATA.start)


def read_files(source: Path) -> dict[str, bytes]:
    files = dict(adf_tree(next(read_disks(source))))
    names = (PROGRAM, ORGAN, DRUM, *SONGS)
    if zlib.crc32(b"".join(files.get(name, b"") for name in names)) != CONTENTS:
        raise GameError("not a supported release")
    return {name: files[name] for name in names}


def build_module(files: dict[str, bytes]) -> bytes:
    asm = Assembler()
    add_header(asm, "HardBall! (Amiga, 1987), custom module", len(SONGS))
    add_setup(asm, FRAME)
    _add_player_functions(asm)
    add_servers(asm, ["drum_server"] * 4)
    add_texts(asm, "HardBall!", "HardBall!", "Ed Bogas")
    _add_program(asm, files[PROGRAM])

    for name in (ORGAN, DRUM):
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
    entries = (START, TICK, DRUM_INTERRUPT)
    for at, end in zip(entries, (*entries[1:], PLAYER.stop), strict=True):
        asm.label(f"game_{at:x}")
        asm.blob(image[at:end])

    asm.label("data")
    asm.words(JMP, "song_ended")
    data = bytearray(len(DATA))
    table = slice(PERIODS.start - DATA.start, PERIODS.stop - DATA.start)
    data[table] = image[A4 + PERIODS.start : A4 + PERIODS.stop]
    struct.pack_into(">H", data, MUSIC_ON - DATA.start, 0xFFFF)
    asm.blob(data[6:])


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, JSR, "silence", *SET_A4)
    asm.words(0x302D, 44, 0x5340, 0xE748)  # 8 * (dtg_SndNum - 1)
    asm.words(0x43F9, "songs", 0xD2C0, 0x2051, 0x3A29, 6)  # song in a0, sixteenth in d5
    asm.words(0x223C, ORGAN, 0x2401, 0x2801, 0x263C, DRUM)  # d1-d4: each voice's sound
    asm.words(JSR, f"game_{START:x}")
    asm.words(0x33FC, 0x8200, 0x00DF, 0xF09A)  # the drum's interrupt ends its sound
    asm.words(*RESTORE, RTS)
    asm.label("songs")
    for name, (_, sixteenth) in SONGS.items():
        asm.words(name, 0, sixteenth)

    asm.label("end_sound")
    asm.words(*SAVE, JSR, "silence", *RESTORE, RTS)

    asm.label("silence")
    asm.words(0x41F9, 0x00DF, 0xF000, 0x7000)
    asm.words(0x317C, 0x0780, 0x009A, 0x317C, 0x000F, 0x0096)
    for volume in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, volume)
    asm.words(RTS)

    asm.label("interrupt")
    asm.words(*SAVE, *SET_A4, JSR, f"game_{TICK:x}", *RESTORE, RTS)

    asm.label("song_ended")
    asm.words(*SAVE, 0x206D, 92, CALL_A0, *RESTORE, RTS)  # dtg_SongEnd

    asm.label("drum_server")
    asm.words(*SAVE_ALL, *SET_A4, JMP, f"game_{DRUM_INTERRUPT:x}")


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
        "hardball",
        [name for name, _ in SONGS.values()],
        program=PROGRAM,
        code=PLAYER,
        start=START,
        tick=TICK,
        drum_interrupt=DRUM_INTERRUPT,
        data_register_a4=A4,
    )
    print(f"{target}: {len(module)} bytes, {len(SONGS)} songs")


if __name__ == "__main__":
    main()
