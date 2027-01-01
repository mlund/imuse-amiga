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
"""Rip games with Synergistic Software's .wff scores for UADE.

usage: mkwff.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip of The Third Courier (0593), Conan: The Cimmerian (2657) or The
Fool's Errand (1025). OUTFILE is a DeliTracker custom module. By convention its name
ends in .cus.

The player is part of the program, which needs the system. So this script works out the
notes by its rules, and the module has a small player for those.

The player has a bug that makes some long notes drop by octaves. The songs are as the
game plays them, and those with such notes follow again without the bug.

The licence above is for this script only. The music and samples stay with their owners.
"""

import struct
import sys
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from amigadisk import GameError, adf_tree, read_disks
from custom import PAL_CLOCK
from gameinfo import write_info
from steps import CHANNELS, VOLUME, Credits, Start, Step, build_module

MAGIC = b"WFF "
NAME = 30  # bytes for an instrument's name in a score
EVENT = 6
INSTRUMENT, LOUDNESS, END = 0x81, 0x84, 0xFF  # score commands
CLOCK = 3579546  # NTSC, as the program has it
FRAME = round(PAL_CLOCK / 60)  # the program counts NTSC frames


class Game(NamedTuple):
    key: str  # in games.json
    credits: Credits
    contents: int  # CRC of its scores
    octaves: int  # that the player gives every instrument
    songs: tuple[str, ...]  # in the order the programs name them


COURIER = Game(
    "thirdcourier",
    Credits("The Third Courier", "The Third Courier", "Chris Barker", 1990),
    0x8B8F8E7E,
    11,
    ("Intro", "Classy", "HurdyGurdy", "Loose", "Seedy", "Win"),
)
CONAN_TITLE = "Conan: The Cimmerian"
CONAN_SONGS = (
    "Conan BatlStrt LakeLady Ballade Ominous1 Battle1 Ominous2 AtFire2 Walking Shad1 "
    "Danger Zam Action1 Thoth GameWon Death Battle Temple2 Tav-Inn Temple1 Ominous4 "
    "Taurus HybMap1 Chase Hurry1"
)
CONAN = Game(
    "conan",
    Credits(CONAN_TITLE, CONAN_TITLE, "Christopher Barker", 1991),
    0xAB9149C1,
    8,
    tuple(CONAN_SONGS.split()),
)
FOOL = Game(
    "foolserrand",
    Credits("The Fool's Errand", "The Fool's Errand", "unknown", 1990),
    0xA8298D4B,
    11,
    ("Title", "ShortTitle"),
)


class Octave(NamedTuple):
    """Two recordings, by name and length in bytes, and the bytes a wave takes."""

    attack: str
    attack_size: int
    loop: str
    loop_size: int
    wave: int


# For instruments that are not on the disk, and for notes above the range of the others
CHIP_SAMPLES = {"chip 0": bytes.fromhex("7f81"), "chip 1": bytes.fromhex("007f0081")}
CHIP_HIGHEST = Octave("chip 0", 2, "chip 0", 2, 2)
CHIP = Octave("chip 1", 4, "chip 1", 4, 4)


class Event(NamedTuple):
    pitch: int  # period times the bytes in a wave; zero is a rest, negative a command
    octave: int  # or which command
    value: int  # frames, or what the command sets


@dataclass
class Voice:
    events: list[Event]
    instrument: list[Octave] = field(default_factory=list)
    octave: int = 0  # of the note that plays
    volume: int = 0
    left: int = 0  # frames until the next event
    loop_in: int = 0  # frames until the loop takes over
    next: int = 0
    done: bool = False


def read_instrument(
    name: str, data: bytes, octaves: int
) -> tuple[list[Octave], dict[str, bytes]]:
    """Return an instrument, the highest octave first, and its recordings."""
    chunks, at = {}, 12
    while at < len(data):
        size = struct.unpack_from(">I", data, at + 4)[0]
        chunks[data[at : at + 4]] = data[at + 8 : at + 8 + size]
        at += 8 + size + size % 2
    attack, loop, wave, _, recorded = struct.unpack_from(">3IHB", chunks[b"VHDR"])
    found = [CHIP_HIGHEST] + [CHIP] * octaves
    found = found[: wave.bit_length() - 2]
    samples, at = {}, 0
    for octave in range(recorded):
        parts = []
        for part, size in (("", attack << octave), (" loop", loop << octave)):
            label = f"{name} {octave}{part}"
            # Conan's vibmid is cut short, and the program leaves the rest silent
            samples[label] = chunks[b"BODY"][at : at + size].ljust(size, b"\0")
            parts += [label, size]
            at += size
        found.append(Octave(*parts, wave << octave))
    found += [found[-1]] * octaves
    return found[:octaves], samples


def read_score(score: bytes) -> tuple[list[str], list[Voice]]:
    if score[:4] != MAGIC:
        raise GameError("not a score")
    last, at = struct.unpack_from(">I", score, 4)[0], 8
    names = []
    for _ in range(last + 1):
        names.append(score[at : at + NAME].split(b"\0")[0].decode("latin1").lower())
        at += NAME
    voices = []
    count, at = struct.unpack_from(">I", score, at)[0], at + 4
    for _ in range(count):
        size, at = struct.unpack_from(">I", score, at)[0], at + 4
        voices.append(
            Voice(
                [Event(*e) for e in struct.iter_unpack(">iBB", score[at : at + size])]
            )
        )
        at += size
    return names, voices


class Performance:
    """Plays a score as the game does, to find out which notes start and stop when."""

    def __init__(
        self, voices: list[Voice], instruments: list[list[Octave]], *, corrected: bool
    ) -> None:
        self.voices = voices
        self.instruments = instruments
        self.corrected = corrected
        self.samples: dict[str, bytes] = {}  # that only this song needs
        self.step = Step(1, FRAME - 1)

    def steps(self, samples: dict[str, bytes]) -> Iterator[Step]:
        self.samples = samples
        while True:
            for channel, voice in enumerate(self.voices):
                if not voice.done:
                    self._play_frame(channel, voice)
            if all(voice.done for voice in self.voices):
                break
            if self.step.stops or self.step.starts or self.step.writes:
                yield self.step
                self.step = Step(0)
            self.step.wait += 1
        self.step.stops = set(range(CHANNELS))
        yield self.step

    def _play_frame(self, channel: int, voice: Voice) -> None:
        voice.left -= 1
        voice.loop_in -= 1
        loops = voice.loop_in == 0 and voice.left > 0
        if (loops and not self._find_loop(voice).loop_size) or voice.left == 1:
            self.step.writes.append((VOLUME + 16 * channel, 0))
        if voice.left > 0:
            return
        self.step.stops.add(channel)
        while voice.events[voice.next].pitch < 0:
            _, command, value = voice.events[voice.next]
            if command == END:
                voice.done = True
                return
            if command == INSTRUMENT:
                voice.instrument = self.instruments[value]
            elif command == LOUDNESS:
                voice.volume = value // 2
            voice.next += 1
        event = voice.events[voice.next]
        voice.next += 1
        voice.left = event.value
        if event.pitch:
            self._start(channel, voice, event)

    def _find_loop(self, voice: Voice) -> Octave:
        """Return the octave a note loops in. The game takes that of the next event."""
        octave = voice.octave if self.corrected else voice.events[voice.next].octave
        return voice.instrument[min(octave, len(voice.instrument) - 1)]

    def _start(self, channel: int, voice: Voice, event: Event) -> None:
        voice.octave = event.octave
        now = voice.instrument[min(event.octave, len(voice.instrument) - 1)]
        period = event.pitch // now.wave
        if not now.attack_size:  # it starts in its loop, so nothing takes over
            voice.loop_in, length = 0, now.loop_size // 2
            self.step.starts[channel] = Start(
                now.loop, length, now.loop, length, period, voice.volume
            )
            return
        voice.loop_in = min(event.value, _attack_frames(now, event.pitch))
        attack, loop, size = now.attack, now.attack, now.attack_size
        if voice.loop_in < voice.left:
            after = self._find_loop(voice)
            if after.loop_size:
                loop, size = after.loop, after.loop_size
            attack = self._repeat(now, voice.loop_in, period)
        length = len(self.samples[attack]) // 2
        self.step.starts[channel] = Start(
            attack, length, loop, size // 2, period, voice.volume
        )

    def _repeat(self, octave: Octave, frames: int, period: int) -> str:
        """Return the attack, as often as it repeats before the loop is set."""
        played = frames * FRAME * 5 // period
        times = played // octave.attack_size + 1
        if times == 1:
            return octave.attack
        name = f"{octave.attack} x{times}"
        self.samples[name] = self.samples[octave.attack] * times
        return name


def _attack_frames(octave: Octave, pitch: int) -> int:
    """Return when the loop takes over. By the game's sum, it's half the attack."""
    waves = octave.attack_size // 2 // octave.wave
    return max(1, waves * 1000 // (CLOCK // pitch) * 60 // 1000)


def read_files(source: Path) -> tuple[Game, dict[str, bytes]]:
    files: dict[str, bytes] = {}
    for disk in read_disks(source):
        files = dict(adf_tree(disk)) | files
    for game in (COURIER, CONAN, FOOL):
        scores = [files.get(f"{song.lower()}.wff", b"") for song in game.songs]
        if zlib.crc32(b"".join(scores)) == game.contents:
            return game, files
    raise GameError("not a supported release")


def build(game: Game, files: dict[str, bytes]) -> tuple[bytes, list[str]]:
    """Return the module and the titles of its songs."""
    samples = dict(CHIP_SAMPLES)
    missing = [CHIP_HIGHEST] + [CHIP] * (game.octaves - 1)
    songs, corrections = {}, {}
    for song in game.songs:
        score = files[f"{song.lower()}.wff"]
        names, _ = read_score(score)
        instruments = []
        for name in names:
            if name in files:
                found, recordings = read_instrument(name, files[name], game.octaves)
                samples |= recordings
            else:
                found = missing
            instruments.append(found)
        played, corrected = (
            list(
                Performance(read_score(score)[1], instruments, corrected=fix).steps(
                    samples
                )
            )
            for fix in (False, True)
        )
        songs[song] = played
        if corrected != played:
            corrections[f"{song} (corrected)"] = corrected
    songs |= corrections
    return build_module(game.credits, list(songs.values()), samples), list(songs)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        game, files = read_files(source)
        module, songs = build(game, files)
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, source, game.key, songs)
    print(f"{target}: {len(module)} bytes, {len(songs)} songs")


if __name__ == "__main__":
    main()
