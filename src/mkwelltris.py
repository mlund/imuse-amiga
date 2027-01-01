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
"""Extract the music of Welltris (1990, Infogrames) for DeliTracker and UADE.

usage: mkwelltris.py WELLTRIS.zip OUTFILE    (Python 3.10 or newer)

The zip is the SPS release 1622. OUTFILE gets a custom module with the eight songs, by
convention named .cus. The game's own sequencer plays them. It sends its notes to a
second program, which plays them with audio.device; here they go straight to the chip.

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

SONGS = {
    "titlesong": "title",
    "setupsong": "setup",
    **{f"speed{speed}": f"speed {speed}" for speed in range(1, 6)},
    "hiscoresong": "high scores",
}
COMPOSERS = "Ed Bogas, Dan Kaufman, Paul Mogg"

# The sequencer, a C program. Its variables are at fixed distances from a4.
PROGRAM = "musicplayer"
CONTENTS = 0x58D441B6  # CRC
A4 = 0xADF6
LOAD_A4, PLAY_SONG, TICK = 0x1B90, 0x4F0, 0x13E2
INIT_TRACKS = range(0x15C8, 0x1628)
LOAD_INSTRUMENT = 0xCDA  # called for each name in a song
PUT_MESSAGE = 0x2D62  # exec's PutMsg
CLEARED = range(0x3104, 0x5F70)
START_LOADED = 0x317C  # 0 to only load a song
ACTIVE_TRACKS = 0x329A  # a bit for each
ENTRY_POINTS = {
    PLAY_SONG: "play_song",
    TICK: "tick",
    INIT_TRACKS.start: "init_tracks",
    LOAD_A4: "load_a4",
    CLEARED.start: "cleared",
    START_LOADED: "start_loaded",
    ACTIVE_TRACKS: "active_tracks",
}

# A song starts with its tempo and the names of its instruments
SONG_START = 0x80
SONG_INSTRUMENTS = SONG_START + 6
AFTER_NAME = 4
SOUND_START = 0x308

JMP = 0x4EF9
FRAME = PAL_CLOCK // 50
# In screen lines. A channel plays up to two more samples before it stops, which takes
# 13 lines at the longest period here.
STOP_LINES, START_LINES = 14, 4


def read_files(source: Path) -> dict[str, bytes]:
    """Return the game's files by name."""
    return {path: data for disk in read_disks(source) for path, data in adf_tree(disk)}


def _read_instruments(song: bytes) -> list[str]:
    names = []
    at = SONG_INSTRUMENTS
    while length := song[at]:
        names.append(song[at + 1 : at + 1 + length].decode("ascii").lower())
        at += 1 + length + AFTER_NAME
    return names


def build_module(files: dict[str, bytes]) -> bytes:
    """Join the sequencer, the songs and their instruments."""
    if zlib.crc32(files[PROGRAM]) != CONTENTS:
        raise GameError("not a supported release")
    asm = Assembler()
    add_header(asm, "Welltris (Amiga, 1990), custom module", len(SONGS))
    add_setup(asm, FRAME)
    _add_player_functions(asm)
    _add_message_handler(asm)
    _add_note_player(asm)
    add_servers(asm, ["unused_server"] * 4)
    add_texts(asm, "Welltris", "Welltris", COMPOSERS)
    _add_songs(asm, files)
    _add_program(asm, files[PROGRAM])
    return asm.executable(CHIP_MEMORY)


def _add_program(asm: Assembler, exe: bytes) -> None:
    """Add the sequencer, without what it needs the system for."""
    program, pointers = load_executable(exe, 0)
    # The instruments are in memory already
    struct.pack_into(">HH", program, LOAD_INSTRUMENT, 0x7000, RTS)
    struct.pack_into(">H", program, INIT_TRACKS.stop, RTS)
    asm.align(4)
    asm.label("program")
    at = 0
    while at < len(program):
        if at in ENTRY_POINTS:
            asm.label(ENTRY_POINTS[at])
        if at == LOAD_A4:
            asm.words(JMP, "point_a4")  # a4 points outside the program
            at += 6
        elif at == PUT_MESSAGE:
            asm.words(JMP, "put_message")
            at += 6
        elif at in pointers:
            asm.words(ENTRY_POINTS[pointers[at]])
            at += 4
        else:
            asm.blob(program[at : at + 2])
            at += 2


def _add_songs(asm: Assembler, files: dict[str, bytes]) -> None:
    """Add the songs and instruments, in the lists the game makes when it loads them."""
    instruments = {song: _read_instruments(files[song]) for song in SONGS}
    asm.label("songs")
    for song in SONGS:
        asm.words(f"{song} start", f"{song} end", f"{song} entry")
    for song, names in instruments.items():
        asm.label(f"{song} entry")
        asm.words(*[0] * 21, f"{song} 0")
        for number, name in enumerate(names):
            asm.label(f"{song} {number}")
            last = number == len(names) - 1
            asm.words(*([0, 0] if last else [f"{song} {number + 1}"]))
            asm.words(f"{name} entry")
        asm.label(f"{song} start")
        asm.blob(files[song][SONG_START:])
        asm.label(f"{song} end")
        asm.align(2)
    for name in sorted({name for names in instruments.values() for name in names}):
        size = len(files[name]) - SOUND_START
        asm.label(f"{name} entry")
        asm.words(0, 0, f"{name} sound", size >> 16, size & 0xFFFF, f"{name} file")
        asm.label(f"{name} file")
        asm.blob(files[name][:SOUND_START])
        asm.label(f"{name} sound")
        asm.blob(files[name][SOUND_START:])
        asm.align(2)


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, 0x302D, 44, 0x5340, 0xC0FC, 12)  # (dtg_SndNum - 1) * 12
    asm.words(0x41F9, "songs", 0xD0C0, 0x23C8, "song")
    asm.words(JSR, "silence", JSR, "start", *RESTORE, RTS)
    asm.label("song")
    asm.words(0, 0)

    asm.label("start")
    asm.words(0x41F9, "cleared", 0x303C, len(CLEARED) // 4 - 1)
    asm.words(0x4298, 0x51C8, 0xFFFC)  # clr.l (a0)+; dbf
    asm.words(JSR, "point_a4", JSR, "init_tracks")
    asm.words(0x13FC, 1, "start_loaded", 0x2079, "song")
    asm.words(0x2F28, 8, 0x2F28, 4, 0x2F10)  # entry, end and start
    asm.words(JSR, "play_song", 0x4FEF, 12, RTS)

    asm.label("point_a4")
    asm.words(0x49F9, "program", 0xD9FC, 0, A4, RTS)

    asm.label("end_sound")
    asm.words(*SAVE, JSR, "silence", *RESTORE, RTS)

    asm.label("silence")
    asm.words(0x41F9, 0x00DF, 0xF000, 0x7000)
    # Left on, the audio interrupts would never stop: nothing here answers them.
    asm.words(0x317C, 0x0780, 0x009A, 0x317C, 0x000F, 0x0096)
    for volume in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, volume)
    asm.label("unused_server")
    asm.words(RTS)

    asm.label("interrupt")
    asm.words(*SAVE, 0x2F0D, JSR, "tick", JSR, "play_notes", 0x2A5F)
    asm.words(0x4A39, "active_tracks")
    asm.branch(BNE, "tick_done")
    # The game plays a song once
    asm.words(0x2F0D, JSR, "start", 0x2A5F, 0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("tick_done")
    asm.words(*RESTORE, RTS)


def _add_message_handler(asm: Assembler) -> None:
    """Add what takes the sequencer's messages; the second argument is one.

    It only notes them down, so that notes of all tracks can start together.
    """
    asm.label("stopped")  # channels with a new note or a rest, a bit for each
    asm.words(0)
    asm.label("started")  # those with a new note
    asm.words(0)
    asm.label("notes")  # sound, length and period
    asm.words(*[0] * 16)

    asm.label("put_message")
    asm.words(0x226F, 8, 0x2F0A, 0x2069, 0x16, 0x7000, 0x1028, 0x14)  # d0: the channel
    asm.words(0x8179, "stopped", 0x3200, 0x4641, 0xC379, "started")
    asm.words(0x0C29, 1, 0x14)  # a note, not a rest or the end of a track
    asm.branch(BNE, "message_done")
    asm.words(0x8179, "started", 0x45F9, "notes", 0x518A)
    asm.label("find_channel")
    asm.words(0x508A, 0xE248)
    asm.branch(BNE, "find_channel")
    asm.words(0x2069, 0x1A, 0x2068, 6)  # its instrument
    asm.words(0x24E8, 4, 0x2028, 8, 0xE288, 0x34C0, 0x34A9, 0x1E)
    asm.label("message_done")
    asm.words(0x245F, RTS)


def _add_note_player(asm: Assembler) -> None:
    """Add what starts the notes, each of which plays its sound once."""
    asm.label("play_notes")
    asm.words(0x49F9, 0x00DF, 0xF000, 0x3E39, "stopped")
    asm.branch(BEQ, "notes_done")
    asm.words(0x4279, "stopped", 0x3947, 0x0096)
    asm.words(0x7000 | STOP_LINES - 1, JSR, "wait_lines", 0x3E39, "started")
    asm.branch(BEQ, "notes_done")
    asm.words(0x4279, "started", 0x45F9, "notes", 0x47EC, 0x00A0, 0x7600)
    asm.label("next_note")
    asm.words(0x0707)
    asm.branch(BEQ, "no_note")
    asm.words(0x2692, 0x276A, 4, 4, 0x377C, 64, 8)
    asm.label("no_note")
    asm.words(0x508A, 0x47EB, 16, 0x5243, 0x0C43, 4)
    asm.branch(BNE, "next_note")
    asm.words(0x0047, 0x8000, 0x3947, 0x0096)
    asm.words(0x7000 | START_LINES - 1, JSR, "wait_lines", 0x47EC, 0x00A0, 0x7600)
    asm.label("next_end")  # silence follows the sound
    asm.words(0x0707)
    asm.branch(BEQ, "no_end")
    asm.words(0x26BC, "silent_sample", 0x377C, 1, 4)
    asm.label("no_end")
    asm.words(0x47EB, 16, 0x5243, 0x0C43, 4)
    asm.branch(BNE, "next_end")
    asm.label("notes_done")
    asm.words(RTS)
    asm.label("silent_sample")
    asm.words(0)

    asm.label("wait_lines")
    asm.words(0x122C, 6)
    asm.label("same_line")
    asm.words(0xB22C, 6)
    asm.branch(BEQ, "same_line")
    asm.words(0x51C8, 0xFFF4, RTS)


def main() -> None:
    """Write the module."""
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        module = build_module(read_files(source))
    except (GameError, OSError, zipfile.BadZipFile) as e:
        sys.exit(f"{source}: {e}")
    except KeyError as e:
        sys.exit(f"{source}: this is not Welltris, {e} is missing")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(
        target,
        source,
        "welltris",
        SONGS.values(),
        play_song=PLAY_SONG,
        tick=TICK,
        init_tracks=INIT_TRACKS,
    )
    print(f"{target}: {len(SONGS)} songs")


if __name__ == "__main__":
    main()
