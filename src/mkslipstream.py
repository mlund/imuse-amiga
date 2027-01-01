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
"""Rip the music of Slip Stream (Amiga, 1989) so it can be played in UADE.

usage: mkslipstream.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (1629). OUTFILE is a DeliTracker custom module. By convention its
name ends in .cus.

The song is a Sonix score in a form of the game's own, joined with its instruments. The
game's player needs the system. So this script works out the notes by its rules, and the
module has a small player for those.

The licence above covers this script, not the music it extracts.
"""

import struct
import sys
import zipfile
import zlib
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

from amigadisk import GameError, adf_tree, read_disks
from amigahunk import load_executable
from custom import PAL_CLOCK
from gameinfo import write_info
from steps import Credits, Start, Step, build_module

CREDITS = Credits("UnknownQuantity", "Slip Stream", "unknown", 1989)  # as in the song
PROGRAM, MUSIC = "slipstream", "music"
CONTENTS = 0xE53AEDC1  # CRC of these files

# In the music's file
INSTRUMENTS, SONG = (0x190, 0x5B4E, 0xA904), 0x105FA
INSTRUMENT_HEADER, SONG_HEADER = 0x36, 0x34
LENGTHS, OCTAVES = 0x26, 0x34  # in an instrument

# Tables in the game's program
REPEATS, DURATIONS, PITCHES = 0x7D7C, 0x7DEE, 0x7E6E
PLACES = 5  # for an instrument's octaves, the lowest first

# Score events, and what a note's second byte has besides its length
REST, INSTRUMENT, END = 0x80, 0x81, 0xFF
CHORD, TIED = 0x80, 0x40
OTHER_EVENTS = {0x83, 0x87}  # the game skips these

CHANNELS = (0, 3, 1, 2)  # of the tracks, by the order the game asks for them
FRAME = PAL_CLOCK // 50


class Octave(NamedTuple):
    """What plays it. Lengths are in bytes."""

    name: str
    attack: int
    loop: int


def read_files(source: Path) -> dict[str, bytes]:
    files = dict(adf_tree(next(read_disks(source))))
    names = (PROGRAM, MUSIC)
    if zlib.crc32(b"".join(files.get(name, b"") for name in names)) != CONTENTS:
        raise GameError("not a supported release")
    return {name: files[name] for name in names}


def build(files: dict[str, bytes]) -> tuple[bytes, list[Step]]:
    program = bytes(load_executable(files[PROGRAM], 0)[0])
    music = files[MUSIC]
    samples = {"silence": bytes(4)}
    octaves = [read_octaves(program, music, at, samples) for at in INSTRUMENTS]
    steps = make_steps(program, music, octaves)
    notes = [note for step in steps for note in step.starts.values()]
    used = {name for note in notes for name in (note.sample, note.loop)}
    samples = {name: data for name, data in samples.items() if name in used}
    return build_module(CREDITS, [steps], samples), steps


def read_octaves(
    program: bytes, music: bytes, start: int, samples: dict[str, bytes]
) -> list[Octave]:
    """Add an instrument's samples, and return what plays each octave.

    The game has five places. It fills them from the highest down, and what is over
    repeats the last one.
    """
    attack, loop = struct.unpack_from(">2I", music, start + LENGTHS)
    octaves = music[start + OCTAVES]
    at = start + INSTRUMENT_HEADER
    repeats = program[REPEATS + octaves]
    places = []
    while len(places) < octaves:
        name = f"{start:x} at {at:x}"
        samples[name] = music[at : at + attack + loop]
        if loop:
            samples[f"{name} loop"] = music[at + attack : at + attack + loop]
        places.append(Octave(name, attack, loop))
        if len(places) > repeats:
            at += attack + loop
            attack, loop = 2 * attack, 2 * loop
    places += places[-1:] * (PLACES - len(places))
    return places[::-1]


def make_steps(
    program: bytes, music: bytes, instruments: list[list[Octave]]
) -> list[Step]:
    tempo, volume, tracks = struct.unpack_from(">H2B", music, SONG)
    speed, rest = divmod(tempo >> 7, 15)
    speed += (rest > 7) + 1  # the game counts down to 0, and that too
    frames: dict[int, Step] = {}
    at, last = SONG + SONG_HEADER, 0
    for track, channel in zip(range(tracks), CHANNELS, strict=True):
        size = struct.unpack_from(">I", music, at)[0]
        events = music[at + 4 : at + size]
        at += size
        for frame, note in _play_track(program, events, instruments, track, speed):
            step = frames.setdefault(frame, Step(0))
            step.stops.add(channel)
            step.starts.pop(channel, None)
            if note:
                octave, period = note
                step.starts[channel] = _start(octave, period, volume >> 1)
            last = max(last, frame)

    steps, before = [], 0
    for frame in sorted(frames):
        steps.append(frames[frame])
        steps[-1].wait, before = frame - before, frame
    steps[0].wait, steps[0].timer = 1, FRAME
    return steps


def _play_track(
    program: bytes,
    events: bytes,
    instruments: list[list[Octave]],
    track: int,
    speed: int,
) -> Iterator[tuple[int, tuple[Octave, int] | None]]:
    """Yield the frames in which the channel stops, and the note it then starts."""
    instrument, tied, ticks = track, False, 0
    pairs = zip(events[::2], events[1::2], strict=True)
    for event, value in pairs:
        if event == END:
            yield ticks // speed, None
            return
        if event == INSTRUMENT:
            instrument = value
        elif event <= REST:
            if value & CHORD:
                raise GameError("chords are not supported")
            if not tied:
                octaves = instruments[instrument]
                yield ticks // speed, _find_note(program, event, octaves)
            tied = event != REST and bool(value & TIED)
            at = DURATIONS + 2 * (value & 0x3F)
            ticks += struct.unpack_from(">H", program, at)[0]
        elif event not in OTHER_EVENTS:
            raise GameError(f"unknown event {event:#x}")
    raise GameError("a track has no end")


def _find_note(
    program: bytes, pitch: int, octaves: list[Octave]
) -> tuple[Octave, int] | None:
    if pitch == REST:
        return None
    period, place = struct.unpack_from(">2H", program, PITCHES + 4 * pitch)
    return octaves[place // 16], period


def _start(octave: Octave, period: int, volume: int) -> Start:
    loop = (f"{octave.name} loop", octave.loop // 2) if octave.loop else ("silence", 1)
    return Start(octave.name, octave.attack // 2, *loop, period, volume)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        module, _ = build(read_files(source))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, source, "slipstream", ["UnknownQuantity"], program=PROGRAM)
    print(f"{target}: {len(module)} bytes, 1 song")


if __name__ == "__main__":
    main()
