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
"""Unpack data packed with Rob Northen's ProPack, by either of its methods."""

from collections.abc import Callable

from amigadisk import GameError, u32

HEADER_BYTES = 18
MANY_BYTES = -1  # a size that means unpacked bytes follow instead


class _Bits:
    """Reads bytes, and bits from bytes taken from the same stream when needed."""

    def __init__(self, data: bytes) -> None:
        self._data, self._at = data, 0
        self._buffer = self._left = 0

    def bytes(self, count: int) -> bytes:
        self._at += count
        if self._at > len(self._data):
            raise GameError("the packed data is cut short")
        return self._data[self._at - count : self._at]

    def byte(self) -> int:
        return self.bytes(1)[0]

    def bit(self, value: int = 0) -> int:
        """Return value with a bit added below it."""
        if not self._left:
            self._buffer, self._left = self.byte(), 8
        self._left -= 1
        return value << 1 | self._buffer >> self._left & 1


class _WordBits:
    """Reads words with the lowest bit first, and whole bytes from between them."""

    def __init__(self, data: bytes) -> None:
        self._data, self._at = data, 0
        self._buffer = self._left = 0

    def bytes(self, count: int) -> bytes:
        data = self._data[self._at : self._at + count]
        if len(data) != count:
            raise GameError("the packed data is cut short")
        self._at += count
        return data

    def number(self, size: int) -> int:
        value = 0
        for i in range(size):
            if not self._left:
                # The last word may have only one byte
                word = self._data[self._at : self._at + 2]
                self._buffer, self._left = int.from_bytes(word, "little"), 16
                self._at += 2
            value |= (self._buffer & 1) << i
            self._buffer >>= 1
            self._left -= 1
        return value


class _Codes:
    """Numbers whose sizes in bits are packed in turn."""

    def __init__(self, bits: _WordBits) -> None:
        self._bits = bits
        lengths = [bits.number(4) for _ in range(bits.number(5))]
        self._sizes: dict[tuple[int, int], int] = {}
        code = 0
        for length in range(1, 16):
            for size, used in enumerate(lengths):
                if used == length:
                    self._sizes[length, code] = size
                    code += 1
            code <<= 1

    def read(self) -> int:
        code = 0
        for length in range(1, 16):
            code = code << 1 | self._bits.number(1)
            if (size := self._sizes.get((length, code))) is not None:
                return size if size < 2 else self._bits.number(size - 1) | 1 << size - 1
        raise GameError("the packed data is damaged")


def unpack(data: bytes, signature: bytes) -> bytes:
    """Unpack data of method 2. Some games have their own signature."""
    return _check(data, signature, _unpack)


def unpack_huffman(data: bytes, signature: bytes) -> bytes:
    """Unpack data of method 1."""
    return _check(data, signature, lambda packed: _unpack_huffman(packed, u32(data, 4)))


def _check(data: bytes, signature: bytes, unpacker: Callable[[bytes], bytes]) -> bytes:
    if data[:4] != signature:
        raise GameError("not packed with ProPack")
    size, packed_size = u32(data, 4), u32(data, 8)
    packed = data[HEADER_BYTES : HEADER_BYTES + packed_size]
    out = unpacker(packed)
    sums = int.from_bytes(data[12:14], "big"), int.from_bytes(data[14:16], "big")
    if len(out) != size or (_checksum(out), _checksum(packed)) != sums:
        raise GameError("the packed data is damaged")
    return out


def _unpack_huffman(packed: bytes, size: int) -> bytes:
    bits, out = _WordBits(packed), bytearray()
    bits.number(2)  # flags that mean nothing here
    while len(out) < size:
        literals, distances, lengths = _Codes(bits), _Codes(bits), _Codes(bits)
        for left in reversed(range(bits.number(16))):
            out += bits.bytes(literals.read())
            if left:
                distance, length = distances.read() + 1, lengths.read() + 2
                if distance > len(out):
                    raise GameError("the packed data is damaged")
                for _ in range(length):  # may overlap what it writes
                    out.append(out[-distance])
    return bytes(out)


def _unpack(packed: bytes) -> bytes:
    bits, out = _Bits(packed), bytearray()
    bits.bit(bits.bit())  # flags that mean nothing here
    while True:
        if not bits.bit():
            out.append(bits.byte())
            continue
        size, far = _match(bits)
        if size == MANY_BYTES:
            count = 0
            for _ in range(4):
                count = bits.bit(count)
            out += bits.bytes(4 * (count + 3))
        elif size:
            high = _high_byte(bits) if far else 0
            distance = high << 8 | bits.byte()
            if distance >= len(out):
                raise GameError("the packed data is damaged")
            for _ in range(size):  # may overlap what it writes
                out.append(out[-distance - 1])
        elif not bits.bit():  # else the next part follows
            return bytes(out)


def _match(bits: _Bits) -> tuple[int, bool]:
    """Return how much to copy, 0 at the end of a part, and if it may be far away."""
    if not bits.bit():
        size = bits.bit(2)
        if bits.bit():
            size = bits.bit(size - 1)
        return (size if size < 9 else MANY_BYTES), True
    if not bits.bit():
        return 2, False
    if not bits.bit():
        return 3, True
    extra = bits.byte()
    return (extra + 8 if extra else 0), True


def _high_byte(bits: _Bits) -> int:
    if not bits.bit():
        return 0
    value = bits.bit()
    if bits.bit():
        value = bits.bit(value) | 4
        return value if bits.bit() else bits.bit(value)
    return value or bits.bit(1)


def _checksum(data: bytes) -> int:
    """Return the CRC-16 of data."""
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = crc >> 1 ^ (0xA001 if crc & 1 else 0)
    return crc
