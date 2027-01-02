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
"""Unpack Fire-Pack, an Atari ST packer that found its way to the Amiga.

The data is packed, and so unpacked, from the end to the start.
"""

from amigadisk import GameError, u32

TAG, HEADER_BYTES = b"FIRE", 12

# How many bytes come as they are: bits to read until not all are 1, and what to add
RUNS = ((2, 2), (2, 5), (3, 8), (10, 15))
OFFSETS = ((4, 0), (8, 0x10), (12, 0x110), (16, 0x1110))  # bits, and what to add
LENGTHS = ((4, 5), (6, 21), (8, 85))


class _Bits:
    """Reads bits from the end, from bytes that are mixed with the data."""

    def __init__(self, data: bytes) -> None:
        self._data = data
        self._at = len(data)
        self._bits = self.byte()

    def byte(self) -> int:
        self._at -= 1
        if self._at < HEADER_BYTES:
            raise GameError("the packed data is damaged")
        return self._data[self._at]

    def read(self, count: int) -> int:
        value = 0
        for _ in range(count):
            self._bits <<= 1
            if not self._bits & 0xFF:  # the last 1 marks the end
                self._bits = self.byte() << 1 | 1
            value = value << 1 | self._bits >> 8 & 1
            self._bits &= 0xFF
        return value


def unpack(packed: bytes) -> bytes:
    if packed[:4] != TAG or not HEADER_BYTES < u32(packed, 4) <= len(packed):
        raise GameError("not packed with Fire-Pack")
    size = u32(packed, 8)
    bits = _Bits(packed[: u32(packed, 4)])
    out = bytearray()  # backwards
    while True:
        for _ in range(_read_run(bits)):
            out.append(bits.byte())
        if len(out) >= size:
            break
        _unpack_string(bits, out)
    if len(out) != size:
        raise GameError("the packed data is damaged")
    return bytes(reversed(out))


def _read_run(bits: _Bits) -> int:
    if not bits.read(1):
        return 0
    if not bits.read(1):
        return 1
    for width, least in RUNS:
        count = least + bits.read(width)
        if count != least + (1 << width) - 1:
            break
    return count


def _unpack_string(bits: _Bits, out: bytearray) -> None:
    kind = bits.read(2)
    if kind == 0:
        if length := bits.read(2):
            width, least = LENGTHS[length - 1]
            length = least + bits.read(width)
            _copy(out, length, _read_offset(bits, bits.read(2)))
        elif count := _read_offset(bits, bits.read(2)):
            out += out[-1:] * (count + 1)
    elif kind == 1:
        _copy(out, 2, bits.read(8))
    elif kind == 3 and not bits.read(1):
        out.append(1 << bits.read(3))
    else:
        length = 3 if kind == 2 else 4 + bits.read(1)
        if near := bits.read(2):
            _copy(out, length, _read_offset(bits, near - 1))
        else:
            out += {3: b"\0", 4: out[-1:], 5: b"\xff"}[length]


def _read_offset(bits: _Bits, kind: int) -> int:
    width, least = OFFSETS[kind]
    return least + bits.read(width)


def _copy(out: bytearray, length: int, offset: int) -> None:
    if offset + length > len(out):
        raise GameError("the packed data is damaged")
    for _ in range(length):  # a copy may run into itself
        out.append(out[-offset - length])
