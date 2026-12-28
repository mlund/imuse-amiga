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
"""Rip the music of P.O.W. for the Amiga.

usage: mkpow.py SOURCE OUTDIR    (Python 3.10 or newer, needs amigadisk.py and smus.py)

SOURCE is the SPS zip (0080). OUTDIR gets the song as snx.pow and an Instruments folder,
as UADE and EaglePlayer want them.

The song was written in Sonix, but the game has its own player and plain samples. The
rip turns both into what the Sonix replayer needs to sound alike.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from collections.abc import Iterator
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks, u32
from smus import (
    FULL,
    INSTRUMENT,
    REST,
    SET_INSTRUMENT,
    WAIT,
    read_score,
    to_aiff,
    to_ticks,
    write_snx,
)

SONG = "song.smus"  # the other score is silence, for when memory is short
NOTES = range(128)
ROOT = 60  # the note that plays a sample at its own rate
TIED = 0x40
MIN_RATE = 8000  # the replayer may fail to restart samples slower than this
SCALE = 4  # finer ticks, as notes sound for three quarters of their length

# The game moves on a whole step per screen, so tempos come out a little slow.
STEP = 144
WHOLE_NOTE = 12800  # in steps
SCREENS = 60 * 60  # a minute, on an NTSC Amiga


def convert(voice: bytes) -> Iterator[bytes]:
    """Yield a voice's events the way the replayer wants them."""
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
                yield struct.pack(">H", WAIT | ticks * 3 // 4)
                yield bytes((kind, 0))
                yield struct.pack(">H", WAIT | ticks // 4)


def convert_sample(iff: bytes) -> bytes:
    """Return an 8SVX sample as AIFF."""
    if iff[:4] != b"FORM" or iff[8:12] != b"8SVX":
        raise GameError("not a sample")
    p, chunks = 12, {}
    while p + 8 <= len(iff):
        size = u32(iff, p + 4)
        chunks[iff[p : p + 4]] = iff[p + 8 : p + 8 + size]
        p += 8 + size + size % 2
    attack, loop, _, rate, octaves, packed = struct.unpack_from(
        ">IIIHBB", chunks[b"VHDR"]
    )
    data = chunks[b"BODY"]
    if octaves != 1 or packed or len(data) != attack + loop:
        raise GameError("unexpected kind of sample")
    while rate < MIN_RATE:  # say everything twice, at twice the speed
        data = bytes(byte for byte in data for _ in range(2))
        attack, rate = attack * 2, rate * 2
    return to_aiff(data, attack, rate, NOTES, ROOT)


def rip(files: dict[str, bytes]) -> dict[str, bytes]:
    """Return the files of the finished rip by path."""
    tempo, names, voices = read_score(files[SONG])
    beats = SCREENS * (tempo // STEP) * 4 / WHOLE_NOTE
    song = write_snx(
        round(beats * SCALE), [b"".join(convert(voice)) for voice in voices], names
    )
    return {"snx.pow": song} | {
        f"Instruments/{name}.instr": convert_sample(files[name])
        for name in names.values()
    }


def read_game(source: Path) -> dict[str, bytes]:
    """Return the game's files by lower-case name."""
    for adf in read_disks(source):
        files = dict(adf_tree(adf))
        if SONG in files:
            return files
    raise GameError(f"missing or damaged: {SONG}")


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
    print(f"{target}: 1 song, {len(files) - 1} instrument files")


if __name__ == "__main__":
    main()
