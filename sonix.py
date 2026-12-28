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
"""Write Sonix songs the way UADE and EaglePlayer want them."""

from collections.abc import Hashable, Iterator
from dataclasses import dataclass

from amigadisk import GameError, u32

VOICES = range(48, 64, 4)  # where a song keeps the offsets of its voices
INSTRUMENT_SLOTS = range(64, 320, 4)  # and its instrument numbers
SILENT_VOICE = bytes(6) + b"\xff\xff"  # blanks, then the end mark
SAMPLED, SYNTHETIC = 2, 1  # kinds of instrument


@dataclass
class Instrument:
    key: Hashable  # equal for instruments that can share a file
    data: bytes
    sample_key: Hashable
    sample: bytes


def used_slots(score: bytes) -> Iterator[int]:
    """Yield the places in a song that hold an instrument number."""
    return (slot for slot in INSTRUMENT_SLOTS if u32(score, slot))


class Rip:
    """Collects songs and the instruments they share, as files by path."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self._instruments: dict[Hashable, bytes] = {}
        self._samples: dict[Hashable, bytes] = {}

    def add(self, name: str, score: bytes, instruments: dict[int, Instrument]) -> None:
        """Add a song, given its instruments by the slot they go in."""
        out = bytearray(score)
        for slot, instrument in instruments.items():
            # The replayer wants four-letter file names in place of numbers.
            label = b"IN%02d" % (len(self._instruments) + 1)
            label = self._instruments.setdefault(instrument.key, label)
            out[slot : slot + 4] = label
            data = instrument.data
            if u32(data, 0) == SAMPLED:
                sample = b"SS%02d" % (len(self._samples) + 1)
                sample = self._samples.setdefault(instrument.sample_key, sample)
                data = data[:4] + sample + data[8:]
                self.files[f"Instruments/{sample.decode()}.ss"] = instrument.sample
            elif u32(data, 0) != SYNTHETIC:
                raise GameError(f"{name}: unknown kind of instrument")
            self.files[f"Instruments/{label.decode()}.instr"] = data
        for voice in VOICES:
            start = u32(score, voice)
            if score[start : start + 8] == SILENT_VOICE:
                # UADE rejects the song unless a silent voice is only the end mark.
                out[voice : voice + 4] = (start + 6).to_bytes(4, "big")
        self.files[f"tiny.{name}"] = bytes(out)
