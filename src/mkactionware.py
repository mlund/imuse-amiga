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
"""Rip the music of Actionware's Capone, P.O.W. and Creature for the Amiga.

usage: mkactionware.py SOURCE OUTDIR    (Python 3.10 or newer)

SOURCE is the SPS zip (2359, 0080 or 0846). OUTDIR gets the song as snx.* and an
Instruments folder, as UADE and EaglePlayer want them.

The songs were written in Sonix, but the games have their own player and instruments.
The rip turns both into what the Sonix replayer needs to sound alike.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from collections.abc import Iterator
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks, u32
from gameinfo import write_info
from smus import (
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

CAPONE_SONG, SONG = "maple.smus", "song.smus"
ARCHIVE = "music"  # holds Creature's instruments; those of P.O.W. are loose files
ENTRY = struct.Struct(">16sI")

# Capone has no samples for its music. It builds a square wave, but skips every other
# byte by mistake, which makes the sound sharper.
SQUARE = "square"
WAVE = bytes.fromhex("7f007f0080008000")
WAVE_RATE = 8363
OCTAVES = range(24, 96, 12)  # by lowest note; the last plays the wave as it is
QUIET = 40  # out of 127
NOTES = range(128)
ROOT = 60  # the note that plays a sample at its own rate
TIED = 0x40
MIN_RATE = 8000  # the replayer may fail to restart samples slower than this
SCALE = 4  # finer ticks, for notes that sound for part of their length

# The games move on a whole step per screen, so tempos come out a little slow.
STEP = 144
WHOLE_NOTE = 12800  # in steps
SCREENS = 60 * 60  # a minute, on an NTSC Amiga


def convert(voice: bytes, quarters: int) -> Iterator[bytes]:
    """Yield a voice's events the way the replayer wants them.

    Notes sound for the given quarters of their length, unless tied to the next.
    """
    events = list(zip(voice[::2], voice[1::2], strict=True))
    held = False
    for i, (kind, value) in enumerate(events):
        if kind == INSTRUMENT:
            yield bytes((SET_INSTRUMENT, value))
        elif kind <= REST:
            ticks = to_ticks(value) * SCALE
            if kind == REST:
                yield struct.pack(">H", WAIT | ticks)
                continue
            if not held:
                yield bytes((kind, FULL))
            held = value & TIED and i + 1 < len(events) and events[i + 1][0] == kind
            if held:
                yield struct.pack(">H", WAIT | ticks)
            else:
                yield struct.pack(">H", WAIT | ticks * quarters // 4)
                yield bytes((kind, 0))
                if quarters < 4:
                    yield struct.pack(">H", WAIT | ticks * (4 - quarters) // 4)


def convert_sample(header: bytes, data: bytes) -> bytes:
    """Return an 8SVX header and sample as AIFF."""
    attack, loop, _, rate, octaves, packed = struct.unpack_from(">IIIHBB", header)
    if octaves != 1 or packed or len(data) < attack + loop:
        raise GameError("unexpected kind of sample")
    if loop == 2:  # a pause, as the sound chip cannot stop by itself
        loop = 0
    data = data[: attack + loop]
    while rate < MIN_RATE:  # say everything twice, at twice the speed
        data = bytes(byte for byte in data for _ in range(2))
        attack, rate = attack * 2, rate * 2
    return to_aiff(data, attack, rate, NOTES, ROOT)


def read_8svx(iff: bytes) -> tuple[bytes, bytes]:
    """Return the header and data of a sample."""
    if iff[:4] != b"FORM" or iff[8:12] != b"8SVX":
        raise GameError("not a sample")
    p, chunks = 12, {}
    while p + 8 <= len(iff):
        size = u32(iff, p + 4)
        chunks[iff[p : p + 4]] = iff[p + 8 : p + 8 + size]
        p += 8 + size + size % 2
    return chunks[b"VHDR"], chunks[b"BODY"]


def read_archive(archive: bytes) -> dict[str, tuple[bytes, bytes]]:
    """Return the header and data of each sample by lower-case name."""
    samples = {}
    for i in range(u32(archive, 0) - 1):  # the last entry marks the end
        raw, at = ENTRY.unpack_from(archive, 4 + i * ENTRY.size)
        name = raw.split(b"\0")[0].decode("latin1").lower()
        size = u32(archive, at)
        samples[name] = archive[at + 4 : at + 24], archive[at + 24 : at + 24 + size]
    return samples


def square_wave() -> bytes:
    """Return Capone's instrument, with the wave stretched for the lower octaves."""
    forms = []
    for low in OCTAVES:
        stretch = 2 ** ((OCTAVES[-1] - low) // 12)
        data = bytes(byte for byte in WAVE for _ in range(stretch))
        forms.append(to_aiff(data, 0, WAVE_RATE, range(low, low + 12), low))
    return chunk(b"LIST", b"AIFF" + b"".join(forms))


def write_song(
    score: tuple[int, dict[int, str], list[bytes]], quarters: int, start: bytes = b""
) -> bytes:
    """Return a song whose voices all begin with the start events."""
    tempo, names, voices = score
    beats = SCREENS * (tempo // STEP) * 4 / WHOLE_NOTE
    tracks = [start + b"".join(convert(voice, quarters)) for voice in voices]
    return write_snx(round(beats * SCALE), tracks, names)


def rip(files: dict[str, bytes]) -> dict[str, bytes]:
    """Return the files of the finished rip by path."""
    if CAPONE_SONG in files:
        tempo, _, voices = read_score(files[CAPONE_SONG])
        score = tempo, {0: SQUARE}, voices
        return {
            "snx.capone": write_song(score, 3, bytes((SET_VOLUME, QUIET))),
            f"Instruments/{SQUARE}.instr": square_wave(),
        }
    score = _, names, _ = read_score(files[SONG])
    if ARCHIVE in files:
        game, quarters, samples = "creature", 4, read_archive(files[ARCHIVE])
    else:
        game, quarters = "pow", 3
        samples = {name: read_8svx(files[name]) for name in names.values()}
    return {f"snx.{game}": write_song(score, quarters)} | {
        f"Instruments/{name}.instr": convert_sample(*samples[name])
        for name in names.values()
    }


def read_game(source: Path) -> dict[str, bytes]:
    """Return the files on the disk with the song by lower-case name."""
    for adf in read_disks(source):
        files = dict(adf_tree(adf))
        if SONG in files or CAPONE_SONG in files:
            return files
    raise GameError("no song found")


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
    song = next(name for name in files if name.startswith("snx."))
    write_info(target, source, song.removeprefix("snx."), [song])
    print(f"{target}: 1 song, instrument files: {len(files) - 1}")


if __name__ == "__main__":
    main()
