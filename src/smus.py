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
"""Convert Sonix scores for games that play them their own way.

Such games keep standard SMUS scores but have their own player and instruments. The
songs are rebuilt as snx files with AIFF instruments, which the replayer plays plainly.
"""

import struct
from collections.abc import Iterable

from amigadisk import GameError, u32

VOICES = 4
REST, INSTRUMENT = 0x80, 0x81  # score events; lower ones are notes
CLOCK = 3579545  # NTSC, what the replayer reckons with

# Replayer events: a wait, or a byte pair
WAIT = 0xC000
SET_INSTRUMENT, SET_VOLUME = 0x80, 0x81
END = b"\xff\xff"
FULL = 127
TICKS = (96, 48, 24, 12, 6)  # from whole note to sixteenth


def chunk(tag: bytes, data: bytes) -> bytes:
    return tag + struct.pack(">I", len(data)) + data + bytes(len(data) % 2)


def to_aiff(data: bytes, attack: int, rate: int, notes: range, root: int) -> bytes:
    """Return a sample as AIFF for a range of notes, at its own rate for the root.

    What follows the attack repeats.
    """
    shift = 16 - rate.bit_length()
    rate80 = struct.pack(">HHHI", 0x400E - shift, rate << shift, 0, 0)
    frames = len(data)
    loop = (1, 1, 2) if attack < frames else (0, 0, 0)
    marks = ((1, attack), (2, frames))
    body = chunk(b"COMM", struct.pack(">HIH", 1, frames, 8) + rate80)
    body += chunk(
        b"MARK",
        struct.pack(">H", 2) + b"".join(struct.pack(">HIH", *m, 0) for m in marks),
    )
    body += chunk(
        b"INST",
        struct.pack(">6Bh6H", root, 0, notes[0], notes[-1], 1, FULL, 0, *loop, 0, 0, 0),
    )
    body += chunk(b"SSND", bytes(8) + data)
    return chunk(b"FORM", b"AIFF" + body)


def read_score(score: bytes) -> tuple[int, dict[int, str], list[bytes]]:
    """Return a score's tempo, its instruments by number, and its voices."""
    if score[:4] != b"FORM" or score[8:12] != b"SMUS":
        raise GameError("not a score")
    tempo, names, voices = 0, {}, []
    p = 12
    while p + 8 <= len(score):
        tag, size = score[p : p + 4], u32(score, p + 4)
        data = score[p + 8 : p + 8 + size]
        if tag == b"SHDR":
            tempo = struct.unpack_from(">H", data)[0]  # quarter notes in 128 minutes
        elif tag == b"INS1":
            names[data[0]] = data[4:].split(b"\0")[0].decode("latin1").lower()
        elif tag == b"TRAK":
            voices.append(data)
        p += 8 + size + size % 2
    return tempo, names, voices[:VOICES]


def to_ticks(length: int) -> int:
    """Return the ticks of a note length, at 24 to the quarter note."""
    ticks = TICKS[length & 7]
    return ticks * 3 // 2 if length & 8 else ticks


def write_snx(tempo: int, voices: Iterable[bytes], names: dict[int, str]) -> bytes:
    """Return a song from converted voices; they start on the first instrument."""
    # The replayer numbers the instruments in the order named, without gaps.
    first = min(names)
    numbers = [names.get(i, names[first]) for i in range(max(names) + 1)]
    tracks = [bytes((SET_INSTRUMENT, first)) + voice + END for voice in voices]
    tracks += [END] * (VOICES - len(tracks))
    return (
        struct.pack(">4I", *map(len, tracks))
        + struct.pack(">HH", 0xFF, tempo)
        + b"".join(tracks)
        + b"".join(name.encode("latin1") + b"\0" for name in numbers)
        + b"\0"
    )
