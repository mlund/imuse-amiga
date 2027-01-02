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
"""Unpack data that starts with "GP", which is packed from its end to its start.

The packer's name isn't known. Space Job has its unpacker.
"""

from collections.abc import Callable

from amigadisk import GameError, u32

TAG, HEADER, METHODS = b"GP", 12, 3  # repeats, and then runs
LONG = 0xC000
FARTHEST = {3: 0x401, 5: 0x2C01}  # by kind of code, for a pair from LONG
FAR = {4: 0xC01, 6: 0x3401, 7: 0x5401, 8: 0x7401, 9: 0x9401}
NEAR, RAMP, NEAR_STEP = 10, 26, 63
RAMP_STEPS = (-0x80, 0, 0x100, 0x200)


def unpack(packed: bytes) -> bytes:
    if packed[:2] != TAG or int.from_bytes(packed[6:8], "big") != METHODS:
        raise GameError("not packed in a known way")
    body = packed[HEADER : HEADER + u32(packed, 8)]
    try:
        out = _undo_runs(_undo_repeats(body))
    except (StopIteration, IndexError):
        raise GameError("the packed data is damaged") from None
    if len(out) != u32(packed, 2):
        raise GameError("the packed data is damaged")
    return bytes(out)


def _undo_repeats(body: bytes) -> bytes:
    at = len(body)

    def take() -> int:
        nonlocal at
        if not at:
            raise GameError("the packed data is cut short")
        at -= 1
        return body[at]

    out = bytearray()  # backwards
    # Each file picks the bytes it uses least as codes
    codes = {take(): kind for kind in range(RAMP + 1)}
    while at:
        byte = take()
        kind = codes.get(byte)
        if kind is None:
            out.append(byte)
            continue
        value = take()
        if not value or ((kind == 1 or NEAR <= kind < RAMP) and value < 4):
            out.append(byte)  # the code stands for itself
            continue
        if kind == RAMP:
            _add_ramp(out, value, take)
            at += 1  # the last step isn't used
            continue
        count, offset = _read_repeat(kind, value, take)
        for _ in range(count):
            out.append(out[-offset])
    return bytes(reversed(out))


def _read_repeat(kind: int, value: int, take: Callable[[], int]) -> tuple[int, int]:
    """Return how many bytes to repeat, and from how far."""
    if kind == 0:
        return 7, value
    if kind == 1 or kind >= NEAR:
        return (value & 3) + 3, (value >> 2) + max(kind - NEAR + 1, 0) * NEAR_STEP
    pair = value << 8 | take()
    if kind == 2:
        return (value >> 2) + 3, (pair & 0x3FF) + 1
    if kind not in FARTHEST:
        return (value >> 5) + 4, (pair & 0x1FFF) + FAR[kind]
    if pair >= LONG:
        return (pair & 7) + 4, ((pair & 0x3FFF) >> 3) + FARTHEST[kind]
    return (4, pair) if kind == 3 else (take() or 0x10000, pair - 0x100)


def _add_ramp(out: bytearray, value: int, take: Callable[[], int]) -> None:
    """Add longs that each differ from the next by a byte, as in tables of addresses."""
    long = sum(take() << 8 * i for i in range(4))
    for _ in range((value & 0x3F) + 1):
        out += long.to_bytes(4, "little")
        long = long - take() - RAMP_STEPS[value >> 6] & 0xFFFFFFFF


def _undo_runs(data: bytes) -> bytearray:
    zeros, three, run = data[:3]
    source = iter(data[3:])
    out = bytearray()
    for byte in source:
        if byte not in (zeros, three, run) or not (value := next(source)):
            out.append(byte)
        elif byte == three and byte != zeros:
            out += bytes([value]) * 3
        else:
            count, value = (value, 0) if byte == zeros else (next(source), value)
            if count < 3:  # a longer number follows
                size = 4 if count == 2 else 2
                count = int.from_bytes((next(source) for _ in range(size)), "big")
            out += bytes([value]) * count
    return out
