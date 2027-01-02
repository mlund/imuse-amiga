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
"""Unpack files that were packed with Pack-Ice.

Version 1 has its header at the end, and for that a function of its own.
"""

from amigadisk import GameError, u32

SIGNATURE = b"Ice!"
LATER = b"ICE!"  # from version 2.31, which reads the bits by the byte
HEADER = 12
# How many bytes follow as they are: bits to read, and what to add. All ones in those
# bits means to try the next.
LITERALS = ((2, 2), (2, 5), (3, 8), (8, 15), (15, 270))
EARLY_LITERALS = (*LITERALS[:3], (10, 15))
# How long a match is, and how far back: bits to read, and what to add
LENGTHS = ((0, 2), (0, 3), (1, 4), (2, 6), (10, 10))
DISTANCES = ((8, 32), (5, 0), (12, 288))
SHORT_DISTANCES = ((6, 0), (9, 64))  # for matches of two bytes


class _Bits:
    """Reads the packed data from its end to its start, as the packer meant it to."""

    def __init__(self, data: bytes, size: int) -> None:
        self.data, self.at, self.size = data, len(data), size
        self.bits = self.more()

    def more(self) -> int:
        """Return the next byte or long, with its first bit highest."""
        self.at -= self.size
        more = self.data[self.at : self.at + self.size]
        return int.from_bytes(more, "big") << 32 - 8 * self.size

    def one(self) -> int:
        self.bits <<= 1
        if not self.bits & 0xFFFFFFFF:  # that was the mark after the last
            self.bits = self.more() << 1 | 1 << 32 - 8 * self.size
        bit = self.bits >> 32 & 1
        self.bits &= 0xFFFFFFFF
        return bit

    def number(self, size: int) -> int:
        value = 0
        for _ in range(size):
            value = value << 1 | self.one()
        return value

    def byte(self) -> int:
        self.at -= 1
        return self.data[self.at]

    def choose(self, table: tuple[tuple[int, int], ...]) -> int:
        """Read a one for each entry to skip, and then the number for the next."""
        index = 0
        while index < len(table) - 1 and self.one():
            index += 1
        size, least = table[index]
        return least + self.number(size)


def unpack(packed: bytes) -> bytes:
    if packed[:4] not in (SIGNATURE, LATER):
        raise GameError("not packed with Pack-Ice")
    later = packed[:4] == LATER
    bits = _Bits(packed[: u32(packed, 4)], 1 if later else 4)
    out = _unpack(bits, u32(packed, 8), LITERALS, later)
    if bits.at < HEADER or bits.one():
        raise GameError("damaged, or a picture")  # which would need another step
    return out


def unpack_early(packed: bytes) -> bytes:
    """Unpack a file of version 1, which has its size and tag at the end."""
    if packed[-4:] != SIGNATURE:
        raise GameError("not packed with Pack-Ice 1")
    bits = _Bits(packed[:-8], 4)
    out = _unpack(bits, u32(packed, len(packed) - 8), EARLY_LITERALS)
    if bits.at:
        raise GameError("the packed data is damaged")
    return out


def _unpack(
    bits: _Bits, size: int, literals: tuple[tuple[int, int], ...], later: bool = False
) -> bytes:
    out = bytearray()  # back to front
    while True:
        if bits.one():
            out += bytes(bits.byte() for _ in range(_count_literals(bits, literals)))
        if len(out) >= size:
            break
        length = bits.choose(LENGTHS)
        back = bits.choose(SHORT_DISTANCES if length == 2 else DISTANCES)
        distance = back + length
        if later:
            distance = distance - 1 if back else 1
        for _ in range(length):
            out.append(out[-distance])
    return bytes(out[size - 1 :: -1])


def _count_literals(bits: _Bits, literals: tuple[tuple[int, int], ...]) -> int:
    if not bits.one():
        return 1
    for size, least in literals:
        value = bits.number(size)
        if value != (1 << size) - 1:
            return least + value
    return least + value
