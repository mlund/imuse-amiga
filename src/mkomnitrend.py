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
"""Rip the songs of Omnitrend's Breach 2 and Rules of Engagement.

usage: mkomnitrend.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (1195 for Breach 2, 1463 or 2940 for Rules of Engagement).
OUTFILE is a DeliTracker custom module. By convention its name ends in .cus.

The games read Sonix scores, but play them by rules of their own and through the
system. So this script works out the notes by those rules, and the module has a small
player for them.

The licence above covers this script only. The songs belong to their owners.
"""

import math
import struct
import sys
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import groupby, pairwise
from pathlib import Path
from typing import NamedTuple

from amigadisk import GameError, adf_tree, read_disks, u32
from custom import PAL_CLOCK
from gameinfo import write_info
from smus import INSTRUMENT, REST, read_score
from steps import Credits, Start, Step, build_module


class Game(NamedTuple):
    key: str  # in games.json
    files: str  # both files go by this name
    songs: tuple[str, ...]
    credits: Credits


GAMES = {  # by the CRC of the files
    0x4B38D6DA: Game(
        "breach2",
        "breach2",
        ("Breach2", "Victory", "Level"),
        Credits("Breach 2", "Breach 2", "Bruce MacPherson", 1990),
    ),
    0xCE6928C0: Game(
        "rulesofengagement",
        "rules",
        ("Roetheme",),
        Credits("Rules of Engagement", "Rules of Engagement", "unknown", 1991),
    ),
}

# More score events, and what a note's second byte has besides its length
VOLUME, TEMPO = 0x84, 0x88
TIED, LENGTH = 0x40, 0x3F
WHOLE = 26880
TUPLETS = ((1, 1), (2, 3), (4, 5), (6, 7))
TEMPO_SCALE = 8929  # divided by the beats per minute: microseconds per unit of length
DEFAULT_VOLUME, FULL_VOLUME = 60, 64

NAME_SIZE = 15  # in the list of instruments
OCTAVES = 8  # that the game has room for, per instrument
TOP_OCTAVE = 9
# The pitches of the octave from note 108 up, in tenths of a hertz, as the games have
# them: the C sharp is too high.
TOP, TOP_PITCHES = 108, (41860, 44540, 46986, 49780, 52740, 55860)
TOP_PITCHES += (59200, 62720, 66448, 70400, 74586, 79022)
CLOCK = 35468950  # PAL, in tenths of a hertz
LONGEST_TICK = 3546  # timer cycles. A new tempo starts one old tick late.


@dataclass
class Sound:
    """An instrument, whose file has a recording for each octave, the highest first."""

    name: str
    attack: int  # bytes in the highest octave, as is the next
    loop: int
    octaves: int
    highest: int  # octave recorded
    periods: list[int]
    data: bytes

    def play(self, note: int, volume: int) -> Start:
        """Start the octave's recording. One with no loop repeats as a whole."""
        place = TOP_OCTAVE - note // 12
        if not 0 <= place < OCTAVES:
            raise GameError("a note is out of range")
        attack, loop = self._sizes(place)
        name = f"{self.name} {place}"
        part = f"{name} loop" if self.attack and self.loop else name
        return Start(
            name,
            (attack or loop) // 2,
            part,
            (loop or attack) // 2,
            self.periods[note % 12],
            min(volume, FULL_VOLUME),
        )

    def samples(self) -> Iterator[tuple[str, bytes]]:
        for place in range(OCTAVES):
            attack, loop = self._sizes(place)
            at = (self._scale(place) - 1) * (self.attack + self.loop)
            if attack:
                yield f"{self.name} {place}", self.data[at : at + attack]
            if loop:
                part = " loop" if attack else ""
                at += attack
                yield f"{self.name} {place}{part}", self.data[at : at + loop]

    def _sizes(self, place: int) -> tuple[int, int]:
        return self.attack * self._scale(place), self.loop * self._scale(place)

    def _scale(self, place: int) -> int:
        """Return how much longer a recording is. Notes out of reach use the nearest."""
        first = TOP_OCTAVE - self.highest
        return 1 << min(max(place - first, 0), self.octaves - 1)


def read_sound(name: str, data: bytes) -> Sound:
    chunks, at = {}, 12
    while at + 8 <= len(data):
        size = u32(data, at + 4)
        chunks[data[at : at + 4]] = data[at + 8 : at + 8 + size]
        at += 8 + size + size % 2
    attack, loop, cycle, rate, octaves = struct.unpack_from(">3IHB", chunks[b"VHDR"])
    # The note of the highest octave when played at its own rate, by the games' own sums
    pitch, octave = rate // cycle * 10, 0
    while pitch > 535 << octave:
        octave += 1
    limit, note = (275 << octave) * 103 // 100, octave * 12 + 21
    for _ in range(11):
        if pitch <= limit:
            break
        limit, note = limit * 106 // 100, note + 1
    highest = note // 12
    above = 1 << max(0, TOP // 12 - highest)
    periods = [CLOCK * above // top // cycle for top in TOP_PITCHES]
    return Sound(name, attack, loop, octaves, highest, periods, chunks[b"BODY"])


class Event(NamedTuple):
    time: int  # microseconds
    voice: int
    unit: int  # microseconds per unit of length
    start: Start | None  # or silence


def _length(byte: int) -> int:
    times, parts = TUPLETS[byte >> 4 & 3]
    return (WHOLE >> (byte & 7)) * (3 if byte & 8 else 2) * times // (2 * parts)


def _play_voice(
    number: int, track: bytes, sounds: list[Sound], unit: int
) -> Iterator[Event]:
    """Yield what a voice does. Each has its own timer, and a channel to itself."""
    sound, volume, time = sounds[number], DEFAULT_VOLUME, 0
    events = zip(track[::2], track[1::2], strict=True)
    for event, value in events:
        if event == INSTRUMENT and value < len(sounds):
            sound = sounds[value]
        elif event == VOLUME:
            volume = value
        elif event == TEMPO:
            unit = TEMPO_SCALE // (value * 15 // 14)
        elif event <= REST:
            start = sound.play(event, volume) if event < REST else None
            if start and not time:  # the games lose the attack of a voice's first note
                start = start._replace(sample=start.loop, length=start.loop_length)
            yield Event(time, number, unit, start)
            time += _length(value & LENGTH) * unit
            length = value
            while length & TIED:
                _, length = next(events)
                time += _length(length & LENGTH) * unit
    yield Event(time, number, unit, None)


def perform(score: bytes, instruments: dict[str, Sound]) -> Iterator[Step]:
    tempo, names, tracks = read_score(score)
    sounds = [instruments[name] for _, name in sorted(names.items())]
    unit = TEMPO_SCALE // (tempo >> 7)
    events = []
    for number, track in enumerate(tracks):
        events += _play_voice(number, track, sounds, unit)
    events.sort(key=lambda event: (event.time, event.voice))

    steps = []
    for time, group in groupby(events, lambda event: event.time):
        now = list(group)
        step = Step(0)
        for event in now:
            step.stops.add(event.voice)
            if event.start:
                step.starts[event.voice] = event.start
        steps.append((time, now[0].unit, step))
    return _set_timers(steps)


def _set_timers(steps: list[tuple[int, int, Step]]) -> Iterator[Step]:
    """Give every stretch of one tempo a tick that fits all its steps."""
    waits = [b[0] - a[0] for a, b in pairwise(steps)] + [0]
    timed = list(zip(steps, waits, strict=True))
    before = 0
    for _, group in groupby(timed, lambda item: item[0][1]):
        stretch = list(group)
        tick = math.gcd(*(wait for _, wait in stretch))
        parts = tick * PAL_CLOCK // 1_000_000 // LONGEST_TICK + 1
        timer = round(tick * PAL_CLOCK / 1_000_000 / parts) - 1
        for (_, _, step), wait in stretch:
            step.wait, step.timer = before, max(timer, 0)
            before = wait // tick * parts if tick else 0
            yield step


def read_offsets(data: bytes, at: int) -> list[bytes]:
    """Return the parts of a file, which starts with their number."""
    count = struct.unpack_from(">H", data)[0]
    starts = struct.unpack_from(f">{count}I", data, at)
    return [data[start : start + 8 + u32(data, start + 4)] for start in starts]


def read_sounds(data: bytes) -> dict[str, Sound]:
    count = struct.unpack_from(">H", data)[0]
    names = [data[2 + NAME_SIZE * i :].split(b"\0")[0] for i in range(count)]
    files = read_offsets(data, 2 + NAME_SIZE * count)
    sounds = {}
    for raw, file in zip(names, files, strict=True):
        name = raw.decode("ascii").lower()
        sounds[name] = read_sound(name, file)
    return sounds


def read_files(source: Path) -> tuple[Game, bytes, bytes]:
    files = dict(adf_tree(next(read_disks(source))))
    for contents, game in GAMES.items():
        score, sounds = (files.get(game.files + end, b"") for end in (".mus", ".ins"))
        if zlib.crc32(score + sounds) == contents:
            return game, score, sounds
    raise GameError("not a supported release")


def build(game: Game, scores: bytes, instruments: bytes) -> bytes:
    sounds = read_sounds(instruments)
    songs = (perform(score, sounds) for score in read_offsets(scores, 2))
    samples = {k: v for sound in sounds.values() for k, v in sound.samples()}
    return build_module(game.credits, songs, samples)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        game, *files = read_files(source)
        module = build(game, *files)
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, source, game.key, list(game.songs))
    print(f"{target}: {len(module)} bytes, {len(game.songs)} songs")


if __name__ == "__main__":
    main()
