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
"""Rip the music of UMS II - Nations at War (Amiga, 1991) so it can be played in UADE.

usage: mkums2.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (2137). OUTFILE is a DeliTracker custom module. By convention its
name ends in .cus.

The songs are in the format of Sonix, but have plain 8SVX sounds, which it cannot play.
The game plays them with a program of its own, which needs the system. So this script
works out the notes by its rules, and the module has a small player for those.

The licence above covers this script, not the music it extracts.
"""

import math
import struct
import sys
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from amigadisk import GameError, adf_tree, read_disks
from gameinfo import write_info
from smus import INSTRUMENT, REST, read_score
from steps import Credits, Start, Step, build_module

CREDITS = Credits("UMS II", "UMS II - Nations at War", "David Craft", 1991)
SONGS = {"alex.smus": "Alexander", "napoleon.smus": "Napoleon"}
SONGS |= {"overlord.smus": "Overlord"}
CONTENTS = 0x4389EE00

# More score events, and what a note's second byte has besides its length
VOLUME, TEMPO = 0x84, 0x88
CHORD, TIED, DOTTED = 0x80, 0x40, 8
LOUDEST = 128  # SHDR has it as 127. All songs do
WHOLE = 26880

# The program counts a fast timer with a slow one, and sets the fast one to the tempo.
TEMPO_TIMER, TEMPO_TIMER_LATER = 818182, 6392

PERIODS = (214, 202, 190, 180, 170, 160, 151, 142, 134, 127, 120, 113)
OCTAVES = 11
NTSC_CLOCK = 3579545


class Recording(NamedTuple):
    """What plays an octave. Lengths are in words."""

    at: int
    attack: int
    loop: int
    shift: int  # of the periods


@dataclass
class Sound:
    name: str
    data: bytes
    octaves: list[Recording]  # from the top of the keyboard

    def play(self, note: int, volume: int) -> Start:
        at, attack, loop, shift = self.octaves[OCTAVES - 1 - note // 12]
        period = PERIODS[note % 12] << shift
        # A sound without a loop starts over, so a long note repeats it.
        again, size = (
            (at + 2 * attack, loop) if attack and loop else (at, attack or loop)
        )
        names = (f"{self.name} {at & ~1}", f"{self.name} {again & ~1}")
        return Start(names[0], attack or loop, names[1], size, period, volume)

    def samples(self) -> Iterator[tuple[str, bytes]]:
        for at, attack, loop, _ in self.octaves:
            for part, length in ((at, attack), (at + 2 * attack, loop)):
                start = part & ~1  # the sound chip has no odd addresses
                yield f"{self.name} {start}", self.data[start : start + 2 * length]


def read_sound(name: str, data: bytes) -> Sound:
    at = data.index(b"VHDR") + 8
    attack, loop, cycle, rate, count = struct.unpack_from(">3IHB", data, at)
    at = data.index(b"BODY") + 8
    pitch = rate // (cycle or 8) >> 3
    base = pitch.bit_length() - 1
    period, limit = NTSC_CLOCK // rate, PERIODS[0]
    if period <= limit:
        base -= 1
    while period > 2 * limit:
        base, limit = base + 1, 2 * limit
    # Notes outside the recorded octaves use the nearest one.
    start, size = 0, attack + loop
    attack_words, loop_words = attack >> 1, loop >> 1
    octaves = [Recording(0, attack_words, loop_words, 0)] * (OCTAVES - 1 - base)
    for octave in range(count):
        if octave:
            start, size = start + size, 2 * size
            attack_words, loop_words = 2 * attack_words, 2 * loop_words
        octaves.append(Recording(start, attack_words, loop_words, 1))
    shift = 2
    while len(octaves) < OCTAVES:
        octaves.append(Recording(start, attack_words, loop_words, shift))
        shift += 1 if loop else 0
    return Sound(name, data[at:] + b"\0\0", octaves)


class Event(NamedTuple):
    time: int
    length: int
    voice: int
    sound: int = 0
    note: int = -1  # less for a rest
    volume: int = 0
    held: bool = False  # by a tie before it
    timer: int = 0


def _length(byte: int) -> int:
    length = WHOLE >> (byte & 7)
    if parts := byte >> 4 & 3:
        length = 2 * length // (2 * parts + 1)
    return length + length // 2 if byte & DOTTED else length


def read_events(tracks: list[bytes]) -> list[Event]:
    events, tied = [], False
    for voice, track in enumerate(tracks):
        time, sound, volume = 0, voice, LOUDEST // 2
        for event, value in zip(track[::2], track[1::2], strict=True):
            if event <= REST:
                if value & CHORD:
                    raise GameError("a song has chords")
                length, note = _length(value), event if event < REST else -1
                events.append(Event(time, length, voice, sound, note, volume, tied))
                time, tied = time + length, bool(value & TIED)
            elif event == INSTRUMENT:
                sound = value
            elif event == VOLUME:
                volume = (value + 1) // 2
            elif event == TEMPO:
                timer = TEMPO_TIMER_LATER // value
                events.append(Event(time, 0, voice, timer=timer))
    return sorted(events)


def perform(score: bytes, sounds: list[Sound]) -> Iterator[Step]:
    tempo, _, tracks = read_score(score)
    events = read_events(tracks)
    end = max(event.time + event.length for event in events)
    times = sorted({event.time for event in events} | {end})
    tick = math.gcd(*times)
    timers = {event.time: event.timer for event in events if event.timer}
    timer, last = TEMPO_TIMER // tempo, 0
    for time, after in zip(times, (*times[1:], end), strict=True):
        # The program reads ahead, so a new tempo starts one step early.
        timer = timers.get(after, timers.get(0, timer) if not time else timer)
        step = Step((time - last) // tick, (timer + 1) * tick - 1)
        for event in (e for e in events if e.time == time and not e.timer):
            if not event.held:
                step.stops.add(event.voice)
                if event.note >= 0:
                    sound = sounds[event.sound]
                    step.starts[event.voice] = sound.play(event.note, event.volume)
        if time == end:
            step.stops = set(range(len(tracks)))
        yield step
        last = time


def read_songs(source: Path) -> list[tuple[bytes, list[Sound]]]:
    """Return each song and its sounds. Each scenario has a disk with its own."""
    songs, check = [], 0
    for disk, files in enumerate(dict(adf_tree(data)) for data in read_disks(source)):
        for score in (files[name] for name in SONGS if name in files):
            names = read_score(score)[1]
            check = zlib.crc32(score, check)
            sounds = []
            for number in sorted(names):
                name = names[number]
                check = zlib.crc32(files[name], check)
                sounds.append(read_sound(f"{disk} {name}", files[name]))
            songs.append((score, sounds))
    if check != CONTENTS:
        raise GameError("not a supported release")
    return songs


def build(source: Path) -> bytes:
    songs, samples = read_songs(source), {}
    for name, data in (x for _, s in songs for sound in s for x in sound.samples()):
        if len(data) > len(samples.get(name, b"")):
            samples[name] = data
    return build_module(CREDITS, (perform(*song) for song in songs), samples)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        module = build(source)
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, source, "ums2", list(SONGS.values()))
    print(f"{target}: {len(module)} bytes, {len(SONGS)} songs")


if __name__ == "__main__":
    main()
