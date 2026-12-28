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
"""Unpack Amiga executables that were packed with Imploder."""

import struct

from amigadisk import GameError, u32
from amigahunk import HUNK_BSS, HUNK_CODE, HUNK_DATA, HUNK_HEADER

# The unpacker ends with its first bits and then these tables, by match length.
LITERAL_BASES = bytes((6, 10, 10, 18))
LITERAL_BITS, FAR, FARTHEST, DISTANCE_BITS = 4, 0x52, 0x5A, 0x62
SHORT_LITERAL_BITS = 0  # within LITERAL_BITS; the long ones follow
LONG_LITERAL_BITS = 4
START = bytes.fromhex("6000feb8")  # the code just before the first bits
ADD_SIZE = bytes.fromhex("d3fc")  # adda.l #size,a1: how much is packed
WHOLE_BYTE = 0x80  # flag: a distance starts with eight more bits


class _Bits:
    """Reads bytes and bits backwards."""

    def __init__(self, data: bytes, end: int, first: int) -> None:
        self._data, self._at, self._buffer = data, end, first

    def byte(self) -> int:
        self._at -= 1
        return self._data[self._at]

    def bits(self, count: int, value: int = 0) -> int:
        """Return value with that many bits added below it."""
        for _ in range(count):
            self._buffer <<= 1
            if not self._buffer & 0xFF:  # only the end marker is left
                self._buffer = self.byte() << 1 | self._buffer >> 8
            value = value << 1 | self._buffer >> 8
            self._buffer &= 0xFF
        return value

    def ones(self, most: int) -> int:
        """Count ones up to a zero or the most."""
        count = 0
        while count < most and self.bits(1):
            count += 1
        return count


def explode(exe: bytes, base: int) -> tuple[bytearray, dict[int, int]]:
    """Return the memory image at base, and its pointers by address."""
    if struct.unpack_from(">2I", exe) != (HUNK_HEADER, 0):
        raise GameError("not an Amiga executable")
    count = u32(exe, 8)
    sizes = [(u32(exe, 20 + 4 * i) & 0x3FFFFFFF) * 4 for i in range(count)]
    code, data = _packed_hunks(exe, 20 + 4 * count)
    stream = _unpack(code, data)
    # The last three hunks are the unpacker's, and the first starts it.
    return _link(stream, sizes[1:-3], base)


def _packed_hunks(exe: bytes, at: int) -> tuple[bytes, bytes]:
    """Return the unpacker and what it unpacks, the last two hunks with contents."""
    found = []
    while at < len(exe):
        kind = u32(exe, at) & 0x3FFFFFFF
        if kind in (HUNK_CODE, HUNK_DATA):
            size = u32(exe, at + 4) * 4
            found.append(exe[at + 8 : at + 8 + size])
            at += 8 + size
        else:
            at += 8 if kind == HUNK_BSS else 4
    if len(found) < 2 or LITERAL_BASES not in found[-2] or START not in found[-2]:
        raise GameError("not packed with Imploder")
    return found[-2], found[-1]


def _unpack(code: bytes, data: bytes) -> bytes:
    start = code.index(START) + len(START)
    literals, first, _, left = struct.unpack_from(">H2BI", code, start)
    tables = code[code.index(LITERAL_BASES) :]
    bits = _Bits(data, u32(code, code.index(ADD_SIZE) + 2), first)
    out = bytearray()
    while True:
        out += bytes(bits.byte() for _ in range(literals))
        left -= 1
        if not left:
            return bytes(out)
        ones = bits.ones(5)
        size = ones + 2 if ones < 4 else bits.bits(3) + 6 if ones == 4 else bits.byte()
        kind = min(ones, 3)
        extra = tables[LITERAL_BITS:]
        if not bits.bits(1):
            literals = bits.bits(1)
        elif not bits.bits(1):
            literals = 2 + bits.bits(extra[SHORT_LITERAL_BITS + kind])
        else:
            literals = tables[kind] + bits.bits(extra[LONG_LITERAL_BITS + kind])
        reach = bits.ones(2)
        distance = 1
        if reach:
            table = (FAR, FARTHEST)[reach - 1]
            distance += struct.unpack_from(">H", tables, table + 2 * kind)[0]
        width = tables[DISTANCE_BITS + 4 * reach + kind]
        high = bits.byte() if width & WHOLE_BYTE else 0
        distance += bits.bits(width & 0xF, high)
        for _ in range(size):  # may overlap what it writes
            out.append(out[-distance])


def _link(
    stream: bytes, sizes: list[int], base: int
) -> tuple[bytearray, dict[int, int]]:
    """Lay out the hunks one after the other. Each has parts, then a negative long."""
    starts = [base + sum(sizes[:i]) for i in range(len(sizes))]
    image, pointers = bytearray(sum(sizes)), {}
    longs = (value for (value,) in struct.iter_unpack(">I", stream))
    for start in starts:
        while not (head := next(longs)) & 0x80000000:
            if not head & 0x40000000:
                contents = struct.pack(f">{head}I", *(next(longs) for _ in range(head)))
                image[start - base : start - base + len(contents)] = contents
                continue
            while pointer_count := next(longs):
                target, at = starts[next(longs)], start
                for _ in range(pointer_count):
                    at += next(longs)
                    pointers[at] = (u32(image, at - base) + target) & 0xFFFFFFFF
    for at, target in pointers.items():
        struct.pack_into(">I", image, at - base, target)
    return image, pointers
