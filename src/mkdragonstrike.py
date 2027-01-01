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
"""Build a DeliTracker/UADE custom module from DragonStrike for the Amiga.

usage: mkdragonstrike.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (1479). OUTFILE is a custom module, played by the game's own
code. By convention its name ends in .cus.

The licence above covers this script, not the module it builds.
"""

import hashlib
import struct
import sys
import zipfile
import zlib
from collections.abc import Iterator
from pathlib import Path

import soundx
from amigadisk import GameError, adf_tree, read_disks
from amigahunk import load_executable
from gameinfo import write_info

PROGRAM, THEMES = "dstrike", "themes.cps"
SHA256 = "e4ce60c64d3f24c46ca98b97bc99f5547ed02152ef3a877953409e0c6f0696d7"

# Where the replayer sits, with the program's hunks laid out from 0
TICK = range(0xBA9A, 0xC208)
FREQUENCIES = range(0x1453C, 0x1473C)
LENGTHS = range(0x1473C, 0x147BC)
SLOTS = 16  # for instruments

# Named after where the game plays them
SONGS = {
    "dstune1e.son": "introduction",
    "dstune7a.son": "before a mission",
    "dstune3.son": "promotion",
    "dstune8.smus": "defeat",
    "dstune5e.son": "order completed",
}

Forms = dict[tuple[bytes, str], list[tuple[bytes, bytes]]]  # chunks by type and name


def _unpack_runs(packed: bytes, size: int) -> bytes:
    at, out = 0, bytearray()
    while len(out) < size:
        code = packed[at]
        at += 1
        if 0 < code < 128:
            out += packed[at : at + code]
            at += code
            continue
        count = 256 - code
        if code == 0:
            (count,) = struct.unpack_from("<H", packed, at)
            at += 2
        out += packed[at : at + 1] * count
        at += 1
    return bytes(out)


def _unpack_lzw(packed: bytes, size: int) -> bytes:
    """Undo LZW with codes of 12 bits."""
    digits = packed.hex()
    codes = (int(digits[at : at + 3], 16) for at in range(0, len(digits) - 2, 3))
    strings = [bytes([value]) for value in range(256)]
    last = strings[next(codes)]
    out = bytearray(last)
    while len(out) < size:
        code = next(codes)
        now = strings[code] if code < len(strings) else last + last[:1]
        out += now
        strings.append(last + now[:1])
        last = now
    return bytes(out)


def unpack(packed: bytes) -> Iterator[bytes]:
    """Yield the contents of each part of a CPS file."""
    while packed:
        part_size, method, size, palette = struct.unpack_from("<HHIH", packed)
        data = packed[10 + palette : part_size]
        if method == 0:
            yield data[:size]
        elif method == 1:
            yield _unpack_lzw(data, size)
        elif method == 3:
            yield _unpack_runs(data, size)
        else:
            raise GameError(f"unknown packing method {method}")
        packed = packed[part_size:]


def _read_forms(packed: bytes) -> Forms:
    forms: Forms = {}
    for part in unpack(packed):
        for _, form in soundx.chunks(part):
            chunks = list(soundx.chunks(form, 4))
            forms[form[:4], soundx.read_name(dict(chunks)[b"NAME"])] = chunks
    return forms


def _read_instrument(forms: Forms, name: str) -> soundx.Instrument:
    parts = dict(forms[b"INST", name])
    sound = dict(forms[b"8SVX", soundx.read_name(parts[b"SAMP"])])
    header, body = sound[b"VHDR"], sound[b"BODY"]
    once, loop = struct.unpack_from(">2I", header)
    if not loop:
        # Drums end, but our stand-in for the audio device needs a loop: silence. The
        # last zero has the replayer play them as before, at one pitch.
        header = struct.pack(">3I", once, 2, 0) + header[12:]
        body = body[:once] + bytes(2)
    scripts = (parts.get(tag, b"") for tag in (b"PTCH", b"VLUM"))
    return soundx.Instrument(*scripts, header, body)


def _read_song(forms: Forms, name: str) -> soundx.Song:
    score = forms[b"SMUS", name]
    (tempo,) = struct.unpack_from(">H", dict(score)[b"SHDR"])
    instruments = {
        part[0]: _read_instrument(forms, soundx.read_name(part[4:]))
        for tag, part in score
        if tag == b"INS1"
    }
    first = instruments[min(instruments)]
    return soundx.Song(
        tempo,
        [part for tag, part in score if tag == b"TRAK"],
        [instruments.get(number, first) for number in range(max(instruments) + 1)],
    )


def _read_replayer(program: bytes) -> soundx.Replayer:
    image, _ = load_executable(program, 0)
    parts = (bytes(image[x.start : x.stop]) for x in (TICK, FREQUENCIES, LENGTHS))
    return soundx.Replayer(*parts, SLOTS, ends_with_last_track=True)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        files = dict(adf_tree(next(read_disks(source))))
        if hashlib.sha256(files.get(PROGRAM, b"")).hexdigest() != SHA256:
            raise GameError("not a supported release of DragonStrike")
        forms = _read_forms(files[THEMES])
        module = soundx.build_module(
            "DragonStrike",
            1990,
            "Paul Mudra (composer)",
            _read_replayer(files[PROGRAM]),
            [_read_song(forms, name) for name in SONGS],
        )
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: damaged game data ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(
        target,
        source,
        "dragonstrike",
        SONGS.values(),
        program=PROGRAM,
        code=TICK,
        tick=TICK.start,
        frequencies=FREQUENCIES,
        lengths=LENGTHS,
    )
    print(f"{target}: {len(module)} bytes, {len(SONGS)} subsongs")
    for n, scene in enumerate(SONGS.values(), 1):
        print(f"{n:3}  {scene}")


if __name__ == "__main__":
    main()
