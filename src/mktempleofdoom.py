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
"""Build a DeliTracker custom module with the music of Temple of Doom.

usage: mktempleofdoom.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (0660). OUTFILE is a DeliTracker custom module. By convention its
name ends in .cus.

The score is a list of notes and lengths for each of two channels. The game works out
how often to repeat a sample for each note to last long enough, and carries what is left
over to the next. It hands the notes to the system's audio device, so nothing keeps time
but the sound chip. This script works out the same notes, and the module has a player
that gives them to the chip as the system would.

The licence above covers this script, not the music.
"""

import math
import struct
import sys
import zipfile
import zlib
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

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

PROGRAM = "indy"
CONTENTS = {"indy": 0x5FD2CEF9, "instrument": 0x116B8293, "mineinst": 0xDEE34CC5}

# Places in the program, when it is loaded at 0
PERIODS = 0x129B8  # longs, for the twelve notes
REST_SIZES = 0x12A34  # longs: bytes of silence, more for longer rests
TUNES = 0x13292  # two scores for each

# Songs: the number of the tune, and its instrument. With only 512 KB the game loads
# what a song needs as it goes, and from the mine cart on each has the other one.
SONGS = {
    "title and high scores": (3, "mineinst"),
    "caves": (0, "mineinst"),
    "mine cart": (1, "instrument"),
    "temple and choice of difficulty": (2, "mineinst"),
    "caves, 512 KB": (0, "instrument"),
    "mine cart, 512 KB": (1, "mineinst"),
    "temple, 512 KB": (2, "instrument"),
}
SCORES = (1, 0)  # which of a tune's scores each channel of the sound chip plays

# Codes in a score, in place of a note
WAIT, END, FIRST_REST = 0xFC, 0xFE, 0x64

BEAT = 0x9C0E47 / 32  # clocks of the sound chip, from the game's floating-point number
FLOAT_BITS = 24  # its numbers are no finer, which shows in the long notes
OCTAVES = 9
VOLUME, REST_VOLUME, REST_PERIOD = 48, 1, 128
SHORT_REST = 1024 * REST_PERIOD  # clocks; such a rest is a sample of its own length
MOST_TIMES, MOST_LEFT_OVER = 8192, 12000
SILENCE, SILENCE_BYTES = "silence", 1024
RAMP, RAMP_BYTES = "ramp", 256  # a wave the program makes, for octaves that are missing

NOTE_BYTES, STATE_BYTES = 12, 16
LINES = 20  # 1.3 ms, about what it takes the game to start the channels together


class Note(NamedTuple):
    sample: str
    start: int
    size: int  # bytes
    period: int
    volume: int
    times: int
    waits: bool = False  # until the other channel is done, so that they start together


class Octave(NamedTuple):
    """An opening, and after that or elsewhere a part that repeats."""

    opening: tuple[str, int, int]  # sample, start and bytes
    repeat: tuple[str, int, int]


class Instrument:
    """A sound in several octaves."""

    def __init__(self, name: str, iff: bytes) -> None:
        if iff[:4] != b"FORM" or iff[8:16] != b"8SVXVHDR" or iff[68:72] != b"BODY":
            raise GameError(f"{name}: not a sound as expected")
        opening, repeat, cycle, _, octaves = struct.unpack_from(">3IHB", iff, 20)
        self.octaves = {}
        start, top = 0, OCTAVES - cycle.bit_length()
        for lower in range(min(octaves, top + 1)):
            begin = (name, start, opening << lower)
            start += opening << lower
            self.octaves[top - lower] = Octave(begin, (name, start, repeat << lower))
            start += repeat << lower
        self.data = iff[76 : 76 + start]  # the game skips a last octave, too

    def octave(self, number: int) -> Octave:
        if number in self.octaves:
            return self.octaves[number]
        start = 2 * RAMP_BYTES - (2 * RAMP_BYTES >> number)
        return Octave((SILENCE, 0, 256), (RAMP, start, RAMP_BYTES >> number))


class _Program:
    def __init__(self, exe: bytes) -> None:
        self.data, _ = load_executable(exe, 0)
        self.periods = [u32(self.data, PERIODS + 4 * i) for i in range(12)]
        self.rests = [u32(self.data, REST_SIZES + 4 * i) for i in range(OCTAVES)]

    def notes(self, tune: int, score: int, instrument: Instrument) -> Iterator[Note]:
        """Work out the notes as the game does before it plays them."""
        at = u32(self.data, TUNES + 8 * tune + 4 * score)
        left = 0  # clocks still to fill
        waits = False
        while (code := self.data[at]) != END:
            beats = self.data[at + 1]
            at += 2
            if code == WAIT:
                left, waits = 0, True
                continue
            left += _clocks(beats)
            if code >= FIRST_REST:
                notes, left = self._rest(left)
            else:
                notes, left = self._note(instrument, code, left)
            if left > MOST_LEFT_OVER:
                rest, left = self._rest(left)
                notes += rest
            for note in notes:
                yield note._replace(waits=waits)
                waits = False

    def _note(
        self, instrument: Instrument, code: int, left: int
    ) -> tuple[list[Note], int]:
        """Return a note's parts, and the clocks they leave."""
        octave, step = divmod(code, 12)
        (sample, start, opening), after = instrument.octave(octave)
        period, notes = self.periods[step], []
        size = min(opening, left // period)
        left -= size * period
        notes.append(Note(sample, start, size, period, VOLUME, 1))
        if size < opening:
            return notes, left
        sample, start, repeat = after
        if left < repeat * period:
            sample, start, repeat = SILENCE, 0, self._rest_size(left, period)
        if times := left // (repeat * period):
            notes.append(Note(sample, start, repeat, period, VOLUME, times))
        return notes, left - times * repeat * period

    def _rest(self, left: int) -> tuple[list[Note], int]:
        size, times = left // REST_PERIOD, 1
        if left >= SHORT_REST:
            size = self._rest_size(left, REST_PERIOD)
            times = left // (size * REST_PERIOD)
        note = Note(SILENCE, 0, size, REST_PERIOD, REST_VOLUME, times)
        return [note], left - size * times * REST_PERIOD

    def _rest_size(self, left: int, period: int) -> int:
        sizes = (size for size in self.rests if left // (size * period) < MOST_TIMES)
        return next(sizes, self.rests[-1])


def _clocks(beats: int) -> int:
    """Return a note's length, rounded as the game's floating-point numbers are."""
    clocks = beats * BEAT
    step = 2.0 ** (math.frexp(clocks)[1] - FLOAT_BITS)
    return int(math.floor(clocks / step + 0.5) * step + 0.5)


def _ramp() -> bytes:
    """Return the wave, and then the same in each higher octave."""
    wave = bytes(range(RAMP_BYTES))
    return b"".join(wave[:: 1 << octave] for octave in range(OCTAVES - 2))


def build_module(files: dict[str, bytes]) -> bytes:
    for name, contents in CONTENTS.items():
        if zlib.crc32(files.get(name, b"")) != contents:
            raise GameError("not a supported release")
    game = _Program(files[PROGRAM])
    sounds = {name: Instrument(name, files[name]) for name in files if name != PROGRAM}
    songs = [
        [list(game.notes(tune, score, sounds[name])) for score in SCORES]
        for tune, name in SONGS.values()
    ]

    asm = Assembler()
    add_header(asm, "Temple of Doom (Amiga, 1989), custom module", len(SONGS))
    add_setup(asm, PAL_CLOCK // 50)
    _add_player_functions(asm)
    _add_note_player(asm)
    _add_start(asm)
    add_servers(asm, ["note_0", "note_1", "unused_server", "unused_server"])
    title = "Indiana Jones and the Temple of Doom"
    add_texts(asm, title, title, "unknown")

    asm.label("songs")
    for number in range(len(songs)):
        asm.words(*(f"song {number}.{channel}" for channel in range(len(SCORES))))
    for number, song in enumerate(songs):
        for channel, notes in enumerate(song):
            _add_notes(asm, f"song {number}.{channel}", notes)
    data = {SILENCE: bytes(SILENCE_BYTES), RAMP: _ramp()}
    data |= {name: sound.data for name, sound in sounds.items()}
    used = {(n.sample, n.start) for song in songs for notes in song for n in notes}
    for name, sample in data.items():
        edges = sorted(start for other, start in used if other == name)
        for start, stop in zip(edges, [*edges[1:], len(sample)], strict=True):
            asm.label(f"{name} {start}")
            asm.blob(sample[start:stop])
    return asm.executable(CHIP_MEMORY)


def _add_notes(asm: Assembler, label: str, notes: list[Note]) -> None:
    """Add a channel's notes. One of no times is a wait for the other channel."""
    asm.label(label)
    asm.words(*[0] * (NOTE_BYTES // 2))
    asm.label(f"{label} again")
    for note in notes:
        if note.waits:
            asm.words(*[0] * (NOTE_BYTES // 2))
        asm.words(f"{note.sample} {note.start}", note.size // 2)
        asm.words(note.period, note.volume, note.times)
    asm.words(f"{label} again", *[0] * (NOTE_BYTES // 2 - 2))


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, JSR, "silence_all")
    asm.words(0x302D, 44, 0x5340, 0xE748)  # 8 * (dtg_SndNum - 1)
    asm.words(0x41F9, "songs", 0xD0C0, 0x45F9, "channels")
    asm.words(0x2498, 0x2550, STATE_BYTES, 0x4279, "is_over")
    asm.words(JSR, "start_both", *RESTORE, RTS)

    asm.label("end_sound")
    asm.words(*SAVE, JSR, "silence_all", *RESTORE, RTS)

    asm.label("silence_all")
    asm.words(0x41F9, 0x00DF, 0xF000, 0x7000)
    asm.words(0x317C, 0x0780, 0x009A, 0x317C, 0x000F, 0x0096)
    asm.words(0x317C, 0x00FF, 0x009E)  # no channel modulates another
    for volume in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, volume)
    asm.words(RTS)

    asm.label("interrupt")
    asm.words(*SAVE, 0x4A79, "is_over")
    asm.branch(BEQ, "goes_on")
    asm.words(0x4279, "is_over", 0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("goes_on")
    asm.words(*RESTORE, RTS)


def _add_note_player(asm: Assembler) -> None:
    """Add the code that runs each time a channel starts or repeats a sample.

    For each channel there is the place of its next note; the period, volume and times
    of the one the sound chip has been given; the times left of the one it plays; and
    whether the channel is to stop after that, and has stopped.
    """
    for channel in range(len(SCORES)):
        asm.label(f"note_{channel}")
        asm.words(*SAVE, 0x45F9, "channels", 0x47F9, 0x00DF, 0xF0A0)  # a2, a3
        if channel:
            asm.words(0x45EA, STATE_BYTES, 0x47EB, 16)
        asm.words(0x343C, 0x0080 << channel, 0x363C, 1 << channel)  # d2, d3
        asm.words(JSR, "play", *RESTORE)
        asm.words(RTS)
    asm.label("unused_server")
    asm.words(RTS)

    asm.label("play")
    asm.words(0x4A6A, 10)
    asm.branch(BNE, "repeats")
    asm.words(0x4A6A, 12)
    asm.branch(BNE, "stop")
    asm.words(0x276A, 4, 6, 0x356A, 8, 10)  # what was given has begun
    asm.label("repeats")
    asm.words(0x536A, 10)
    asm.branch(BNE, "played")
    asm.words(JSR, "give_next")
    asm.label("played")
    asm.words(0x33C2, 0x00DF, 0xF09C, RTS)

    asm.label("give_next")
    asm.words(0x2052, 0x3028, 10)
    asm.branch(BEQ, "stop_next")
    asm.words(0x2690, 0x3768, 4, 4, 0x2568, 6, 4, 0x3540, 8)
    asm.words(0x0692, 0, NOTE_BYTES, RTS)
    asm.label("stop_next")
    asm.words(0x357C, 1, 12, RTS)

    # The interrupt stays unanswered, or the sound chip would not take it as the end.
    asm.label("stop")
    asm.words(0x33C2, 0x00DF, 0xF09A, 0x33C3, 0x00DF, 0xF096, 0x357C, 1, 14)
    asm.words(0x45F9, "channels", 0x302A, 14, 0xC06A, STATE_BYTES + 14)
    asm.branch(BNE, "start_both")
    asm.words(RTS)


def _add_start(asm: Assembler) -> None:
    """Add what starts both channels at once, and the first time the song."""
    asm.label("start_both")
    asm.words(0x49F9, 0x00DF, 0xF000, 0x7000 | LINES - 1, 0x122C, 6)
    asm.label("same_line")
    asm.words(0xB22C, 6)
    asm.branch(BEQ, "same_line")
    asm.words(0x51C8, 0xFFF4)
    asm.words(0x45F9, "channels", 0x47EC, 0x00A0, 0x7601)
    asm.label("next_channel")
    asm.words(0x2052, 0x0692, 0, NOTE_BYTES, 0x2010)
    asm.branch(BEQ, "same_round")
    asm.words(0x2480, 0x33FC, 1, "is_over")
    asm.label("same_round")
    asm.words(0x426A, 10, 0x42AA, 12, JSR, "give_next", 0x276A, 4, 6)
    asm.words(0x45EA, STATE_BYTES, 0x47EB, 16, 0x51CB, 0xFFCC)
    asm.words(0x397C, 0x0180, 0x009C, 0x397C, 0x8180, 0x009A)
    asm.words(0x397C, 0x8203, 0x0096, RTS)

    asm.label("channels")
    asm.words(*[0] * STATE_BYTES)
    asm.label("is_over")
    asm.words(0)


def _read_files(source: Path) -> dict[str, bytes]:
    for disk in read_disks(source):
        files = dict(adf_tree(disk))
        if PROGRAM in files:
            return {name: files[name] for name in CONTENTS if name in files}
    raise GameError("not a supported game")


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        module = build_module(_read_files(source))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, source, "templeofdoom", SONGS, tunes=TUNES, periods=PERIODS)
    print(f"{target}: {len(module)} bytes, {len(SONGS)} subsongs")


if __name__ == "__main__":
    main()
