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
"""Build a DeliTracker custom module from Bill Elliott's NASCAR Challenge for the Amiga.

usage: mknascar.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (1676). OUTFILE is a DeliTracker custom module. By convention its
name ends in .cus.

The player is Distinctive Software's own, a relative of the one in 4D Sports Boxing. It
is written in C, and finds its variables from a4.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from itertools import pairwise
from pathlib import Path
from typing import NamedTuple

from amigadisk import GameError, adf_tree, read_disks
from amigahunk import CHIP_MEMORY, Assembler, load_executable
from custom import (
    BNE,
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

TITLE = "Bill Elliott's NASCAR Challenge"
PROGRAM, VOICES = "benc", "ambillvoices.vce"
CONTENTS = 0xE5B227CD  # CRC of the files


class Song(NamedTuple):
    file: str
    key: bytes  # what the song is called inside its file
    ticks: int  # until it repeats or has faded out
    title: str


SONGS = (
    Song("amtitl.kms", b"titl", 5257, "Title"),
    Song("amslct.kms", b"slct", 3366, "Menu"),
    Song("ampitt.kms", b"pitt", 2644, "Pit"),
    Song("amwinn.kms", b"winn", 3474, "Race won"),
    Song("amlose.kms", b"lose", 481, "Race lost"),
)

# Places in the program, with its hunks laid out from 0
PLAYER = range(0x23766, 0x26E08)
LOAD_SONG, PLAY_SONG, FREE_VOICES, TICK = 0x23766, 0x23808, 0x24870, 0x24CE8
SILENCE, AUDIO_INTERRUPT = 0x269A0, 0x268D8
ENTRIES = LOAD_SONG, PLAY_SONG, FREE_VOICES, TICK, SILENCE, AUDIO_INTERRUPT
INTERRUPT_END, RTE = 0x26960, 0x4E73
ABSOLUTE = range(0x38662, 0x3866C)  # the only code from outside that playing needs

# Variables, from a4
A4 = 0x39CC0 + 0x7FFE  # the compiler points a4 this far into the data
VARIABLES = range(-0x584C, 0x5288)
CONSTANTS = 0x34  # bytes at the start that the program sets; the rest is 0
CALL_ABSOLUTE = -0x7818  # in the table of calls, before the variables
OPENED, MUSIC_ON, EFFECTS_ON = -0x5849, -0x5825, -0x5823
MUSIC_VOLUME, EFFECT_VOLUME, VOICE_COUNT = 0x481B, 0x5224, 0x5263

TIMER = 7160  # the game's: a tick is 10 ms on an NTSC Amiga, and its PAL is slower
JMP = 0x4EF9


def read_game(source: Path) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    for disk in read_disks(source):
        files |= adf_tree(disk)
    names = (PROGRAM, VOICES, *(song.file for song in SONGS))
    used = {name: files.get(name, b"") for name in names}
    if zlib.crc32(b"".join(used.values())) != CONTENTS:
        raise GameError("not a supported release")
    return used


def build_module(files: dict[str, bytes]) -> bytes:
    image, _ = load_executable(files[PROGRAM], 0)
    asm = Assembler()
    add_header(asm, f"{TITLE} (Amiga, 1991), custom module", len(SONGS))
    add_setup(asm, TIMER)
    _add_player_functions(asm)
    _add_audio_server(asm)
    add_servers(asm, ["audio_server"] * 4)
    add_texts(asm, "Distinctive Software", TITLE, "unknown")

    asm.label("ended")
    asm.words(0)
    asm.label("ticks_left")
    asm.words(0, 0)
    asm.label("songs")
    for song in SONGS:
        asm.words(song.file)
        asm.blob(song.key)
        asm.words(0, song.ticks, 0, 0)  # the first zeros also end the name

    # The system calls the interrupt, so it must return
    if struct.unpack_from(">H", image, INTERRUPT_END) != (RTE,):
        raise GameError("player not as expected")
    struct.pack_into(">H", image, INTERRUPT_END, RTS)
    for start, stop in pairwise(sorted({*ENTRIES, PLAYER.start, PLAYER.stop})):
        asm.label(f"game_{start:x}")
        asm.blob(image[start:stop])
    asm.label("absolute")
    asm.blob(image[ABSOLUTE.start : ABSOLUTE.stop])

    asm.label("constants")
    start = A4 + VARIABLES.start
    asm.blob(image[start : start + CONSTANTS])
    asm.words(JMP, "absolute")
    asm.blob(bytes(VARIABLES.start - CALL_ABSOLUTE - 6))
    asm.label("variables")
    asm.blob(bytes(-VARIABLES.start))
    asm.label("a4")
    asm.blob(bytes(VARIABLES.stop))
    for name in (VOICES, *(song.file for song in SONGS)):
        asm.align(4)
        asm.label(name)
        asm.blob(files[name])
    return asm.executable(CHIP_MEMORY)


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, JSR, "silence", 0x4279, "ended")
    asm.words(0x302D, 44, 0x5340, 0xE948)  # 16 * (dtg_SndNum - 1)
    asm.words(0x45F9, "songs", 0xD4C0)  # a2: its entry
    asm.words(0x23EA, 8, "ticks_left")
    asm.words(0x41F9, "variables", 0x303C, len(VARIABLES) // 4 - 1)
    asm.words(0x4298, 0x51C8, 0xFFFC)
    asm.words(0x41F9, "constants", 0x43F9, "variables", 0x7000 | CONSTANTS // 4 - 1)
    asm.words(0x22D8, 0x51C8, 0xFFFC)
    # What the game's start does, less the system's part
    asm.words(0x49F9, "a4")
    for variable, value in (
        (OPENED, 1),
        (MUSIC_ON, 1),
        (EFFECTS_ON, 1),
        (MUSIC_VOLUME, 127),
        (EFFECT_VOLUME, 127),
        (VOICE_COUNT, 4),
    ):
        asm.words(0x197C, value, variable & 0xFFFF)
    asm.words(0x761F, JSR, f"game_{FREE_VOICES:x}")  # d3: it stops this / 8 channels
    asm.words(0x486A, 4, 0x4879, VOICES, 0x2F12, JSR, f"game_{LOAD_SONG:x}")
    asm.words(0x4FEF, 12, 0x2F00, JSR, f"game_{PLAY_SONG:x}", 0x588F)
    asm.words(*RESTORE, RTS)

    asm.label("end_sound")
    asm.words(*SAVE, JSR, "silence", *RESTORE, RTS)

    asm.label("silence")
    asm.words(0x761F, JSR, f"game_{SILENCE:x}", RTS)

    asm.label("interrupt")
    asm.words(*SAVE, 0x4A79, "ended")
    asm.branch(BNE, "tick_done")
    # The game's tick holds up the audio interrupts
    asm.words(0x49F9, "a4", 0x40E7, 0x007C, 0x0700, JSR, f"game_{TICK:x}", 0x46DF)
    asm.words(0x53B9, "ticks_left")
    asm.branch(BNE, "tick_done")
    asm.words(0x33FC, 1, "ended", JSR, "silence")
    asm.words(0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("tick_done")
    asm.words(*RESTORE, RTS)


def _add_audio_server(asm: Assembler) -> None:
    """Add the audio interrupt, which also silences the interrupts of idle channels.

    The player leaves them on when a sample ends. The channel may then go on asking for
    more, and answering can take all of the processor's time.
    """
    asm.label("audio_server")
    asm.words(JSR, f"game_{AUDIO_INTERRUPT:x}")
    asm.words(0x40C1, 0x007C, 0x0700)  # the tick must not start a note in between
    asm.words(0x3039, 0x00DF, 0xF002)  # which channels play
    asm.words(0x4640, 0x0240, 0x000F, 0xEF48)
    asm.words(0x33C0, 0x00DF, 0xF09A, 0x46C1, RTS)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        module = build_module(read_game(source))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(
        target,
        source,
        "nascar",
        [song.title for song in SONGS],
        program=PROGRAM,
        code=PLAYER,
        load_song=LOAD_SONG,
        play_song=PLAY_SONG,
        tick=TICK,
        audio_interrupt=AUDIO_INTERRUPT,
        data_register_a4=A4,
    )
    print(f"{target}: {len(module)} bytes, {len(SONGS)} songs")


if __name__ == "__main__":
    main()
