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
"""Build a DeliTracker/UADE custom module from Gunship for the Amiga.

usage: mkgunship.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (0658 or 1489). OUTFILE is a custom module; by convention its
name ends in .cus.

The game plays its sounds through the system, which a module can't do, so this script
works out the notes by the rules of the game's player.

The licence above covers this script only, not the game's music in OUTFILE.
"""

import hashlib
import struct
import sys
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks
from amigahunk import load_executable
from custom import PAL_CLOCK
from gameinfo import write_info
from steps import Credits, Start, Step, build_module

PROGRAM = "titlmule"
# Where each release keeps the first voice, with the program's hunks laid out from 0
RELEASES = {
    "9d8b16884ae8b9c5f9e9d5af21bab1125a48201937c33fd901af47c9bb56ed9a": 0x73BC,
    "b5c5eff99fa5dc11211b3f2e9a79329a18b0157d6bb60f2d40facf97ebac0d58": 0x7930,
}
# Voices by channel, counted from the first. The game draws the title, then flies in.
SONGS = {
    "title": {0: 0x330, 1: 0x580, 2: 0x688, 3: 0xAD8},
    "MicroProse logo": {3: 0, 1: 0x168, 2: 0x228},
}
SOUNDS = {
    3: "rotor",
    4: "beep",
    6: "klbass",
    7: "horn4",
    8: "eguitar",
    10: "string",
}

FRAME = round(PAL_CLOCK / 60) - 1  # the game counts 60 frames a second, as on NTSC
REST, END, VOLUME, NO_FADE, FADE = -11, -10, -9, -8, -7
INSTRUMENT, LOOP_START, LOOP = -4, -2, -1
SHORTEST_PERIOD = 124
SILENCE = "silence"
VOICE = 276  # numbers in the longest voice
AUTHOR = "Ken Lagace"


@dataclass
class Voice:
    events: tuple[int, ...]
    at: int = 0
    loop_start: int = 0
    loops: int = 0  # left to play
    instrument: int = 0
    period: int = 0  # none in a rest
    volume: int = 0
    fade: int = 0  # added to the volume in each frame
    wait: int = 1
    over: bool = False


def play_frame(voice: Voice) -> tuple[bool, int, int] | None:
    """Return whether a note starts, its period and volume. None is a rest."""
    if voice.over:
        return None
    voice.wait -= 1
    starts = not voice.wait
    if starts:
        _read_note(voice)
    if not voice.period:
        return None
    voice.volume = voice.volume + voice.fade & 63  # wraps around, in the game too
    return starts, max(voice.period, SHORTEST_PERIOD), voice.volume


def _read_note(voice: Voice) -> None:
    while (event := voice.events[voice.at]) < 0:
        value = voice.events[voice.at + 1]
        voice.at += 1 if event in (NO_FADE, LOOP_START) else 2
        if event == REST:
            voice.period, voice.fade, voice.wait = 0, 0, value
            return
        if event == END:
            voice.period, voice.over = 0, True
            return
        if event == VOLUME:
            voice.volume = value
        elif event == NO_FADE:
            voice.fade = 0
        elif event == FADE:
            voice.fade = value
        elif event == INSTRUMENT:
            voice.instrument = value
        elif event == LOOP_START:
            voice.loop_start = voice.at
        elif event == LOOP:
            voice.loops = voice.loops - 1 if voice.loops else value
            if voice.loops:
                voice.at = voice.loop_start
            else:
                voice.loop_start = voice.at
        else:
            raise GameError(f"unknown event {event}")
    voice.period = event
    voice.wait = voice.events[voice.at + 1]
    voice.at += 2


def perform(voices: dict[int, Voice], lengths: dict[int, int]) -> Iterator[Step]:
    waited, timer = 0, FRAME
    shown: dict[int, tuple[int, int]] = {}
    while shown or not all(voice.over for voice in voices.values()):
        waited += 1
        step = Step(waited, timer)
        for channel, voice in voices.items():
            note = play_frame(voice)
            if note is None:
                if shown.pop(channel, None):
                    step.stops.add(channel)
                continue
            starts, *sound = note
            if starts:
                name, words = SOUNDS[voice.instrument], lengths[voice.instrument]
                step.stops.add(channel)
                step.starts[channel] = Start(name, words, SILENCE, 1, *sound)
            elif shown[channel] != tuple(sound):
                base = 0xA0 + 16 * channel
                step.writes += (base + 6, sound[0]), (base + 8, sound[1])
            shown[channel] = tuple(sound)
        if step.stops or step.writes:
            yield step
            waited, timer = 0, 0


def read_songs(program: bytes) -> dict[str, dict[int, Voice]]:
    first = RELEASES.get(hashlib.sha256(program).hexdigest())
    if not first:
        raise GameError("not a supported release of Gunship")
    image, _ = load_executable(program, 0)
    return {
        name: {
            channel: Voice(struct.unpack_from(f">{VOICE}i", image, first + at))
            for channel, at in voices.items()
        }
        for name, voices in SONGS.items()
    }


def build(files: dict[str, bytes]) -> bytes:
    songs = read_songs(files.get(PROGRAM, b""))
    samples, lengths = {SILENCE: bytes(2)}, {}
    for number, name in SOUNDS.items():
        data = files[f"{name}.wv"]
        size = int.from_bytes(data[:4])
        samples[name], lengths[number] = data[4 : 4 + size], size // 2
    steps = [perform(voices, lengths) for voices in songs.values()]
    return build_module(Credits("Gunship", "Gunship", AUTHOR, 1989), steps, samples)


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
    write_info(target, source, "gunship", SONGS)
    print(f"{target}: {len(module)} bytes, {len(SONGS)} subsongs")
    for n, name in enumerate(SONGS, 1):
        print(f"{n:3}  {name}")


if __name__ == "__main__":
    main()
