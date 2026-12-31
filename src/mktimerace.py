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
"""Rip the music of Time Race for the Amiga.

usage: mktimerace.py SOURCE OUTDIR    (Python 3.10 or newer)

SOURCE is the SPS zip (2420); the music is on both disks. OUTDIR gets the songs as
snx.* and an Instruments folder, as UADE and EaglePlayer want them.

The songs were written in Sonix, but the game plays them its own way and packs the
instruments. The rip turns both into what the Sonix replayer needs to sound alike.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from amigadisk import GameError, adf_files, read_disks
from gameinfo import write_info
from smus import (
    CLOCK,
    FULL,
    INSTRUMENT,
    REST,
    SET_INSTRUMENT,
    SET_VOLUME,
    WAIT,
    chunk,
    read_score,
    to_aiff,
    to_ticks,
    write_snx,
)

INDEX = "mus.tab"  # lists the instruments
SAMPLES = ("mus.dat", "mus2.dat")
RECORD = struct.Struct(">38s7I")
DELTAS = (-34, -21, -13, -8, -5, -3, -2, -1, 0, 1, 2, 3, 5, 8, 13, 21)
VOLUME = 0x84  # a score event
FALLBACK = 4  # the octave played when an instrument lacks the one asked for
MAX_RESTS = 3  # the game holds a note through this many rests
PERIOD = 427  # of the lowest note in each octave
MAX_TEMPO = 500  # plenty to round to
SLOWDOWN = 1.0175  # the game reckons in samples, and rounds their rate


@dataclass
class Sample:
    attack: int  # bytes played once
    loop: int  # bytes repeated after that
    data: bytes


Samples = dict[str, dict[int, Sample]]  # by instrument and octave


def unpack(data: bytes) -> bytes:
    """Undo the packing: a start value, then a step in each half byte."""
    value, out = data[0], bytearray()
    for byte in data[1:]:
        for step in (byte >> 4, byte & 15):
            value = (value + DELTAS[step]) & 0xFF
            out.append(value)
    return bytes(out)


def read_samples(files: dict[str, bytes]) -> Samples:
    samples: Samples = defaultdict(dict)
    index = files[INDEX]
    for raw, attack, loop, octave, offset, packed, _, disk in RECORD.iter_unpack(index):
        size = attack + loop
        stored = size // 2 + 1 if packed else size
        data = files[SAMPLES[disk]][offset : offset + stored]
        if len(data) != stored:
            raise GameError("damaged sample")
        name = raw.split(b"\0")[0].decode("latin1").lower()
        samples[name][octave] = Sample(attack, loop, unpack(data) if packed else data)
    return samples


def convert(voice: bytes, scale: int) -> Iterator[bytes]:
    """Yield a voice's events the way the replayer wants them."""
    events = [(voice[i], voice[i + 1]) for i in range(0, len(voice) - 1, 2)]
    i = 0
    while i < len(events):
        kind, value = events[i]
        i += 1
        if kind == INSTRUMENT:
            yield bytes((SET_INSTRUMENT, value))
        elif kind == VOLUME:
            yield bytes((SET_VOLUME, value))
        elif kind <= REST:
            ticks = to_ticks(value)
            if kind < REST:
                held = 0
                while held < MAX_RESTS and i < len(events) and events[i][0] == REST:
                    ticks += to_ticks(events[i][1])
                    i += 1
                    held += 1
                yield bytes((kind, FULL))
            yield struct.pack(">H", WAIT | ticks * scale)
            if kind < REST:
                yield bytes((kind, 0))


def used_octaves(voices: list[bytes], names: dict[int, str]) -> set[tuple[str, int]]:
    """Return the instruments and octaves a song plays."""
    used = set()
    for voice in voices:
        name = names[min(names)]
        for kind, value in zip(voice[::2], voice[1::2], strict=False):
            if kind == INSTRUMENT:
                name = names[value]
            elif kind < REST:
                used.add((name, kind // 12 - 1))
    return used


def rip(files: dict[str, bytes]) -> dict[str, bytes]:
    """Return the files of the finished rip by path."""
    samples = read_samples(files)
    out: dict[str, bytes] = {}
    octaves = defaultdict(set)
    for file, score in sorted(files.items()):
        if not file.endswith(".smus"):
            continue
        tempo, names, voices = read_score(score)
        for name, octave in used_octaves(voices, names):
            octaves[name].add(octave)
        # The replayer takes whole numbers for tempo, so let it tick faster.
        scale = max(1, MAX_TEMPO * 128 // tempo)
        out[f"snx.{file.removesuffix('.smus')}"] = write_snx(
            round(tempo * scale / 128 / SLOWDOWN),
            [b"".join(convert(voice, scale)) for voice in voices],
            names,
        )
        for name in names.values():
            octaves[name]  # the replayer wants the file even if no note does
    if not out:
        raise GameError("no songs found")
    for name, wanted in octaves.items():
        if name not in samples:
            raise GameError(f"missing instrument: {name}")
        have = samples[name]
        forms = []
        for octave in sorted(wanted or {FALLBACK}):
            sample = have.get(octave, have[FALLBACK])
            low = 12 * (octave + 1)
            notes = range(low, low + 12)
            rate = round(CLOCK / PERIOD)
            forms.append(to_aiff(sample.data, sample.attack, rate, notes, low))
        data = (
            forms[0] if len(forms) == 1 else chunk(b"LIST", b"AIFF" + b"".join(forms))
        )
        out[f"Instruments/{name}.instr"] = data
    return out


def read_game(source: Path) -> dict[str, bytes]:
    """Return the files on both disks by lower-case name."""
    files: dict[str, bytes] = {}
    for adf in read_disks(source):
        files |= adf_files(adf)
    if missing := [name for name in (INDEX, *SAMPLES) if name not in files]:
        raise GameError(f"missing or damaged: {', '.join(missing)}")
    return files


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        files = rip(read_game(source))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    (target / "Instruments").mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (target / name).write_bytes(data)
    songs = [name for name in files if name.startswith("snx.")]
    write_info(target, source, "timerace", songs)
    print(f"{target}: {len(songs)} songs, {len(files) - len(songs)} instrument files")


if __name__ == "__main__":
    main()
