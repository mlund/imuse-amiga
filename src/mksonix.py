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
"""Rip Sonix music from Amiga games that keep it as plain files.

usage: mksonix.py SOURCE OUTDIR    (Python 3.10 or newer)

SOURCE is the SPS zip of a game listed in the readme; others may work. OUTDIR gets
the songs as smus.* and an Instruments folder, as UADE and EaglePlayer want them.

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

VOICES = 4
LABEL = 4  # where an INS1 chunk has the instrument's name
SAMPLED = b"SampledSound"
SAMPLE_NAME = slice(68, 100)  # in a sampled instrument


def is_song(data: bytes) -> bool:
    return data[:4] == b"FORM" and data[8:12] == b"SMUS"


def read_chunks(song: bytes) -> Iterator[tuple[bytes, slice]]:
    """Yield the chunks of a song and where their contents are."""
    p = 12
    while p + 8 <= len(song):
        size = u32(song, p + 4)
        yield song[p : p + 4], slice(p + 8, p + 8 + size)
        p += 8 + size + size % 2


def find_labels(song: bytes) -> Iterator[slice]:
    """Yield the places in a song that name an instrument."""
    for tag, place in read_chunks(song):
        if tag == b"INS1":
            yield slice(place.start + LABEL, place.stop)


def complete(song: bytes) -> bytes:
    """Add the chunks UADE insists on, if missing.

    Games play such songs too, but with the tuning left at zero. That is eight
    and a half semitones below the notes written, and how they sound in the game.
    """
    chunks = dict(read_chunks(song))
    if b"SNX1" in chunks:
        return song
    header = chunks[b"SHDR"]
    voices = [int(i < song[header.start + 3]) for i in range(VOICES)]
    settings = struct.pack(">HHI4I", 0, 0, 0, *voices)
    at = header.stop
    extra = b"SNX1" + struct.pack(">I", len(settings)) + settings
    if b"NAME" in chunks:
        at = chunks[b"NAME"].stop
        at += at % 2
    else:
        extra = b"NAME" + bytes(4) + extra
    out = song[:at] + extra + song[at:]
    return out[:4] + struct.pack(">I", len(out) - 8) + out[8:]


def to_name(raw: bytes) -> str:
    return raw.split(b"\0")[0].decode("latin1")


def lower(data: bytes, places: Iterator[slice] | list[slice]) -> bytes:
    """Lower-case the names in a file.

    Games mix upper and lower case. That is fine on an Amiga, but not on every
    computer that runs UADE.
    """
    out = bytearray(data)
    for place in places:
        out[place] = out[place].lower()
    return bytes(out)


def rip(files: dict[str, bytes]) -> dict[str, bytes]:
    """Return the files of the finished rip by path."""
    out: dict[str, bytes] = {}
    for name, data in sorted(files.items()):
        if not is_song(data):
            continue
        song = complete(lower(data, find_labels(data)))
        for label in {to_name(song[place]) for place in find_labels(song)}:
            instrument = f"{label}.instr"
            if instrument not in files:
                raise GameError(f"{name}: missing instrument {label}")
            sound = files[instrument]
            if sound.startswith(SAMPLED):
                sound = lower(sound, [SAMPLE_NAME])
                sample = f"{to_name(sound[SAMPLE_NAME])}.ss"
                if sample not in files:
                    raise GameError(f"{name}: missing sample {sample}")
                out[f"Instruments/{sample}"] = files[sample]
            out[f"Instruments/{instrument}"] = sound
        out[f"smus.{Path(name).stem}"] = song
    if not out:
        raise GameError("no Sonix songs found")
    return out


# The song that tells each known game apart.
GAMES = {"smus.spotplay": "spot", "smus.ts": "doom", "smus.tzsong": "twilight"}


def read_game(source: Path) -> dict[str, bytes]:
    """Return the files on all disks by lower-case name."""
    files: dict[str, bytes] = {}
    for adf in read_disks(source):
        files |= adf_tree(adf)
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
    songs = [name for name in files if name.startswith("smus.")]
    if game := next((GAMES[name] for name in songs if name in GAMES), None):
        write_info(target, source, game, songs)
    print(f"{target}: songs: {len(songs)}, instrument files: {len(files) - len(songs)}")


if __name__ == "__main__":
    main()
