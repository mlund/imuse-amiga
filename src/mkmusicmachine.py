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
"""Rip the music of The Deep, Phantom Fighter and Vigilante (Amiga, 1988-1989).

usage: mkmusicmachine.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (1218, 2995 or 1188). OUTFILE is a DeliTracker custom module. By
convention its name ends in .cus.

The games share a disk format, and a player one of them calls MusicMachine. It takes its
notes from a Sonix score, but little else: each game has its own sounds, volumes and
pitches, and notes last a whole number of screen frames. The player is woven into
programs that take over the machine, so this script works out the notes by its rules.

The licence above covers this script only, not the game's music in OUTFILE.
"""

import struct
import sys
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from amigadisk import GameError, _join_odd_even, ipf_blocks, read_images
from gameinfo import write_info
from smus import INSTRUMENT, REST, read_score
from steps import Credits, Start, Step, build_module

# A track has eight parts with a gap after each. A checksum ends it.
PARTS, PART, PART_AND_GAP, TRACK = 8, 748, 750, 5982
FIRST_TRACK = 2  # holds the directory
ENTRIES, ENTRY = 4, 24

SCORE = "beat.smus"
FRAME = 313 * 227 // 5 - 1  # timer for a screen frame on a PAL Amiga
CODE = 4  # where a program starts in its file

# Vigilante works out each period from the one below, in fractions of this unit.
SEMITONE, UNIT = 0x83126, 0x8ADDA
NOTES = 127


@dataclass(frozen=True)
class Instrument:
    """Zero leaves the voice's volume or pitches as they were."""

    file: str
    words: int
    volume: int = 0
    pitches: int = 0


@dataclass
class Voice:
    channel: int
    volume: int = 0
    pitches: int = 0
    instrument: Instrument | None = None
    at: int = 0  # the next event
    due: int = 0  # the frame it is at


@dataclass(frozen=True)
class Game:
    """Pitches are where the program has a table, or else what it works one out from."""

    title: str
    year: int
    key: str
    song: str
    program: str
    contents: int  # CRC of its files
    whole: int  # frames a whole note lasts
    instruments: dict[int, Instrument]
    voices: tuple[tuple[int, int, int], ...]  # channel, volume, pitches


GAMES = (
    Game(
        *("The Deep", 1988, "thedeep", "NewDeep2", "test.obj", 0xD4626D53, 112),
        {
            0: Instrument("bass1.sfx", 1100, 60, 0x23FE),
            1: Instrument("snrdrum.sfx", 1750, 45),
            2: Instrument("cymbal.sfx", 1000, 20),
            3: Instrument("sonar.sfx", 4000, 60),
            4: Instrument("strwave2.sfx", 2496, 8, 0x25FE),
            6: Instrument("dstring.sfx", 2246, 8, 0x26FE),
        },
        ((1, 32, 0x23FE), (2, 32, 0x24FE), (3, 20, 0x24FE), (0, 60, 0x23FE)),
    ),
    Game(
        *(
            "Phantom Fighter",
            1988,
            "phantomfighter",
            "Beat10",
            "test1.obj",
            0x99C22FFB,
            96,
        ),
        {
            0: Instrument("bass1.sfx", 1000, 0, 0x595A),
            1: Instrument("cymbal.sfx", 1000),
            2: Instrument("synthsnare.sfx", 1000),
            3: Instrument("bassguitar.sfx", 1200, 0, 0x5A5A),
            4: Instrument("highbass.sfx", 1000),
        },
        ((1, 50, 0x595A), (2, 50, 0x5A5A), (3, 50, 0x5A5A)),
    ),
    Game(
        *("Vigilante", 1989, "vigilante", "Vigilante", "test.obj", 0xD63E1F03, 112),
        {
            0: Instrument("bdrum2.sfx", 1500, 20, 0xFFFFE380),
            1: Instrument("sdrum2.sfx", 1500, 60, 0xFFFFE380),
            2: Instrument("bguitar2.sfx", 1500, 30, 0x8FFFEFF8),
            3: Instrument("cymbal.sfx", 1500, 40, 0xFFFFE380),
            4: Instrument("runsynth.sfx", 2500, 10, 0xEB331904),
        },
        ((3, 0, 0), (2, 0, 0), (1, 0, 0)),
    ),
)


def read_files(source: Path) -> dict[str, bytes]:
    tracks = {}
    for number, block in ipf_blocks(next(read_images(source))):
        if number >= FIRST_TRACK:
            tracks[number] = _read_track(block)
    disk = b"".join(data for _, data in sorted(tracks.items()))
    files = {}
    for at in range(ENTRIES, TRACK - ENTRY, ENTRY):
        start, size, label = struct.unpack_from(">II16s", disk, at)
        name = label.split(b"\0")[0].decode("latin1").lower()
        if not name or start + size > len(disk):
            break
        files[name] = disk[start : start + size]
    return files


def _read_track(block: bytes) -> bytes:
    for start in range(3):  # the disk may have a second sync mark here, or not
        parts = range(start, start + PARTS * PART_AND_GAP, PART_AND_GAP)
        data = _join_odd_even(b"".join(block[p : p + PART] for p in parts))
        if len(data) == TRACK + 2:
            *words, checksum = struct.unpack(f">{len(data) // 2}H", data)
            if sum(words) & 0xFFFF == checksum:
                return data[:TRACK]
    raise GameError("damaged track, or not a supported release")


def find_game(files: dict[str, bytes]) -> Game:
    for game in GAMES:
        sounds = (instrument.file for instrument in game.instruments.values())
        names = (game.program, SCORE, *sounds)
        contents = zlib.crc32(b"".join(files.get(name, b"") for name in names))
        if contents == game.contents:
            return game
    raise GameError("not a supported release")


def read_periods(program: bytes, pitches: int) -> list[int]:
    if pitches < len(program):
        return list(struct.unpack_from(f">{NOTES}H", program, CODE + pitches))
    periods = []
    for _ in range(NOTES):
        period, rest = divmod(pitches, UNIT)
        periods.append(period)
        pitches = period * SEMITONE + rest
    return periods


class Performance:
    """Plays a score once as the game does, to find out what starts when."""

    def __init__(self, game: Game, files: dict[str, bytes]) -> None:
        self.instruments = game.instruments
        self.whole = game.whole
        self.program = files[game.program]
        self.tracks = read_score(files[SCORE])[2]
        self.voices = [Voice(*voice) for voice in game.voices]

    def steps(self) -> Iterator[Step]:
        playing = list(zip(self.voices, self.tracks, strict=True))
        now, timer = 0, FRAME
        while playing:
            frame = min(voice.due for voice, _ in playing)
            step = Step(frame - now, timer)
            now, timer = frame, 0
            for voice, track in list(playing):
                if voice.due == frame:
                    step.stops.add(voice.channel)
                    if voice.at == len(track):
                        playing.remove((voice, track))
                    else:
                        self._play_event(step, voice, track)
            yield step

    def _play_event(self, step: Step, voice: Voice, track: bytes) -> None:
        """Play up to the next note or rest."""
        event, value = 0xFF, 0
        while event > REST:
            event, value = track[voice.at], track[voice.at + 1]
            voice.at += 2
            if event == INSTRUMENT and value in self.instruments:
                voice.instrument = self.instruments[value]
                voice.volume = voice.instrument.volume or voice.volume
                voice.pitches = voice.instrument.pitches or voice.pitches
        frames = self.whole >> (value & 7)  # there are no ties or triplets
        voice.due += frames * 3 // 2 if value & 8 else frames
        if event < REST:
            # The game has no loops, so a sound repeats whole until the next event
            name, words = voice.instrument.file, voice.instrument.words
            period = read_periods(self.program, voice.pitches)[event]
            note = Start(name, words, name, words, period, voice.volume)
            step.starts[voice.channel] = note


def build(game: Game, files: dict[str, bytes]) -> bytes:
    credits = Credits(game.song, game.title, "unknown", game.year)
    # Some sounds play longer than their file is. The game's memory is clear there.
    samples = {
        sound.file: files[sound.file][: 2 * sound.words].ljust(2 * sound.words, b"\0")
        for sound in game.instruments.values()
    }
    return build_module(credits, [Performance(game, files).steps()], samples)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        files = read_files(source)
        game = find_game(files)
        module = build(game, files)
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, source, game.key, [game.song])
    print(f"{target}: {len(module)} bytes, {game.title}")


if __name__ == "__main__":
    main()
