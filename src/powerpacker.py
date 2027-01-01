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
"""Unpack PowerPacker data, which is packed from its end to its start."""

from amigadisk import GameError

TAG, HEADER = b"PP20", 8


def unpack(packed: bytes, tag: bytes = TAG) -> bytes:  # some games change the tag
    if packed[:4] != tag or len(packed) < HEADER + 4:
        raise GameError("not packed with PowerPacker")
    widths, skip = packed[4:HEADER], packed[-1]
    size = int.from_bytes(packed[-4:-1], "big")
    stream = int.from_bytes(packed[HEADER:-4], "big") >> skip
    left = 8 * (len(packed) - HEADER - 4) - skip
    bits = f"{stream:0{left}b}"[::-1]  # the last bit comes first
    at, out = 0, bytearray()

    def read(count: int) -> int:
        nonlocal at
        at += count
        if at > left:
            raise GameError("the packed data is cut short")
        return int(bits[at - count : at], 2)

    def read_sum(total: int, width: int) -> int:
        """Add numbers up to the first that isn't the highest."""
        while True:
            total += (number := read(width))
            if number != (1 << width) - 1:
                return total

    while len(out) < size:
        if not read(1):
            out += bytes(read(8) for _ in range(read_sum(1, 2)))
            if len(out) >= size:
                break
        kind = read(2)
        width, length = widths[kind], kind + 2
        if kind == 3:
            distance = read(width if read(1) else 7)
            length = read_sum(length, 3)
        else:
            distance = read(width)
        if distance >= len(out):
            raise GameError("the packed data is damaged")
        for _ in range(length):  # may overlap what it writes
            out.append(out[-distance - 1])
    return bytes(out[size - 1 :: -1])
