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

usage: mkdesert.py SOURCE OUTDIR    (Python 3.10 or newer)

SOURCE is the SPS zip (0014) or its Reel 1 .ipf disk image. OUTDIR gets the
songs as tiny.* and an Instruments folder, as UADE and EaglePlayer want them,
and the intro speech and radio jingle as WAV. The jingle is on Reel 2, so it
needs the zip.

The licence above covers this script, not the music.
"""

import io
import struct
import sys
import wave
import zipfile
import zlib
from contextlib import suppress
from pathlib import Path

from amigadisk import GameError, adf_files, adf_folder, read_reel, u32
from gameinfo import write_info
from sonix import SAMPLED, Instrument, Rip, used_slots

SONG_TABLE = b"Elmer.tiny\0"  # opens the game's list of songs and instruments
SAMPLE_HEADER = 62
PACKED = 0xFF
SOUNDS = {
    "sfx/voice1": "intro speech.wav",
    "sfx/voice2": "intro speech.wav",  # Antheads
    "rs": "radio jingle.wav",
}


def read_game(source: Path) -> dict[str, bytes]:
    """Return the files needed, by lower-case name: Reel 1's, and the radio jingle."""
    adf = read_reel(source, protected=True)
    files = dict(adf_files(adf))
    files |= {f"sfx/{name}": data for name, data in adf_folder(adf, "sfx").items()}
    wanted = ("dshell", "scores", "insts", "sfx/o.rff", "sfx/o.ss")
    if missing := [name for name in wanted if name not in files]:
        raise GameError(f"missing or damaged: {', '.join(missing)}")
    if zipfile.is_zipfile(source):
        with suppress(GameError):  # Antheads has no Reel 2, nor a jingle
            reel2 = dict(adf_files(read_reel(source, protected=True, reel=2)))
            files |= {name: data for name, data in reel2.items() if name == "rs"}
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


def to_wav(iff: bytes) -> bytes:
    """Convert an IFF 8SVX sound, keeping its own sample rate."""
    if iff[:4] != b"FORM" or iff[8:12] != b"8SVX":
        raise GameError("not an 8SVX sound")
    chunks, p = {}, 12
    while p + 8 <= len(iff):
        size = u32(iff, p + 4)
        chunks[iff[p : p + 4]] = iff[p + 8 : p + 8 + size]
        p += 8 + size + size % 2
    rate, _, packed = struct.unpack_from(">HBB", chunks[b"VHDR"], 12)
    if packed:
        raise GameError("packed 8SVX sound")
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(1)
        w.setframerate(rate)
        # 8-bit WAV is unsigned, the Amiga's samples are signed.
        w.writeframes(bytes(byte ^ 0x80 for byte in chunks[b"BODY"]))
    return out.getvalue()


def rip(files: dict[str, bytes]) -> dict[str, bytes]:
    """Return the files of the finished rip by path."""
    scores = read_archive(files["scores"])
    # The game looks among its loose sounds for what the archive lacks.
    sounds = {n[4:]: data for n, data in files.items() if n.startswith("sfx/")}
    sounds |= read_archive(files["insts"])
    out = Rip()
    for song, names in read_songs(files["dshell"]).items():
        score = scores[song]
        instruments = {}
        for slot in used_slots(score):
            name, sample = key = names[u32(score, slot) - 1]
            data = b""
            if u32(sounds[name], 0) == SAMPLED:
                data = unpack_sample(sounds[sample])
            instruments[slot] = Instrument(key, sounds[name], sample, data)
        out.add(song.removesuffix(".tiny"), score, instruments)
    recordings = {SOUNDS[n]: to_wav(data) for n, data in files.items() if n in SOUNDS}
    return out.files | recordings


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
    songs = [name for name in files if name.startswith("tiny.")]
    write_info(target, source, "desert", songs)
    sounds = [name for name in files if name.endswith(".wav")]
    instruments = len(files) - len(songs) - len(sounds)
    print(f"{target}: {len(songs)} songs, {instruments} instrument files")
    print(f"sounds: {', '.join(sounds) or 'none'}")


if __name__ == "__main__":
    main()
