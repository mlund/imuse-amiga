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
"""Read disks in Rob Northen's PDOS format.

A track has twelve sectors, each after its own sync. They are scrambled with a number
that is the same for the whole disk. It isn't stored, but follows from any sector's
header, as that has known contents: the sector, the track and a checksum.
"""

from amigadisk import GameError, ipf_blocks, join_odd_even

TRACKS, SECTORS, SIZE = 160, 12, 512


def _checksum(data: bytes) -> bytes:
    even = odd = 0
    for i in range(0, len(data), 2):
        even ^= data[i]
        odd ^= data[i + 1]
    return join_odd_even(bytes((even, odd)))


def read_disk(ipf: bytes) -> bytes:
    """Return the sectors in order. Tracks in another format are left blank."""
    disk, counts = bytearray(TRACKS * SECTORS * SIZE), [0] * TRACKS
    key = None
    for track, raw in ipf_blocks(ipf):
        if len(raw) != 4 + SIZE + 1:
            continue
        sector, data = counts[track], raw[4 : 4 + SIZE]
        counts[track] += 1
        known = bytes((sector | 0x80, track)) + _checksum(data)
        header = join_odd_even(raw[:4])
        this_key = bytes(a ^ b for a, b in zip(header, known, strict=True))
        key = key or this_key
        if this_key != key or sector >= SECTORS:
            raise GameError(f"unreadable sector on track {track}")
        data = join_odd_even(data)
        start = (track * SECTORS + sector) * SIZE
        # each four bytes are scrambled with the four before
        plain = bytes(a ^ b for a, b in zip(data, key + data, strict=False))
        disk[start : start + SIZE] = plain
    if key is None or any(count not in (0, SECTORS) for count in counts):
        raise GameError("not a whole PDOS disk")
    return bytes(disk)
