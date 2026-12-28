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
"""Rip the Sonix music of It Came from the Desert for the Amiga.

usage: mkdesert.py SOURCE OUTDIR    (Python 3.10 or newer, needs amigadisk.py)

SOURCE is the SPS zip (0014) or its Reel 1 .ipf disk image. OUTDIR gets the
songs as tiny.* and an Instruments folder, as UADE and EaglePlayer want them.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from pathlib import Path

from amigadisk import GameError, adf_files, adf_headers, ipf_to_adf, u32

SONG_TABLE = b"Elmer.tiny\0"  # opens the game's list of songs and instruments
TABLE_SLOTS = range(64, 320, 4)  # where a song keeps its instrument numbers
SAMPLED, SYNTHETIC = 2, 1  # kinds of instrument
SAMPLE_HEADER = 62
PACKED = 0xFF


def read_reel(source: Path) -> dict[str, bytes]:
    """Return Reel 1's files by lower-case name, with its folder of loose sounds."""
    if zipfile.is_zipfile(source):
        with zipfile.ZipFile(source) as z:
            reels = [n for n in z.namelist() if n.lower().endswith("reel1.ipf")]
            if len(reels) != 1:
                raise GameError("no Reel 1 in the zip file")
            ipf = z.read(reels[0])
    else:
        ipf = source.read_bytes()
    adf = ipf_to_adf(ipf, protected=True)
    files = dict(adf_files(adf))
    for name, header in adf_headers(adf):
        if name == "sfx":
            files |= {f"sfx/{n}": data for n, data in adf_files(adf, u32(header, 4))}
    wanted = ("dshell", "scores", "insts", "sfx/o.rff", "sfx/o.ss")
    if missing := [name for name in wanted if name not in files]:
        raise GameError(f"missing or damaged: {', '.join(missing)}")
    return files


def read_archive(data: bytes) -> dict[str, bytes]:
    """Unpack one of the game's archives, by lower-case name."""
    count, size = struct.unpack_from(">HI", data)
    p, start, files = 6, 6 + size, {}
    for _ in range(count):
        end = data.index(0, p)
        offset, length = struct.unpack_from(">II", data, end + 1)
        name = data[p:end].decode("latin1").lower()
        files[name] = data[start + offset : start + offset + length]
        p = end + 9
    return files


def read_songs(program: bytes) -> dict[str, list[tuple[str, str]]]:
    """Return each song's (instrument, sample) names, in the order it numbers them.

    Only the program has these; the songs hold bare numbers.
    """
    songs: dict[str, list[tuple[str, str]]] = {}
    names = iter(program[program.index(SONG_TABLE) :].split(b"\0"))
    for raw in names:
        name = raw.decode("latin1").lower()
        if name.endswith(".tiny"):
            songs[name] = instruments = []
        elif name.endswith((".rff", ".synth")):
            instruments.append((name, next(names).decode("latin1").lower()))
        elif name:
            break
    return songs


def unpack_sample(sample: bytes) -> bytes:
    """Restore the octaves the game leaves off its disks and rebuilds on loading.

    Without them the replayer finds every note out of range and plays none.
    """
    if sample[5] != PACKED:
        return sample
    length = u32(sample, 0) >> 16
    middle = sample[SAMPLE_HEADER : SAMPLE_HEADER + 32 * length]
    # Crude next to resampling, but it is what the game does.
    above = bytes(byte for byte in middle for _ in range(2))
    header = sample[:5] + b"\6" + sample[6:SAMPLE_HEADER]
    return header + middle[::2] + middle + above


def rip(files: dict[str, bytes]) -> dict[str, bytes]:
    """Return the files of the finished rip by path."""
    scores = read_archive(files["scores"])
    # The game looks among its loose sounds for what the archive lacks.
    sounds = {n[4:]: data for n, data in files.items() if n.startswith("sfx/")}
    sounds |= read_archive(files["insts"])
    out: dict[str, bytes] = {}
    ids: dict[tuple[str, str], bytes] = {}
    samples: dict[str, bytes] = {}
    for song, instruments in read_songs(files["dshell"]).items():
        score = bytearray(scores[song])
        for slot in TABLE_SLOTS:
            if number := u32(score, slot):
                name, sample = instruments[number - 1]
                # The replayer wants four-letter file names in place of numbers.
                key = ids.setdefault((name, sample), b"IN%02d" % (len(ids) + 1))
                score[slot : slot + 4] = key
                instrument = sounds[name]
                if u32(instrument, 0) == SAMPLED:
                    label = samples.setdefault(sample, b"SS%02d" % (len(samples) + 1))
                    instrument = instrument[:4] + label + instrument[8:]
                    path = f"Instruments/{label.decode()}.ss"
                    out[path] = unpack_sample(sounds[sample])
                elif u32(instrument, 0) != SYNTHETIC:
                    raise GameError(f"{name}: unknown kind of instrument")
                out[f"Instruments/{key.decode()}.instr"] = instrument
        out[f"tiny.{song.removesuffix('.tiny')}"] = bytes(score)
    return out


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        files = rip(read_reel(source))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    (target / "Instruments").mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (target / name).write_bytes(data)
    songs = [name for name in files if name.startswith("tiny.")]
    print(f"{target}: {len(songs)} songs, {len(files) - len(songs)} instrument files")


if __name__ == "__main__":
    main()
