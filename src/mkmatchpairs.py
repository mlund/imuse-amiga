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
"""Build a DeliTracker custom module with the music of Match Pairs for the Amiga.

usage: mkmatchpairs.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (2341). OUTFILE is a DeliTracker custom module. By convention its
name ends in .cus.

The songs are in the format of Sonix, but have chords, which it cannot play. The game
plays them with two programs of their own, which need the system. So this script works
out the notes by their rules, and the module has a small player for those.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks
from gameinfo import write_info
from smus import INSTRUMENT, REST, read_score
from steps import CHANNELS, Credits, Start, Step, build_module

# In the order the game lists them. It has no mention of the last.
SONGS = {
    "hsonana2.smus": "hsonana2",
    "musette.smus": "musette",
    "hsonata1.smus": "hsonata1",
    "rain.smus": "rain",
    "webfoot1.smus": "webfoot1",
    "loneranger.smus": "loneranger",
    "dvorakbike2.smus": "dvorakbike2",
    "dvorakbike.smus": "dvorakbike",
    "londonbridge.smus": "londonbridge",
    "marrfigaro.smus": "marrfigaro",
    "hunt.smus": "hunt",
    "halleluia1.smus": "halleluia1",
    "the1812.smus": "the1812",
}
SOUNDS = ("accordion", "ahhvoice", "buzzsynth", "clarinet", "hollowsynth")
SOUNDS += (
    "jazzguit",
    "phasesynth",
    "piano",
    "pipeorgan",
    "stratsynth",
    "strings",
    "trumpet",
)
CREDITS = Credits("Match Pairs", "Match Pairs", "Lynn Beckstrom (arranger)", 1989)
CONTENTS = 0xE8F5A6C3  # CRC of these files

# More score events, and what a note's second byte has besides its length
TEMPO = 0x88
CHORD, TIED, LENGTH = 0x80, 0x40, 0x3F
WHOLE, TICK = 3072, 32  # a tick is a 24th of a quarter note
TUPLETS = ((1, 1), (2, 3), (4, 5), (6, 7))
MICROSECONDS, CLOCK_1000 = 60_000_000, 1397  # in a minute; in 1000 timer cycles

# The channels a voice tries, by whether its number is even or odd: each has its side
SIDES = ((2, 1, 3, 0), (3, 0, 2, 1))

# The pitches are those of the top octave, from note 108 up, in tenths of a hertz,
# as the program has them: its C sharp is too high.
TOP, TOP_PITCHES = 108, (41860, 44540, 46986, 49780, 52740, 55860)
TOP_PITCHES += (59200, 62720, 66448, 70400, 74586, 79022)
CLOCK = 35795450  # NTSC, in tenths of a hertz
SHORTEST_PERIOD = 124
VOLUME = 64  # all notes are at full volume


@dataclass
class Sound:
    """An instrument, whose file has a recording for each octave, the highest first."""

    name: str
    attack: int  # bytes in the highest octave, as is the next
    loop: int
    octaves: int
    lowest: int  # note
    periods: list[int]
    data: bytes

    def play(self, note: int) -> Start:
        octave, period = self.find(note)
        size = 1 << (self.octaves - 1 - octave)
        attack, loop = self.attack * size // 2, self.loop * size // 2
        name = f"{self.name} {octave}"
        return Start(name, attack or loop, f"{name} loop", loop, period, VOLUME)

    def samples(self) -> Iterator[tuple[str, bytes]]:
        at = 0
        for octave in reversed(range(self.octaves)):
            size = 1 << (self.octaves - 1 - octave)
            for part, length in (("", self.attack), (" loop", self.loop)):
                yield f"{self.name} {octave}{part}", self.data[at : at + length * size]
                at += length * size

    def find(self, note: int) -> tuple[int, int]:
        """Return the octave and the period for a note."""
        shift = 0
        while note < self.lowest:
            note, shift = note + 12, 1
        while note >= self.lowest + 12 * self.octaves:
            note, shift = note - 12, -1
        period = self.periods[note % 12]
        if shift > 0:
            period *= 2
        elif shift < 0 and period // 2 >= SHORTEST_PERIOD:
            period //= 2
        if period < SHORTEST_PERIOD:
            period *= 2
        return (note - self.lowest) // 12, period


def read_sound(name: str, data: bytes) -> Sound:
    chunks, at = {}, 12
    while at < len(data):
        size = struct.unpack_from(">I", data, at + 4)[0]
        chunks[data[at : at + 4]] = data[at + 8 : at + 8 + size]
        at += 8 + size + size % 2
    attack, loop, cycle, rate, octaves = struct.unpack_from(">3IHB", chunks[b"VHDR"])
    # The note of the highest octave when played at its own rate, by the game's own sums
    pitch, octave = rate * 10 // cycle, 0
    while pitch > 535 << octave:
        octave += 1
    limit, note = (275 << octave) * 103 // 100, octave * 12 + 21
    for _ in range(11):
        if pitch <= limit:
            break
        limit, note = limit * 106 // 100, note + 1
    base = note // 12 * 12
    above = 1 << max(0, (TOP - base) // 12)
    periods = [CLOCK * above // (cycle * top) for top in TOP_PITCHES]
    lowest = base - 12 * (octaves - 1)
    return Sound(name, attack, loop, octaves, lowest, periods, chunks[b"BODY"])


@dataclass
class Voice:
    number: int
    events: list[tuple[int, int]]  # as in the score, but with lengths for the rests
    sound: Sound
    left: int = 0  # until the next event
    tied: bool = False
    done: bool = False


@dataclass
class Note:
    voice: int
    note: int
    channel: int
    held: bool = True


def _length(byte: int) -> int:
    times, parts = TUPLETS[byte >> 4 & 3]
    return (WHOLE >> (byte & 7)) * (3 if byte & 8 else 2) * times // (2 * parts)


def _join_rests(track: bytes) -> list[tuple[int, int]]:
    """Return a voice's events. Joined rests are rounded to ticks once, not each."""
    events = []
    for event, value in zip(track[::2], track[1::2], strict=True):
        if event != REST:
            events.append((event, value))
        elif events and events[-1][0] == REST:
            events[-1] = (REST, events[-1][1] + _length(value & LENGTH))
        else:
            events.append((REST, _length(value & LENGTH)))
    return events


def _timer(tempo: int) -> int:
    return MICROSECONDS // (24 * tempo) * 1000 // CLOCK_1000


class Performance:
    """Plays a score as the game does, to find out which notes start and stop when."""

    def __init__(self, score: bytes, sounds: dict[str, Sound]) -> None:
        tempo, names, tracks = read_score(score)
        self.sounds = {number: sounds[name] for number, name in names.items()}
        first = self.sounds[min(self.sounds)]
        self.voices = [
            Voice(i, _join_rests(track), self.sounds.get(i, first))
            for i, track in enumerate(tracks)
        ]
        self.notes: list[Note | None] = [None] * CHANNELS
        self.step = Step(0, _timer(tempo >> 7))

    def steps(self) -> Iterator[Step]:
        elapsed = wait = 0
        while not all(voice.done for voice in self.voices):
            for voice in self.voices:
                voice.left -= elapsed
                while voice.left <= 0 and not voice.done:
                    self._play_event(voice)
            yield self.step
            left = min((v.left for v in self.voices if not v.done), default=0)
            elapsed = 0
            wait = 0
            while elapsed < left or not wait:
                ticks = max(1, (left - elapsed + TICK // 2) // TICK)
                elapsed, wait = elapsed + ticks * TICK, wait + ticks
            self.step = Step(wait)
        self.step.stops = set(range(CHANNELS))
        yield self.step

    def _play_event(self, voice: Voice) -> None:
        if not voice.events:
            self._stop(voice)
            voice.done = True
            return
        event, value = voice.events.pop(0)
        if event < REST:
            chord = [event]
            while value & CHORD:
                event, value = voice.events.pop(0)
                chord.append(event)
            self._play_chord(voice, chord)
            voice.tied = bool(value & TIED)
            voice.left += _length(value & LENGTH)
        elif event == REST:
            self._stop(voice)
            voice.left += value
        elif event == INSTRUMENT:
            voice.sound = self.sounds.get(value, voice.sound)
        elif event == TEMPO:
            self.step.timer = _timer(value)

    def _play_chord(self, voice: Voice, chord: list[int]) -> None:
        """Start the notes, except those that a tie holds from before."""
        if not voice.tied:
            self._stop(voice)
        mine = [n for n in self.notes if n and n.voice == voice.number]
        for note in mine:
            note.held = False
        for pitch in chord:
            held = next((n for n in mine if n.note == pitch), None)
            if held:
                held.held = True
            else:
                self._start(voice, pitch)
        self._stop(voice, unless_held=True)

    def _start(self, voice: Voice, pitch: int) -> None:
        if None not in self.notes:
            return
        taken = {n.channel for n in self.notes if n}
        channel = next(c for c in SIDES[voice.number % 2] if c not in taken)
        note = Note(voice.number, pitch, channel)
        self.notes[self.notes.index(None)] = note
        self.step.starts[channel] = voice.sound.play(pitch)

    def _stop(self, voice: Voice, *, unless_held: bool = False) -> None:
        for i, note in enumerate(self.notes):
            if note and note.voice == voice.number and not (unless_held and note.held):
                self.notes[i] = None
                self.step.stops.add(note.channel)
                self.step.starts.pop(note.channel, None)


def read_files(source: Path) -> dict[str, bytes]:
    files = dict(adf_tree(next(read_disks(source))))
    names = (*SONGS, *SOUNDS)
    if zlib.crc32(b"".join(files.get(name, b"") for name in names)) != CONTENTS:
        raise GameError("not a supported release")
    return {name: files[name] for name in names}


def build(files: dict[str, bytes]) -> bytes:
    sounds = {name: read_sound(name, files[name]) for name in SOUNDS}
    songs = (Performance(files[name], sounds).steps() for name in SONGS)
    samples = {k: v for sound in sounds.values() for k, v in sound.samples()}
    return build_module(CREDITS, songs, samples)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        module = build(read_files(source))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, source, "matchpairs", list(SONGS.values()))
    print(f"{target}: {len(module)} bytes, {len(SONGS)} songs")


if __name__ == "__main__":
    main()
