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
"""Rip the theme songs of Tracers.

usage: mktracers.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (2990). OUTFILE is a DeliTracker custom module. By convention its
name ends in .cus.

The themes are drum patterns for eight sounds, which the game gives to the system's
audio device to share out among four channels. So this script does the sharing by the
device's rules, and the module has a small player for the result.

The licence above is for this script only. The music and samples stay with their owners.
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
from gameinfo import write_info
from steps import DEFAULT_TIMER, Credits, Start, Step, build_module

PROGRAM, SOUNDS = "tracers", "tracers.8svx.cat"
CONTENTS = 0x54F7956A  # CRC of these files
CREDITS = Credits("Tracers", "Tracers", "unknown", 1988)

# Places in the program
SONGS, SONG_COUNT = 0x10456, 16  # name, pattern, length
DRUMS, DRUM_COUNT = 0x10516, 8  # the bit for each in a pattern, and its sound
PLAY_STEP = 0x6002

# 80 ms, the time of a step on the level where the game starts. Higher levels are faster
STEP_FRAMES = 4
SOUND_CLOCK = 3546895  # of a European Amiga
RATE_TO_PERIOD = 3579545  # the game's number, for an American one
SILENCE = "silence"


class Sound(NamedTuple):
    name: str
    volume: int
    channels: tuple[int, ...]  # in the order to try them
    priority: int


def chunks(data: bytes, at: int) -> Iterator[tuple[bytes, bytes]]:
    while at < len(data):
        size = struct.unpack_from(">I", data, at + 4)[0]
        yield data[at : at + 4], data[at + 8 : at + 8 + size]
        at += 8 + size + size % 2


def read_samples(catalogue: bytes) -> dict[str, tuple[int, bytes]]:
    """Return the rate and the sample of each sound."""
    samples = {}
    for _, form in chunks(catalogue, 12):
        parts = dict(chunks(form, 4))
        rate = struct.unpack_from(">H", parts[b"VHDR"], 12)[0]
        # The program's own names differ in case
        samples[_text(parts[b"FNAM"]).lower()] = rate, parts[b"BODY"]
    return samples


def _text(data: bytes) -> str:
    return data.split(b"\0", 1)[0].decode("ascii")


def _longs(image: bytes, at: int, count: int) -> tuple[int, ...]:
    return struct.unpack_from(f">{count}i", image, at)


def read_drums(image: bytes) -> dict[int, Sound]:
    """Return the sounds by their bit, in the order the game starts them."""
    drums = {}
    for number in range(DRUM_COUNT):
        bit, at = _longs(image, DRUMS + 8 * number, 2)
        name, _, _, volume, flags, priority = _longs(image, at, 6)
        # Left or right first; the other side will do as well
        channels = (3, 0, 2, 1) if flags & 2 else (2, 1, 3, 0)
        drums[bit] = Sound(_text(image[name:]).lower(), volume, channels, priority)
    return drums


def play(
    pattern: bytes, drums: dict[int, Sound], samples: dict[str, tuple[int, bytes]]
) -> Iterator[Step]:
    """Play a pattern once; the game repeats it."""
    playing: dict[int, tuple[Sound, float]] = {}  # by channel, with the time of its end
    wait = 0
    for now, hits in enumerate(pattern):
        playing = {c: note for c, note in playing.items() if note[1] > now}
        step = Step(wait, DEFAULT_TIMER)
        for bit, sound in drums.items():
            if not hits & bit:
                continue
            for channel in [c for c, note in playing.items() if note[0] is sound]:
                del playing[channel]
                step.stops.add(channel)
            channel = _find_channel(sound, playing)
            if channel is None:
                continue
            rate, sample = samples[sound.name]
            period = RATE_TO_PERIOD // rate
            length = len(sample) // 2
            step.stops.add(channel)
            step.starts[channel] = Start(
                sound.name, length, SILENCE, 1, period, sound.volume
            )
            seconds = len(sample) * period / SOUND_CLOCK
            playing[channel] = sound, now + seconds * 50 / STEP_FRAMES
        if step.stops:
            yield step
            wait = 0
        wait += STEP_FRAMES
    yield Step(wait, DEFAULT_TIMER)


def _find_channel(sound: Sound, playing: dict[int, tuple[Sound, float]]) -> int | None:
    """Return a free channel, or else the one with the least important sound.

    A sound never takes the channel of one as important as itself.
    """
    free = [channel for channel in sound.channels if channel not in playing]
    if free:
        return free[0]
    channel = min(sound.channels, key=lambda channel: playing[channel][0].priority)
    return channel if playing[channel][0].priority < sound.priority else None


def read_game(source: Path) -> tuple[bytes, bytes]:
    files = {}
    for disk in read_disks(source):
        files |= dict(adf_tree(disk))
    if any(name not in files for name in (PROGRAM, SOUNDS)):
        raise GameError("not a supported game")
    program, catalogue = files[PROGRAM], files[SOUNDS]
    if zlib.crc32(program + catalogue) != CONTENTS:
        raise GameError("not a supported release")
    return program, catalogue


def perform(program: bytes, catalogue: bytes) -> dict[str, list[Step]]:
    """Return the songs by name."""
    image = bytes(load_executable(program, 0)[0])
    drums, samples = read_drums(image), read_samples(catalogue)
    songs = {}
    for number in range(SONG_COUNT):
        name, at, length = _longs(image, SONGS + 12 * number, 3)
        pattern = image[at : at + length]
        if any(pattern):  # one is silent, for those who want no drums
            songs[_text(image[name:])] = list(play(pattern, drums, samples))
    return songs


def build(songs: dict[str, list[Step]], catalogue: bytes) -> bytes:
    used = {
        n.sample for song in songs.values() for s in song for n in s.starts.values()
    }
    samples = {
        name: sample
        for name, (_, sample) in read_samples(catalogue).items()
        if name in used
    }
    return build_module(CREDITS, songs.values(), samples | {SILENCE: bytes(2)})


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        program, catalogue = read_game(source)
        songs = perform(program, catalogue)
        module = build(songs, catalogue)
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, source, "tracers", songs, play=PLAY_STEP, songs_at=SONGS)
    print(f"{target}: {len(module)} bytes, {len(songs)} songs")


if __name__ == "__main__":
    main()
