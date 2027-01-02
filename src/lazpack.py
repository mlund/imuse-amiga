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
"""Unpack the "LaZ" files of Donk! - The Samurai Duck!

A packed file is read from its end, and the unpacked data is made from its end too.
"""

from amigadisk import GameError

HEADER = 8  # the mark, the bits of a distance beyond eight, and the unpacked size


class _Bits:
    """Bits and whole bytes, from one stream that runs backwards."""

    def __init__(self, data: bytes) -> None:
        self.data, self.at = data, len(data)
        self._fill()

    def byte(self) -> int:
        self.at -= 1
        if self.at < HEADER:
            raise GameError("packed data ends too soon")
        return self.data[self.at]

    def _fill(self) -> None:
        self.bits, self.left = self.byte(), 8

    def bit(self) -> int:
        self.left -= 1
        bit = self.bits >> self.left & 1
        if not self.left and self.at > HEADER:
            self._fill()  # at once: a whole byte read next comes after these bits
        return bit

    def number(self) -> int:
        """Read as many bits as there are zeros before the first one."""
        size = 0
        while not self.bit():
            size += 1
        value = 1
        for _ in range(size):
            value = value * 2 + self.bit()
        return value


def unpack(packed: bytes) -> bytes:
    if packed[:3] != b"LaZ":
        raise GameError("not a LaZ file")
    size = int.from_bytes(packed[4:HEADER])
    bits, out = _Bits(packed), bytearray()  # out is back to front
    while len(out) < size:
        out += bytes(bits.byte() for _ in range(min(bits.number(), size - len(out))))
        while len(out) < size:
            length = bits.number() + 1
            distance = bits.byte()
            for _ in range(1 if length == 2 else packed[3]):
                distance = distance * 2 + bits.bit()
            if distance >= len(out):
                raise GameError("bad packed data")
            for _ in range(min(length, size - len(out))):
                out.append(out[-1 - distance])
            if len(out) < size and not bits.bit():
                break
    return bytes(reversed(out))
