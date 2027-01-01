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
"""Rip Centrefold Squares and Deluxe Strip Poker (CDS) for UADE.

usage: mkcds.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (0467 or 1022). OUTFILE is a DeliTracker custom module. By
convention its name ends in .cus.

The song is a text file, and the program plays it through the system's audio device. So
this script reads the notes, and the module has a small player for those.

The licence above is for this script only. The music and samples stay with their owners.
"""

import struct
import sys
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from amigadisk import GameError, adf_tree, read_disks
from custom import PAL_CLOCK
from gameinfo import write_info
from steps import Credits, Start, Step, build_module

# By note, from C. A table in the program.
PERIODS = (404, 381, 360, 339, 320, 302, 285, 269, 254, 240, 226, 214)
TICK = round(PAL_CLOCK / 50)  # of the system's Delay, also on an NTSC Amiga
SILENCE, HOLD = -1, 0  # instead of a note


class Game(NamedTuple):
    key: str  # in games.json
    credits: Credits
    song: str  # the file
    title: str
    contents: int  # CRC of the song and its sounds


CENTREFOLD = Game(
    "centrefold",
    Credits("Centrefold Squares", "Centrefold Squares", "unknown", 1988),
    "theme.song",
    "Theme",
    0x253898B5,
)
STRIP = Game(
    "deluxestrippoker",
    Credits("Deluxe Strip Poker", "Deluxe Strip Poker", "unknown", 1988),
    "strip.song",
    "Strip",
    0xF3E0C0C0,
)


@dataclass
class Voice:
    sound: str  # file
    volume: int
    notes: list[int]


@dataclass
class Song:
    delay: int  # ticks per note
    voices: list[Voice]


def read_song(text: str) -> Song:
    """Read a song. It also says how often to play it, and how long to pause then."""
    words = iter(text.split())
    length, count = int(next(words)), int(next(words))
    sounds = [next(words).split("/")[-1].lower() for _ in range(count)]
    delay, _, _ = (int(next(words)) for _ in range(3))
    voices = []
    for sound in sounds:
        volume = int(next(words))
        voices.append(Voice(sound, volume, [int(next(words)) for _ in range(length)]))
    return Song(delay, voices)


class Recording(NamedTuple):
    attack: bytes
    loop: bytes


def read_sound(data: bytes) -> list[Recording]:
    """Return the recordings of a sound, the lowest octave first."""
    chunks, at = {}, 12
    while at < len(data):
        size = struct.unpack_from(">I", data, at + 4)[0]
        chunks[data[at : at + 4]] = data[at + 8 : at + 8 + size]
        at += 8 + size + size % 2
    attack, loop, _, _, octaves = struct.unpack_from(">3IHB", chunks[b"VHDR"])
    found, body, at = [], chunks[b"BODY"], 0
    for _ in range(octaves):
        middle, end = at + attack, at + attack + loop
        found.insert(0, Recording(body[at:middle], body[middle:end]))
        attack, loop, at = attack * 2, loop * 2, end
    return found


def play(song: Song, sounds: dict[str, list[Recording]]) -> Iterator[Step]:
    wait = 0
    for notes in zip(*(voice.notes for voice in song.voices), strict=True):
        step = Step(wait, TICK - 1)
        for channel, (voice, note) in enumerate(zip(song.voices, notes, strict=True)):
            if note == HOLD:
                continue
            step.stops.add(channel)
            if note == SILENCE:
                continue
            octave, tone = divmod(note, 12)
            sound, name = sounds[voice.sound][octave], f"{voice.sound} {octave}"
            loop = f"{name} loop" if sound.loop else "silence"
            step.starts[channel] = Start(
                name,
                len(sound.attack) // 2,
                loop,
                len(sound.loop) // 2 or 1,
                PERIODS[tone],
                voice.volume,
            )
        yield step
        wait = song.delay
    yield Step(wait, stops=set(range(len(song.voices))))


def read_files(source: Path) -> tuple[Game, Song, dict[str, bytes]]:
    files = dict(adf_tree(next(read_disks(source))))
    for game in (CENTREFOLD, STRIP):
        if game.song in files:
            text = files[game.song]
            song = read_song(text.decode("latin1"))
            sounds = {v.sound: files[v.sound] for v in song.voices}
            if zlib.crc32(text + b"".join(sounds.values())) == game.contents:
                return game, song, sounds
    raise GameError("not a supported release")


def build(game: Game, song: Song, files: dict[str, bytes]) -> bytes:
    sounds = {name: read_sound(data) for name, data in files.items()}
    samples = {"silence": bytes(2)}
    for name, recordings in sounds.items():
        for octave, sound in enumerate(recordings):
            samples[f"{name} {octave}"] = sound.attack
            samples[f"{name} {octave} loop"] = sound.loop
    return build_module(game.credits, [play(song, sounds)], samples)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        game, song, sounds = read_files(source)
        module = build(game, song, sounds)
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, source, game.key, [game.title])
    print(f"{target}: {len(module)} bytes, 1 song")


if __name__ == "__main__":
    main()
