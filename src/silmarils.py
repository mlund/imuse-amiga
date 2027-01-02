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
"""Unpack the `.co` files of games by Silmarils."""

from amigadisk import GameError

KIND = (
    0xA0  # in the high half of the first byte; the files of other kinds aren't packed
)
HEADER, TABLE_BYTES = 6, 8


class _Bits:
    def __init__(self, data: bytes) -> None:
        self._data, self._at = data + bytes(4), 0
        self._end = 8 * len(data) + 16  # one file lacks its last bits

    def read(self, count: int) -> int:
        start = self._at >> 3
        value = int.from_bytes(self._data[start : start + 4], "big")
        value >>= 32 - (self._at & 7) - count
        self._at += count
        if self._at > self._end:
            raise GameError("the packed data is damaged")
        return value & (1 << count) - 1

    def add_up(self, count: int) -> int:
        """Add numbers up to the first that isn't the largest possible."""
        total = 0
        while (value := self.read(count)) == (1 << count) - 1:
            total += value
        return total + value


def unpack(packed: bytes) -> bytes:
    if len(packed) < HEADER + TABLE_BYTES or packed[0] & 0xF0 != KIND:
        raise GameError("not a packed file by Silmarils")
    if not any(packed[4:6]):
        raise GameError("the main file, which has a longer header")
    size = int.from_bytes(packed[1:4], "big") - HEADER
    widths = packed[HEADER : HEADER + TABLE_BYTES]
    bits = _Bits(packed[HEADER + TABLE_BYTES :])
    out = bytearray()
    while len(out) < size:
        if bits.read(1):
            out += bytes(bits.read(8) for _ in range(bits.add_up(2) + 1))
            if len(out) >= size:
                break
        kind = bits.read(3)
        distance = bits.read(widths[kind]) + 1
        length = (kind & 3 or bits.add_up(3) + 4) + 1
        if distance > len(out):
            raise GameError("the packed data is damaged")
        for _ in range(length):  # a copy may run into itself
            out.append(out[-distance])
    return bytes(out)
