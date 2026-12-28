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
"""Unpack files that were packed with Crunch-Mania."""

import struct

from amigadisk import GameError

TAGS = b"CrM!", b"    "  # some games blank it out
HEADER = struct.Struct(">4sH2I")  # tag, room for unpacking in place, sizes
# Bits to read and what to add to them; the first ones have the shortest codes.
LENGTHS = (1, 2), (2, 4), (4, 8), (8, 24)
DISTANCES = (9, 32), (5, 0), (14, 544)
LITERALS = 23  # a length that means unpacked bytes follow instead
LITERAL_COUNTS = (14, 15), (5, 15)


def decrunch(packed: bytes) -> bytes:
    """Return the contents. Both they and the packed bits run from the end."""
    if len(packed) < HEADER.size + 2:
        raise GameError("not packed with Crunch-Mania")
    tag, _, size, packed_size = HEADER.unpack_from(packed)
    end = HEADER.size + packed_size
    if tag not in TAGS or len(packed) < end:
        raise GameError("not packed with Crunch-Mania")
    end -= 2
    # The last word tells how many bits of the one before are in use.
    at = 16 - int.from_bytes(packed[end : end + 2], "big")

    def bits(count: int) -> int:
        nonlocal at
        last = end - at // 8
        value = int.from_bytes(packed[last - 4 : last], "big") >> at % 8
        at += count
        return value & (1 << count) - 1

    def number(codes: tuple[tuple[int, int], ...]) -> int:
        code = 0
        while code < len(codes) - 1 and bits(1):
            code += 1
        count, base = codes[code]
        return base + bits(count)

    out = bytearray()
    while len(out) < size:
        if at > end * 8:
            raise GameError("damaged Crunch-Mania data")
        if bits(1):
            out.append(bits(8))
            continue
        length = number(LENGTHS)
        if length == LITERALS:
            out += bytes(bits(8) for _ in range(number(LITERAL_COUNTS)))
            continue
        distance = number(DISTANCES)
        for _ in range(length - (length > LITERALS)):  # may overlap what it writes
            out.append(out[-distance])
    return bytes(reversed(out))
