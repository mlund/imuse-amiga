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
"""Build a DeliTracker/UADE custom module from Wolfpack for the Amiga.

usage: mkwolfpack.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (0255). OUTFILE is a custom module; by convention its name ends
in .cus.

The songs are a Music-X performance. The game's player, music.seg, needs the system, so
this script works out by its rules what it has the sound chip do.

The licence above covers this script only, not the game's music in OUTFILE.
"""

import hashlib
import struct
import sys
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from amigadisk import GameError, adf_tree, read_disks
from amigahunk import load_executable
from custom import PAL_CLOCK
from gameinfo import write_info
from steps import Credits, Start, Step, build_module

PLAYER, SCORE = "music.seg", "wpall.mxp"
SHA256 = "bad3a5c07b1006e6b1b5390ffc67502592a345f814d4297219e8c5b8f34f00da"  # of both
PERIODS = 0x211C  # in the player, with its hunks laid out from 0
PITCHES = 875
OCTAVE = 288  # pitches
SEMITONE = OCTAVE // 12
LOWEST_NOTE = 45

SONGS = ("title", "game lost", "game won")  # in the order of the file
AUTHOR = "Thom Clement"

# The player's tempo is right on any Amiga, but its envelopes count frames. NovaLogic
# is American, so they get NTSC ones.
RATE = 60
FRAME = round(PAL_CLOCK / RATE) - 1

HEADER, EVENT = 28, 6
SAMPLE, ENVELOPE = 0x8E, 14  # where the sound and its envelope are in an instrument
SEGMENT, SEGMENTS = 8, 16
TEMPO, END = 0x80, 0xFF  # events; lower ones are notes
VOICES = 4
SILENCE = "silence"

# How a segment ends: at a level to hold, or with the sound
GO_ON, HOLD, STOP = 0, 1, 2


class Event(NamedTuple):
    time: int
    kind: int
    channel: int
    end: int


class Segment(NamedTuple):
    """Part of an envelope. Slopes have 16 bits of fraction."""

    slope: int
    frames: int
    level: int
    then: int


NO_SEGMENT = Segment(0, 0, 0, GO_ON)


class Instrument(NamedTuple):
    name: str
    once: int  # bytes
    loop: int
    tuning: int
    envelope: list[Segment]

    @property
    def loop_name(self) -> str:
        return f"{self.name} loop"


@dataclass
class Voice:
    """One of the sound chip's channels."""

    end: int = 0
    note: tuple[int, int] = (0, 0)  # and its channel in the score
    free: bool = True
    released: bool = False
    volume: int = 0  # with 16 bits of fraction
    segment: Segment = NO_SEGMENT
    frames: int = 0  # left of the segment
    later: list[Segment] = field(default_factory=list)

    @property
    def stopping(self) -> bool:
        return not self.free and self.segment.then == STOP

    def start(self, envelope: list[Segment]) -> None:
        self.segment, *self.later = envelope
        self.volume = self.segment.slope
        self.frames = max(self.segment.frames - 1, 0)
        self.free = self.released = False

    def _enter(self, segment: Segment, level: int) -> None:
        self.segment, self.frames = segment, segment.frames
        self.volume = (level << 16) + 0x8000

    def advance(self) -> None:
        """Go on to the next frame."""
        if self.stopping and not self.frames:
            self.free = True
            return
        if self.released:
            self.released = False
            while self.segment.then == GO_ON:
                self.segment = self.later.pop(0)
            if self.segment.then == HOLD:
                self._enter(self.later.pop(0), self.segment.level)
        if not self.frames:
            if self.segment.then != GO_ON:
                return
            self._enter(self.later.pop(0), self.segment.level)
        if self.frames:
            self.volume += self.segment.slope
            self.frames -= 1


class Player:
    """Plays one song as the game does."""

    def __init__(
        self,
        tempo: int,
        start: int,
        events: list[Event],
        instruments: list[list[Instrument]],
        periods: tuple[int, ...],
    ) -> None:
        self.events = events
        self.instruments = instruments
        self.periods = periods
        self.speed = speed(tempo)
        self.time = start << 16
        self.voices = [Voice() for _ in range(VOICES)]
        self.ends: list[tuple[int, int, tuple[int, int]]] = []
        self.starts: dict[int, Event] = {}

    def steps(self) -> Iterator[Step]:
        waited, timer = 0, FRAME
        shown = [0] * VOICES
        playing = True
        while playing or not all(voice.free for voice in self.voices):
            waited += 1
            playing = playing and self._play_events()
            step = Step(waited, timer)
            for channel, voice in enumerate(self.voices):
                if channel in self.starts:
                    step.stops.add(channel)
                    note = self._start(voice, self.starts[channel])
                    if note:
                        step.starts[channel] = note
                        shown[channel] = note.volume
                elif not voice.free:
                    voice.advance()
                    if voice.free:
                        step.stops.add(channel)
                    elif (volume := voice.volume >> 16 & 127) != shown[channel]:
                        step.writes.append((0xA8 + 16 * channel, volume))
                        shown[channel] = volume
            self.starts.clear()
            if step.stops or step.writes:
                yield step
                waited, timer = 0, 0

    def _play_events(self) -> bool:
        """Do what is due, and return whether the song goes on."""
        self.time += self.speed
        now = self.time >> 16
        while self.ends and self.ends[0][0] <= now:
            _, number, note = self.ends.pop(0)
            if self.voices[number].note == note:
                self.voices[number].released = True
        endless = False
        while self.events[0].time <= now:
            event = self.events.pop(0)
            if event.kind == END:
                return False
            if event.kind == TEMPO:
                self.speed = speed(2 * event.channel)
            elif event.kind > TEMPO:
                raise GameError(f"unknown event {event.kind}")
            elif not endless:  # a note too short for a frame keeps others from starting
                number = self._find_voice(event.channel)
                self.starts[number] = event
                voice = self.voices[number]
                voice.end, voice.free, voice.released = event.end, False, False
                voice.segment = voice.segment._replace(then=GO_ON)
                endless = event.end <= now
                if not endless:
                    self.ends.append((event.end, number, (event.kind, event.channel)))
                    self.ends.sort(key=lambda end: end[0])
        return True

    def _find_voice(self, channel: int) -> int:
        """Return one that is free, or nearly, or else has the least left to play."""
        way = 1 if channel & 1 else -1
        order = [(channel + way * n) % VOICES for n in range(VOICES)]
        voices = self.voices
        for number in order:
            if voices[number].free:
                return number
        for number in order:
            if voices[number].stopping:
                return number
        return min(reversed(order), key=lambda number: voices[number].end)

    def _start(self, voice: Voice, event: Event) -> Start | None:
        voice.free = True
        ranges = self.instruments[event.channel]
        pitch = (event.kind - LOWEST_NOTE) * SEMITONE + ranges[0].tuning
        number = 0
        while pitch < OCTAVE and number + 1 < len(ranges):
            number += 1
            pitch += OCTAVE
        octaves = max(0, -(pitch // OCTAVE))
        pitch += octaves * OCTAVE
        if pitch >= PITCHES:
            return None
        sound = ranges[number]
        voice.note = event.kind, event.channel
        voice.start(sound.envelope)
        return Start(
            sound.name,
            sound.once // 2,
            sound.loop_name if sound.loop else SILENCE,
            sound.loop // 2 or 1,
            self.periods[pitch] << octaves,
            voice.volume >> 16,
        )


def speed(tempo: int) -> int:
    """Return how far a song gets in a frame, in units of 1/65536."""
    return (tempo * 24 << 12) // (60 * RATE) << 4


def read_score(
    data: bytes,
) -> tuple[int, list[list[Event]], list[list[Instrument]], dict[str, bytes]]:
    """Return the tempo, songs, instruments and their samples."""
    (tempo,) = struct.unpack_from(">H", data, 12)
    (count,) = struct.unpack_from(">I", data, 20)
    songs: list[list[Event]] = [[]]
    for number in range(count):
        event = Event(*struct.unpack_from(">HBBH", data, HEADER + EVENT * number))
        songs[-1].append(event)
        if event.kind == END:
            songs.append([])
    at = HEADER + EVENT * count
    instruments: list[list[Instrument]] = [[]]
    samples = {SILENCE: bytes(2)}
    while data[at : at + 4] != b"STOP":
        (size,) = struct.unpack_from(">I", data, at)
        part = data[at + 4 : at + 4 + size]
        at += 4 + size
        if not size:
            instruments.append([])
            continue
        once, loop, tuning = struct.unpack_from(">IIh", part, 4)
        segments = [
            Segment(*struct.unpack_from(">iH2b", part, ENVELOPE + SEGMENT * n))
            for n in range(SEGMENTS)
        ]
        name = f"{len(instruments) - 1}.{len(instruments[-1])}"
        sound = Instrument(name, once, loop, tuning, segments)
        instruments[-1].append(sound)
        samples[sound.name] = part[SAMPLE : SAMPLE + once]
        if loop:
            samples[sound.loop_name] = part[SAMPLE + once : SAMPLE + once + loop]
    return tempo, songs[:-1], instruments, samples


def build(files: dict[str, bytes]) -> bytes:
    player, score = files.get(PLAYER, b""), files.get(SCORE, b"")
    if hashlib.sha256(player + score).hexdigest() != SHA256:
        raise GameError("not a supported release of Wolfpack")
    image, _ = load_executable(player, 0)
    periods = struct.unpack_from(f">{PITCHES}H", image, PERIODS)
    tempo, songs, instruments, samples = read_score(score)
    # A song starts with its first event, but the first one at time zero
    starts = [0, *(song[0].time for song in songs[1:])]
    steps = [
        Player(tempo, start, song, instruments, periods).steps()
        for start, song in zip(starts, songs, strict=True)
    ]
    return build_module(Credits("Wolfpack", "Wolfpack", AUTHOR, 1990), steps, samples)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        module = build(dict(adf_tree(next(read_disks(source)))))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: damaged game data ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, source, "wolfpack", SONGS)
    print(f"{target}: {len(module)} bytes, {len(SONGS)} subsongs")
    for n, name in enumerate(SONGS, 1):
        print(f"{n:3}  {name}")


if __name__ == "__main__":
    main()
