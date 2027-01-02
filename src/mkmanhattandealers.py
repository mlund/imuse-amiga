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
"""Build a DeliTracker custom module with the music of Manhattan Dealers for the Amiga.

usage: mkmanhattandealers.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (0353). OUTFILE is a DeliTracker custom module. By convention its
name ends in .cus.

The game's program is encrypted in many layers, and its player imitates the sound chip
of the Atari ST. So this script works out the notes by the player's rules, and the
module has a small player for those. The player's tables are here, as read from its
memory.

The licence above covers this script, not the music.
"""

import sys
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from itertools import count
from pathlib import Path
from typing import NamedTuple

from amigadisk import GameError, adf_tree, read_disks
from gameinfo import write_info
from steps import Credits, Start, Step, build_module

MUSIC, MUSIC_CRC = "street.oo", 0x9496B8BC
CREDITS = Credits("Manhattan Dealers", "Manhattan Dealers", "", 1988)

# The fourth channel is the clock: it plays two silent bytes, over and over
CLOCK_PERIOD = 0x45E9
TIMER = CLOCK_PERIOD * 2 // 5  # five of its clocks to one of a CIA timer
SQUARE = bytes((0x92, 0x6E))


class Song(NamedTuple):
    """A song, and how the game starts it."""

    name: str
    at: int
    loudest: int
    fade_in: int  # ticks, less 16
    speed: int


SONGS = (
    Song("title", 0x43FB, 9, 200, 5),
    Song("song 2", 0x3F5A, 12, 50, 5),
    Song("song 3", 0x2C9C, 7, 50, 4),
    Song("song 4", 0x39CB, 9, 50, 5),
)
SONG_HEADER = 3
ENDLESS = 100  # so many repeats stand for no end
VOICES, FULL = 3, 15
VOLUMES = (0, 1, 1, 1, 2, 2, 3, 3, 3, 4, 5, 6, 8, 14, 36, 64)
LENGTHS = (1, 1, 1, 1, 2, 2, 2, 3, 3, 4, 6, 6, 8, 12, 12, 16, 24, 24, 32, 48, 48, 0)
PERIODS = (
    55930,
    52640,
    49715,
    47099,
    43653,
    41622,
    38908,
    37286,
    35093,
    32541,
    30858,
    29340,
    27534,
    25938,
    24517,
    23243,
    21826,
    20572,
    19454,
    18451,
    17376,
    16270,
    15429,
    14551,
    13767,
    12969,
    12258,
    11546,
    10913,
    10286,
    9727,
    9178,
    8646,
    8135,
    7681,
    7275,
    6857,
    6461,
    6108,
    5754,
    5440,
    5128,
    4850,
    4577,
    4312,
    4067,
    3840,
    3630,
)
PERIODS += (
    3422,
    3230,
    3049,
    2877,
    2715,
    2564,
    2421,
    2285,
    2156,
    2033,
    1920,
    1815,
    1711,
    1615,
    1524,
    1438,
    1357,
    1282,
    1210,
    1142,
    1077,
    1016,
    960,
    906,
    855,
    807,
    761,
    719,
    678,
    640,
    604,
    567,
    538,
    508,
    479,
    452,
    427,
    403,
    380,
    359,
    339,
    320,
    302,
    285,
    269,
    254,
    239,
    226,
)
# How loudness changes: how much, every how many ticks, and how many times. The songs
# use only these; others have noise, or are for effects.
ENVELOPES = {
    2: ((15, 2, 1), (-1, 14, 15)),
    3: ((15, 2, 1), (-1, 8, 15)),
    13: ((15, 2, 1), (0, 160, 2)),
    14: ((15, 2, 1), (0, 160, 2), (-1, 8, 15)),
}
LAST_ENVELOPE = ((0, 56, 6),)

OCTAVE = 12
END, SKIP_TWO, SET_SPEED, SKIP_NONE, TRANSPOSE = 0xFF, 0x80, 0x81, 0x82, 0x83
SKIP_TWO_MORE, REPEAT, REPEAT_END = 0x84, 0x85, 0x86
SIZES = {SKIP_TWO: 2, SET_SPEED: 1, SKIP_NONE: 0, TRANSPOSE: 1}
SIZES |= {SKIP_TWO_MORE: 2, REPEAT: 1, REPEAT_END: 0}
ANOTHER_STAFF, TIED = 0x20, 0x40  # flags of an event; its low bits are the instrument
ACCIDENTAL, FLAT, LENGTH = 0x80, 0x40, 0x1F

PERIOD, VOLUME, DMA, DMA_ON = 0xA6, 0xA8, 0x96, 0x8200


@dataclass
class Voice:
    left: int = 0  # of the note's length
    new: bool = False
    used: bool = False
    period: int = 0
    loudness: int = 0
    change: int = 0
    every: int = 0
    wait: int = 0  # ticks until the next change
    times: int = 0
    envelope: Iterator = field(default_factory=lambda: iter(()))
    fading: bool = False
    starting: bool = False

    def start(self, instrument: int, period: int) -> None:
        self.used = self.fading = self.starting = True
        self.period = period
        self.loudness = self.change = 0
        self.wait = self.times = 1
        self.envelope = iter(ENVELOPES.get(instrument & LENGTH, LAST_ENVELOPE))

    def advance(self) -> bool:
        """Change the loudness when it's time. Return whether it was."""
        if not self.fading:
            return False
        self.wait -= 1
        if self.wait:
            return False
        self.loudness = min(max(self.loudness + self.change, 0), FULL)
        self.times -= 1
        if not self.times:
            following = next(self.envelope, None)
            self.fading = following is not None
            self.change, self.every, self.times = following or (0, 0, 0)
        self.wait = self.every
        return True


class Player:
    def __init__(self, music: bytes, song: Song) -> None:
        self.song = song
        self.score, self.at = music[song.at + SONG_HEADER :], 0
        self.voices = [Voice() for _ in range(VOICES)]
        self.next_voice = self.transpose = self.loudness = 0
        self.speed = 1
        self.repeats: list[list[int]] = []  # times left, and where
        self.playing = True
        self._read_notes()
        self._read_notes()
        self.left, self.speed = self.speed, song.speed

    def steps(self) -> Iterator[Step]:
        silent = Start("square", 1, "square", 1, PERIODS[0], 0)
        yield Step(0, TIMER, starts=dict.fromkeys(range(VOICES), silent))
        chip = dict.fromkeys(range(VOICES), (PERIODS[0], 0, True))
        wait = 1
        for tick in count(1):
            self._fade_in(tick)
            if self.playing:
                self._tick()
            elif not any(voice.fading for voice in self.voices):
                break
            writes = []
            for channel, voice in enumerate(self.voices):
                new = self._play(voice, chip[channel])
                writes += _changes(channel, chip[channel], new)
                chip[channel] = new
            if writes:
                yield Step(wait, writes=writes)
                wait = 0
            wait += 1
        yield Step(wait, stops=set(range(VOICES)))

    def _fade_in(self, tick: int) -> None:
        length = self.song.fade_in + 16
        if tick <= length and tick % (length // 16) == 0:
            self.loudness = min(self.loudness + 1, self.song.loudest)

    def _play(self, voice: Voice, chip: tuple) -> tuple[int, int, bool]:
        period, volume, _ = chip
        if not voice.used:
            return chip
        on = True
        if voice.advance():
            volume = VOLUMES[voice.loudness * (self.loudness + 1) >> 4]
            on = voice.fading or voice.starting
        if voice.starting:
            period, voice.starting = voice.period, False
            on = voice.fading
        return period, volume, on

    def _tick(self) -> None:
        self.left -= 1
        if self.left:
            return
        ended = False
        for voice in self.voices:
            if voice.left or voice.new:
                voice.new = False
                voice.left = voice.left - 1 & 0xFF
                ended |= not voice.left
        if ended:
            self._read_notes()
        self.left = self.speed

    def _read_notes(self) -> None:
        """Read until the end of a group that has a note."""
        found = False
        while True:
            event = self.score[self.at]
            self.at += 1
            if event == END:
                self.playing = False
                return
            if event > END >> 1:
                self._obey(event)
                if not self.playing:
                    return
            elif event:
                found |= self._read_note(event)
            elif found:
                return

    def _obey(self, command: int) -> None:
        value = self.score[self.at]
        self.at += SIZES.get(command, 0)
        if command == SET_SPEED:
            self.speed = 0xFF - value >> 5
        elif command == TRANSPOSE:
            self.transpose = value
        elif command == REPEAT:
            self.repeats.append([value, self.at])
        elif command == REPEAT_END:
            self._repeat()

    def _repeat(self) -> None:
        times, at = self.repeats.pop()
        if times > ENDLESS:
            self.playing = False
        elif times > 1:
            self.repeats.append([times - 1, at])
            self.at = at

    def _read_note(self, event: int) -> bool:
        length, pitch = self.score[self.at : self.at + 2]
        self.at += 2
        if event & ANOTHER_STAFF:
            return False
        number = self._find_voice()
        voice = self.voices[number]
        accidental = 0
        if event & TIED:
            total = self._tied_length(LENGTHS[length & LENGTH], pitch)
        else:
            total = LENGTHS[length & LENGTH]
            if length & ACCIDENTAL:
                accidental = -1 if length & FLAT else 1
        if total is not None:
            voice.left, voice.new = total & 0xFF, True
        pitch = pitch - self.transpose - OCTAVE + accidental & 0xFF
        voice.start(event, PERIODS[pitch])
        self.next_voice = (number + 1) % VOICES
        return True

    def _find_voice(self) -> int:
        for number, voice in enumerate(self.voices):
            if not (voice.left or voice.new):
                return number
        for number, voice in enumerate(self.voices):
            if not voice.new:
                return number
        return self.next_voice

    def _tied_length(self, length: int, pitch: int) -> int | None:
        """Add up the notes that are tied. The player only looks on another staff."""
        at = self.at
        while (event := self.score[at]) != END:
            at += 1
            if event > END >> 1:
                at += SIZES[event]
            elif event:
                more, other = self.score[at : at + 2]
                at += 2
                if event & ANOTHER_STAFF and other == pitch:
                    length += LENGTHS[more & LENGTH]
                    if not event & TIED:
                        return length
        return None


def _changes(channel: int, old: tuple, new: tuple) -> Iterator[tuple[int, int]]:
    for register, before, after in zip((PERIOD, VOLUME), old, new, strict=False):
        if before != after:
            yield register + 16 * channel, after
    if old[2] != new[2]:
        yield DMA, (DMA_ON if new[2] else 0) | 1 << channel


def read_music(source: Path) -> bytes:
    files = dict(adf_tree(next(read_disks(source))))
    if zlib.crc32(files.get(MUSIC, b"")) != MUSIC_CRC:
        raise GameError("not a supported release")
    return files[MUSIC]


def build(music: bytes) -> bytes:
    songs = (Player(music, song).steps() for song in SONGS)
    return build_module(CREDITS, songs, {"square": SQUARE})


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        module = build(read_music(source))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, source, "manhattandealers", [song.name for song in SONGS])
    print(f"{target}: {len(module)} bytes, {len(SONGS)} songs")


if __name__ == "__main__":
    main()
