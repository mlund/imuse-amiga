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
"""Rip the music of Moonwalker for the Amiga.

usage: mkmoonwalker.py SOURCE OUTDIR    (Python 3.10 or newer)

SOURCE is the SPS zip (0875); the music is on both disks. OUTDIR gets the songs as snx.*
and an Instruments folder, as UADE and EaglePlayer want them.

The songs are Sonix scores that do little but repeat long recordings. The game has its
own player, so the rip turns both into what the Sonix replayer needs to sound alike.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from collections.abc import Iterator
from pathlib import Path

from amigadisk import GameError, read_disks, u32
from gameinfo import write_info
from smus import (
    CLOCK,
    FULL,
    INSTRUMENT,
    REST,
    SET_INSTRUMENT,
    WAIT,
    read_score,
    to_aiff,
    write_snx,
)

# The disks have no files, just blocks of data that run on from track to track.
TRACK = 11 * 512
WORDS = struct.Struct(f">{TRACK // 2}H")
SOUND_BLOCK = b"EMSNTOTL"
SCORE, NOTE_LENGTHS = b"BEAT", b"NOTK"
SAMPLE, PERIODS = b"ADAT", b"PERD"

NOTES = range(128)
NOTE = 60  # any will do, as they all sound the same
SCALE = 4  # finer ticks, to get closer to the game's tempo
TICK = 14281 / 709379  # seconds, from a timer of its own
REPLAYER_TICK = 2.5  # seconds, divided by the tempo


def read_disk(adf: bytes) -> bytes:
    """Return a disk's data without the checksum that ends every track."""
    data = bytearray()
    for start in range(0, len(adf), TRACK):
        track = adf[start : start + TRACK]
        *words, checksum = WORDS.unpack(track)
        # The first track is only there to start the game.
        if start and sum(words) & 0xFFFF != checksum:
            raise GameError("damaged track")
        data += track[:-2]
    return bytes(data)


def read_blocks(disk: bytes) -> Iterator[dict[tuple[bytes, str], bytes]]:
    """Yield the contents of every block of sound, by kind and lower-case name."""
    at = -1
    while (at := disk.find(SOUND_BLOCK, at + 1)) >= 0:
        p, end = at + 4, at + u32(disk, at - 4)
        block, name = {}, ""
        while p < end:
            tag, size = disk[p : p + 4], u32(disk, p + 4)
            data = disk[p + 8 : p + 8 + size]
            if tag == b"NAME":
                name = data.split(b"\0")[0].decode("latin1").lower()
            block[tag, name] = data
            p += 8 + size + size % 2
        yield block


def convert(voice: bytes, lengths: tuple[int, ...]) -> Iterator[bytes]:
    """Yield a voice's events the way the replayer wants them."""
    for kind, value in zip(voice[::2], voice[1::2], strict=True):
        if kind == INSTRUMENT:
            yield bytes((SET_INSTRUMENT, value))
        elif kind <= REST:
            ticks = lengths[value & 7] * SCALE
            if value & 8:
                ticks = ticks * 3 // 2
            wait = struct.pack(">H", WAIT | ticks)
            if kind == REST:
                yield wait
            else:
                yield bytes((NOTE, FULL)) + wait + bytes((NOTE, 0))


def rip(disks: Iterator[bytes]) -> dict[str, bytes]:
    """Return the files of the finished rip by path."""
    out: dict[str, bytes] = {}
    for disk in disks:
        for block in read_blocks(read_disk(disk)):
            for (tag, name), score in block.items():
                if tag == SCORE:
                    out |= rip_song(block, name.removesuffix(".smus"), score)
    if not out:
        raise GameError("no songs found")
    return out


def rip_song(
    block: dict[tuple[bytes, str], bytes], song: str, score: bytes
) -> dict[str, bytes]:
    """Return a song and its instruments by path."""
    _, names, voices = read_score(score)
    lengths = struct.unpack(">8H", block[NOTE_LENGTHS, f"{song}.not"])
    tracks = [b"".join(convert(voice, lengths)) for voice in voices]
    tempo = round(REPLAYER_TICK / TICK * SCALE)
    out = {f"snx.{song}": write_snx(tempo, tracks, names)}
    for name in names.values():
        periods = set(struct.unpack(">128H", block[PERIODS, f"{name}.tab"]))
        if len(periods) != 1:
            raise GameError("unexpected kind of instrument")
        sample = block[SAMPLE, f"{name}.sfx"]
        rate = round(CLOCK / periods.pop())
        # A sample repeats whole if its note is longer.
        out[f"Instruments/{name}.instr"] = to_aiff(sample, 0, rate, NOTES, NOTE)
    return out


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        files = rip(read_disks(source))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    (target / "Instruments").mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (target / name).write_bytes(data)
    songs = [name for name in files if name.startswith("snx.")]
    write_info(target, source, "moonwalker", songs)
    print(f"{target}: {len(songs)} songs, {len(files) - len(songs)} instrument files")


if __name__ == "__main__":
    main()
