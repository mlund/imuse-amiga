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
"""Unpack ByteKiller data, which is packed from its end to its start."""

import struct

from amigadisk import GameError

WORD = struct.Struct(">I")


class _Bits:
    """Read bits from the last 32-bit word backwards."""

    def __init__(self, data: bytes, checked: bool) -> None:
        self.data = data
        self.at = len(data)
        self.size = self._read_word()
        self.checksum = self._read_word() if checked else 0
        self.word = self._read_word()
        self.checksum ^= self.word

    def _read_word(self) -> int:
        self.at -= WORD.size
        if self.at < 0:
            raise GameError("the packed data is cut short")
        return WORD.unpack_from(self.data, self.at)[0]

    def read(self, count: int) -> int:
        value = 0
        for _ in range(count):
            bit = self.word & 1
            self.word >>= 1
            if not self.word:  # the top bit only marks the end of a word
                self.word = self._read_word()
                self.checksum ^= self.word
                bit = self.word & 1
                self.word = self.word >> 1 | 1 << 31
            value = value << 1 | bit
        return value


def unpack(data: bytes, near: bool = False) -> bytes:
    """Unpack a file, and check its checksum.

    A variant repeats only what is near, and has no checksum.
    """
    bits = _Bits(data, checked=not near)
    out = bytearray()  # backwards

    def add_new(count: int) -> None:
        out.extend(bits.read(8) for _ in range(count))

    def repeat(count: int, offset_bits: int) -> None:
        offset = bits.read(offset_bits)
        if not 0 < offset <= len(out):
            raise GameError("the packed data is damaged")
        for _ in range(count):
            out.append(out[-offset])

    while len(out) < bits.size:
        if not bits.read(1):
            if bits.read(1):
                repeat(2, 8)
            else:
                add_new(bits.read(3) + 1)
            continue
        kind = bits.read(2)
        if kind < 2:
            repeat(kind + 3, 8 if near else kind + 9)
        elif kind == 2:
            count = bits.read(8)
            repeat(*((count + 5, 8) if near else (count + 1, 12)))
        else:
            add_new(bits.read(7 if near else 8) + 9)
    if (not near and bits.checksum) or len(out) != bits.size:
        raise GameError("the packed data is damaged")
    return bytes(reversed(out))
