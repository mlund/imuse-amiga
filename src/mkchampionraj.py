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
"""Build a DeliTracker custom module from Champion of the Raj for the Amiga.

usage: mkchampionraj.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (2300). OUTFILE is a DeliTracker custom module. By convention its
name ends in .cus.

The songs are MIDI files, which the game's own player turns into notes. That player
can't find its drums, reads some notes from outside its table of pitches, and now and
then misses a note. So corrected versions of most songs come after the others.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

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

PROGRAM, INSTRUMENTS = "raj.prg", "instr.dat"
CONTENTS = 0xFF6975EB  # CRC of all the files used, in order
# The same tune is also jungle and tiger, and mogulemp is also ghurka
SONGS = (
    "title",
    "bazaar",
    "chamber",
    "fight",
    "landof",
    "maharaja",
    "nautical",
    "palace",
    "rulebri2",
    "seduce",
    "singh",
    "temple",
    "youlose",
    "battle",
    "elephant",
    "mogulemp",
    "marseil2",
)

# Places in the program, which is laid out from 0
PLAY, LOAD, TICK, INTERRUPT = 0x194, 0x238, 0x2BC, 0xE5A
CODE = (
    range(PLAY, 0x204),
    range(LOAD, 0x43E),
    range(0x46C, 0x866),
    range(0xA06, 0xC9C),
    range(INTERRUPT, 0xEEA),
)
A5 = 0x7450  # where a5 points
TEMPO = 0x322  # and the fraction of a tick left over
LOOPS = 0x3FE
COUNTS = 0xF1A  # times a channel's sample still has to play
SAMPLES = 0xF24
CHANNELS = 0x10C0  # the instrument of each MIDI channel
PROGRAMS, INSTRUMENT_TABLE = 0x1100, 0x1104
VOICES = 0xB8F6
MUSIC_ON = 0xBB3E
STOPPED = 0xC96  # the end of what stops a channel
WAIT, WAITS = 0xC9C, 0xCC0  # ours, in a gap
END = 0xBB40
FAILED = 0xAB42  # where the game goes if a file is missing

# Calls of the player before the first note, where only the drums that the game can't
# find would play. Nobody waits that long for a song to start.
SILENT = {"title": 407, "battle": 467}

# In the file of instruments, which is itself a program
HUNK = 0x20
ENTRY, ENTRIES = 26, 10
ID, BASE, SAMPLE, SIZE, DRUM = 13, 14, 15, 16, 18
PITCHES = range(-36, 12)  # notes in the table, counted from an instrument's base
NO_NOTE, NO_INSTRUMENT = 0, 0
NOTE_ON, PROGRAM_CHANGE, CHANNEL_PRESSURE = 0x90, 0xC0, 0xD0
META = 0xFF
SCORE = 22  # start of the events
DRUM_CHANNEL = 9
STOP_LINES = 10  # screen lines in which a channel stops, if its pitch is in the table
FRAME = PAL_CLOCK // 50


class Song(NamedTuple):
    name: str
    score: bytes
    corrected: bool


class Instruments(NamedTuple):
    entries: list[bytes]
    programs: bytes  # the instrument of each MIDI program, by its ID
    samples: list[bytes]

    def find(self, program: int) -> bytes | None:
        number = self.programs[program + 1]
        return next((e for e in self.entries if e[ID] == number), None)


def read_files(source: Path) -> dict[str, bytes]:
    files = {}
    for disk in read_disks(source):
        files |= dict(adf_tree(disk))
    names = [PROGRAM, INSTRUMENTS, *(f"{song}.mid" for song in SONGS)]
    if any(name not in files for name in names):
        raise GameError("not a supported release")
    names[2:2] = [_read_name(entry) for entry in _split_entries(files[INSTRUMENTS])]
    used = {name: files[name] for name in names}
    if zlib.crc32(b"".join(used.values())) != CONTENTS:
        raise GameError("not a supported release")
    return used


def _split_entries(data: bytes) -> list[bytes]:
    start = HUNK + struct.unpack_from(">H", data, HUNK)[0]
    return [data[start + i * ENTRY :][:ENTRY] for i in range(ENTRIES)]


def _read_name(entry: bytes) -> str:
    return entry[:ID].split(b"\0")[0].decode("ascii")


def read_instruments(files: dict[str, bytes]) -> Instruments:
    """Finish the table as the game does when it loads the sounds."""
    data = files[INSTRUMENTS]
    entries, samples = [], []
    for number, raw in enumerate(_split_entries(data)):
        sample = files[_read_name(raw)]
        entry = bytearray(raw)
        entry[SAMPLE] = 4 * number
        struct.pack_into(">H", entry, SIZE, len(sample) // 2)
        entries.append(bytes(entry))
        samples.append(bytes(value ^ 0x80 for value in sample))
    programs = data[HUNK + struct.unpack_from(">H", data, HUNK + 2)[0] :]
    return Instruments(entries, programs, samples)


def read_events(score: bytes) -> Iterator[tuple[int, int, int]]:
    """Yield where each event is, its kind and channel."""
    at = SCORE
    while at < len(score):
        while score[at] & 0x80:  # the time before it
            at += 1
        at += 1
        if score[at] == META:
            at += 3 + score[at + 2]
            continue
        kind, channel = score[at] & 0xF0, score[at] & 0x0F
        yield at, kind, channel
        at += 2 if kind in (PROGRAM_CHANGE, CHANNEL_PRESSURE) else 3


def find_last_instruments(score: bytes, instruments: Instruments) -> dict[int, bytes]:
    """Return the instrument each channel has when a song is over."""
    found = {}
    for at, kind, channel in read_events(score):
        if kind == PROGRAM_CHANGE and (entry := instruments.find(score[at + 1])):
            found[channel] = entry
    return found


def correct(
    score: bytes, instruments: Instruments, channels: dict[int, bytes]
) -> bytes | None:
    """Move the notes that have no pitch by octaves. None if the song is fine."""
    fixed, channels, drums = bytearray(score), dict(channels), False
    for at, kind, channel in read_events(score):
        if kind == PROGRAM_CHANGE:
            entry = instruments.find(score[at + 1])
            channels[channel] = entry or channels[channel]
        if kind != NOTE_ON or score[at + 1] == NO_NOTE:
            continue
        if channel == DRUM_CHANNEL:
            drums = True
        # Without an instrument, it gets a drum: better silent, as it is
        elif (entry := channels[channel])[ID] != NO_INSTRUMENT:
            pitch = score[at + 1] - entry[BASE]
            while pitch < PITCHES.start:
                pitch += 12
            while pitch >= PITCHES.stop:
                pitch -= 12
            fixed[at + 1] = pitch + entry[BASE]
    return bytes(fixed) if drums or fixed != score else None


def build_module(files: dict[str, bytes]) -> tuple[bytes, list[str]]:
    instruments = read_instruments(files)
    songs = [Song(name, files[f"{name}.mid"], False) for name in SONGS]
    # A program without an instrument leaves the channel as it was. The title comes
    # first in the game, so that is what the other songs find.
    channels = find_last_instruments(songs[0].score, instruments)
    for name, score, _ in tuple(songs):
        if fixed := correct(score, instruments, channels):
            songs.append(Song(f"{name} (corrected)", fixed, True))

    asm = Assembler()
    add_header(asm, "Champion of the Raj (Amiga, 1991), custom module", len(songs))
    add_setup(asm, FRAME)
    _add_player_functions(asm)
    _add_songs(asm, songs, channels)
    add_servers(asm, [f"game_{INTERRUPT:x}"] * 4)
    add_texts(asm, "Level 9", "Champion of the Raj", "unknown")
    _add_program(asm, files[PROGRAM])
    _add_sounds(asm, instruments)
    return asm.executable(CHIP_MEMORY), [song.name for song in songs]


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, JSR, "silence")
    asm.words(0x7000, 0x41F9, f"game_{TEMPO:x}", 0x2080)
    asm.words(0x41F9, f"game_{COUNTS:x}", 0x20C0, 0x2080)
    asm.words(0x41F9, f"game_{VOICES:x}", *[0x20C0] * 6)
    asm.words(0x302D, 44, 0x5340, 0xC0FC, 24)  # 24 * (dtg_SndNum - 1)
    asm.words(0x45F9, "songs", 0xD5C0, 0x33DA, f"game_{WAITS:x}")
    asm.words(0x205A)  # a0: the score
    asm.words(0x23DA, f"game_{INSTRUMENT_TABLE:x}")
    asm.words(0x43F9, f"game_{CHANNELS:x}", 0x5889, 0x22DA, 0x22DA, 0x22DA)
    asm.words(0x3F12)  # the calls to skip, on the stack
    asm.words(0x4BF9, f"game_{A5:x}", 0x7000, JSR, f"game_{LOAD:x}")
    asm.words(0x49F9, "arguments", JSR, f"game_{PLAY:x}")
    asm.label("skip_silence")
    asm.words(0x5357)
    asm.branch(0x6B00, "skipped")
    asm.words(0x7C00, JSR, f"game_{TICK:x}")
    asm.branch(0x6000, "skip_silence")
    asm.label("skipped")
    asm.words(0x548F, *RESTORE, RTS)
    asm.label("arguments")
    asm.words(0, 0, 1, 0)  # the first score, twice, from the start

    asm.label("end_sound")
    asm.words(*SAVE, JSR, "silence", *RESTORE, RTS)

    asm.label("silence")
    asm.words(0x41F9, 0x00DF, 0xF000, 0x7000)
    asm.words(0x317C, 0x0780, 0x009A, 0x317C, 0x000F, 0x0096)
    for volume in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, volume)
    asm.words(RTS)

    asm.label("interrupt")
    asm.words(*SAVE, 0x2F0D, 0x7C00, JSR, f"game_{TICK:x}", 0x2A5F)
    asm.words(0x4A79, f"game_{LOOPS:x}")
    asm.branch(BNE, "tick_done")
    asm.words(0x33FC, 1, f"game_{LOOPS:x}", 0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("tick_done")
    asm.words(*RESTORE, RTS)


def _add_songs(asm: Assembler, songs: list[Song], channels: dict[int, bytes]) -> None:
    asm.label("songs")
    for song in songs:
        table = "drums_first" if song.corrected else "instruments"
        asm.words(song.corrected, f"score {song.name}", table)
        asm.words(*(f"{table} {_read_name(channels[c])}" for c in sorted(channels)))
        asm.words(SILENT.get(song.name, 0))
    for song in songs:
        asm.label(f"score {song.name}")
        asm.blob(song.score)
        asm.align(2)


def _add_program(asm: Assembler, program: bytes) -> None:
    """Add the player and its variables, as far from each other as they were."""
    image, pointers = load_executable(program, 0)
    variables = (TEMPO, LOOPS, WAITS, COUNTS, CHANNELS, INSTRUMENT_TABLE, A5, VOICES)
    labels = {PLAY, LOAD, TICK, INTERRUPT, *variables}
    filled = {PROGRAMS: "programs"}
    filled |= {SAMPLES + 4 * i: f"sample {i}" for i in range(ENTRIES)}
    data = bytearray(END)
    for part in CODE:
        data[part.start : part.stop] = image[part.start : part.stop]
        for at in pointers.keys() & set(part):
            if pointers[at] == FAILED:
                filled[at] = "unused"
                continue
            filled[at] = f"game_{pointers[at]:x}"
            labels.add(pointers[at])
    data[MUSIC_ON] = 1
    _add_wait(data, filled)
    asm.align(2)
    asm.label("unused")
    asm.words(RTS)
    done = PLAY
    for at in sorted(labels | filled.keys() | {END}):
        asm.blob(data[done:at])
        done = at
        if at in labels:
            asm.label(f"game_{at:x}")
        if at in filled:
            asm.words(filled[at])
            done += 4


def _add_wait(data: bytearray, filled: dict[int, str]) -> None:
    """Let a channel stop before its next note, in the corrected songs.

    The game starts the note at once. If the channel is still busy, it misses that and
    the old sample plays on.
    """
    struct.pack_into(">2H", data, STOPPED, 0x6000, WAIT - STOPPED - 2)
    wait = (0x4A79, 0, 0, 0x6714, 0x7800 | STOP_LINES - 1, 0x1A39, 0x00DF, 0xF006)
    wait += (0xBA39, 0x00DF, 0xF006, 0x67F8, 0x51CC, 0xFFF0, 0x4CDF, 0x2030, RTS)
    struct.pack_into(f">{len(wait)}H", data, WAIT, *wait)
    filled[WAIT + 2] = f"game_{WAITS:x}"


def _add_sounds(asm: Assembler, instruments: Instruments) -> None:
    drums_first = sorted(instruments.entries, key=lambda entry: not entry[DRUM])
    tables = {"instruments": instruments.entries, "drums_first": drums_first}
    for table, entries in tables.items():
        asm.label(table)
        for entry in entries:
            asm.label(f"{table} {_read_name(entry)}")
            asm.blob(entry)
        asm.blob(bytes(ENTRY))
    asm.label("programs")
    asm.blob(instruments.programs)
    asm.align(2)
    # The game loads them one after the other. Paula then starts those at an odd address
    # one byte early.
    data, at = b"".join(instruments.samples), 0
    starts = []
    for sample in instruments.samples:
        starts.append(at & ~1)
        at += len(sample)
    for number, (start, end) in enumerate(
        zip(starts, (*starts[1:], len(data)), strict=True)
    ):
        asm.label(f"sample {number}")
        asm.blob(data[start:end])


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        module, songs = build_module(read_files(source))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(
        target,
        source,
        "championraj",
        songs,
        program=PROGRAM,
        start=PLAY,
        tick=TICK,
        interrupt=INTERRUPT,
    )
    print(f"{target}: {len(module)} bytes, {len(songs)} subsongs")
    for n, name in enumerate(songs, 1):
        print(f"{n:3}  {name}")


if __name__ == "__main__":
    main()
