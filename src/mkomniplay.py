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
"""Rip the songs of Omni-Play Basketball.

usage: mkomniplay.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (2548). OUTFILE is a DeliTracker custom module. By convention
its name ends in .cus.

Three programs on the disks have a player each, much alike, for simple waves and a
recorded drum. So this script works out the notes by their rules, and the module has one
small player for all.

The licence above covers this script only. The songs belong to their owners.
"""

import struct
import sys
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks
from amigahunk import load_executable
from gameinfo import write_info
from smus import REST, read_score
from steps import VOLUME, Credits, Start, Step, build_module

TUNES = ("tune1.iff", "tune2.iff", "tune3.iff", "tune4.iff")
SONGS = ("theme", "title", "credits", *TUNES)
THEME, TITLES, BANNER = "comm", "title_bball", "bbann"  # the programs
DRUM = "ping_paddle"
CONTENTS = 0x5E1EADEA  # CRC of these files
CREDITS = Credits("Omni-Play Basketball", "Omni-Play Basketball", "unknown", 1989)
TIMER = 14187  # 50 Hz. The tempo of the tunes comes out right at that rate only.

# The waves of 512 bytes, then each at double the pitch and so on. In the programs they
# lie in this order with the drum last, and each is played a little beyond its end. The
# banner program has just the one, and nothing after it.
SAW, TRIANGLE, SQUARE, LONE_SAW = range(4)
WAVE, WAVE_SET, DRUM_SIZE = 512, 0x3F8, 2048
OCTAVES = 7
LENGTH_FRAMES = 4  # for a length of one
RISE, LAST_RISE = 0xBFA0, 0xC0C1  # of the triangle
DRUM_HEADER = 6


@dataclass
class Voice:
    wave: int
    notes: int  # where they are in the program: octave and number in the scale
    lengths: int  # of the notes, up to a zero
    volumes: tuple[int, int, int, int]  # at the last three frames and before
    drum: int = 0  # its length in words, in place of the longest wave


def _fade(volume: int) -> tuple[int, int, int, int]:
    return 0, volume // 3, volume * 2 // 3, volume


# The theme's volumes are those of the program after it has faded in.
THEME_VOICES = (
    Voice(SAW, 0x7488, 0x7653, (0, 11, 23, 39)),
    Voice(SAW, 0x7488, 0x7653, (0, 11, 23, 39)),
    Voice(SQUARE, 0x781E, 0x79E1, (0, 7, 15, 31)),
    Voice(TRIANGLE, 0x7BA4, 0x7F85, (0, 20, 41, 63), 512),
)
TITLE_VOICES = (
    Voice(SAW, 0x45FE, 0x462F, _fade(32)),
    Voice(SAW, 0x45FE, 0x462F, _fade(32)),
    Voice(SQUARE, 0x4660, 0x46AA, _fade(20)),
    Voice(TRIANGLE, 0x46F4, 0x472A, _fade(60), 1024),
)
CREDITS_VOICES = (
    Voice(SAW, 0x444A, 0x4484, _fade(32)),
    Voice(SAW, 0x444A, 0x4484, _fade(32)),
    Voice(SQUARE, 0x44BE, 0x44DA, _fade(20)),
    Voice(TRIANGLE, 0x44F6, 0x457A, _fade(60), 1024),
)
THEME_PERIODS, TITLE_PERIODS = 0x84E2, 0x354A

# The banner program's tables, for the tunes
TUNE_PERIODS, TUNE_LENGTHS = 0xA158, 0xA26A
TUNE_VOLUME, LENGTH = 0x84, 0x3F
UNITS, FRAMES = 0x2000, 3600
# The game plays the tunes at a volume of 5 of 64, behind the noise of a crowd.
LOUDER = 8


def _play(wave: int, octave: int, period: int, volume: int) -> Start:
    name = f"{wave} {octave}"
    length = (
        WAVE >> octave
    )  # the programs give words for bytes, so two parts are played
    return Start(name, length, name, length, period, volume)


def play_program(
    image: bytes, voices: tuple[Voice, ...], periods: int
) -> Iterator[Step]:
    """Play a song that is part of a program, until the first voice ends."""
    left, at, wait = [0] * len(voices), [0] * len(voices), 0
    while True:
        step = Step(wait, TIMER)
        for channel, voice in enumerate(voices):
            if not left[channel]:
                left[channel] = image[voice.lengths + at[channel]] * LENGTH_FRAMES
                if not left[channel]:
                    yield Step(wait, TIMER, set(range(len(voices))))
                    return
                note = image[voice.notes + at[channel]]
                at[channel] += 1
                step.stops.add(channel)
                period = struct.unpack_from(">H", image, periods + note % 16 * 2)[0]
                if period:
                    volume = voice.volumes[3]
                    start = _play(voice.wave, note // 16, period, volume)
                    if voice.drum and note < 16:
                        start = Start(
                            "drum", voice.drum, "drum", voice.drum, *start[4:]
                        )
                    step.starts[channel] = start
            elif left[channel] <= len(voice.volumes) - 1:
                volume = voice.volumes[left[channel] - 1]
                step.writes.append((VOLUME + 16 * channel, volume))
            left[channel] -= 1
        if step.stops or step.writes:
            yield step
            wait = 0
        wait += 1


def play_tune(image: bytes, score: bytes) -> Iterator[Step]:
    """Play a tune by the rules of the banner program, until the first voice's end."""
    tempo, _, tracks = read_score(score)
    speed = (tempo * UNITS >> 7) // FRAMES
    voices = [list(zip(track[::2], track[1::2], strict=True)) for track in tracks]
    left, volumes, wait = [0] * len(voices), [0] * len(voices), 0
    while voices[0]:
        step = Step(wait, TIMER)
        for channel, events in enumerate(voices):
            left[channel] -= speed
            start = None
            while left[channel] <= 0:
                event, value = events.pop(0)
                if event == TUNE_VOLUME:
                    volumes[channel] = value // 2 * LOUDER
                elif event <= REST:
                    at = TUNE_LENGTHS + (value & LENGTH) * 2
                    left[channel] += struct.unpack_from(">H", image, at)[0]
                    if event < REST:
                        octave, tone = divmod(event + 3, 12)
                        period = struct.unpack_from(
                            ">H", image, TUNE_PERIODS + tone * 2
                        )[0]
                        start = _play(
                            LONE_SAW, max(octave - 1, 0), period, volumes[channel]
                        )
            if start:
                step.starts[channel] = start
            if start or left[channel] <= speed * 2:
                step.stops.add(channel)
        if step.stops:
            yield step
            wait = 0
        wait += 1


def make_samples(drum: bytes) -> dict[str, bytes]:
    """Return what the chip plays for each wave and octave."""
    saw = bytes(i // 2 for i in range(WAVE))
    triangle, level = bytearray(), 0
    for i in range(WAVE):
        if 171 <= i < 342:
            level -= RISE
            triangle.append(level >> 16 & 0xFF)
        else:
            triangle.append(level >> 16 & 0xFF)
            level += RISE if i < 171 else LAST_RISE
    square = b"\x4b" * (WAVE // 2) + b"\xb5" * (WAVE // 2)
    pad = b"\0" * (2 * WAVE - WAVE_SET)
    sets = [
        b"".join(wave[:: 1 << octave] for octave in range(OCTAVES))
        for wave in (saw, bytes(triangle), square)
    ]
    played = drum[DRUM_HEADER:].ljust(DRUM_SIZE, b"\0")
    after = (sets[1], sets[2], played, pad)
    samples = {"drum": played}
    for wave, follows in enumerate(after):
        memory = (sets[wave % 3] + follows)[: 2 * WAVE]
        for octave in range(OCTAVES):
            samples[f"{wave} {octave}"] = memory[-(2 * WAVE >> octave) :]
    return samples


def read_files(source: Path) -> dict[str, bytes]:
    files = {}
    for disk in read_disks(source):
        files |= {name.split("/")[-1]: data for name, data in adf_tree(disk)}
    names = (THEME, TITLES, BANNER, DRUM, *TUNES)
    if zlib.crc32(b"".join(files.get(name, b"") for name in names)) != CONTENTS:
        raise GameError("not a supported release")
    return {name: files[name] for name in names}


def perform(files: dict[str, bytes]) -> list[Iterator[Step]]:
    theme, titles, banner = (
        bytes(load_executable(files[name], 0)[0]) for name in (THEME, TITLES, BANNER)
    )
    return [
        play_program(theme, THEME_VOICES, THEME_PERIODS),
        play_program(titles, TITLE_VOICES, TITLE_PERIODS),
        play_program(titles, CREDITS_VOICES, TITLE_PERIODS),
        *(play_tune(banner, files[name]) for name in TUNES),
    ]


def build(files: dict[str, bytes]) -> bytes:
    return build_module(CREDITS, perform(files), make_samples(files[DRUM]))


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
    write_info(target, source, "omniplaybasketball", list(SONGS))
    print(f"{target}: {len(module)} bytes, {len(SONGS)} songs")


if __name__ == "__main__":
    main()
