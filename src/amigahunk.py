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
"""Load and link Amiga executables: hides the hunk format and relocation."""

import struct
from collections.abc import Iterator

from amigadisk import GameError, u32

HUNK_HEADER, HUNK_CODE, HUNK_DATA, HUNK_BSS = 0x3F3, 0x3E9, 0x3EA, 0x3EB
HUNK_RELOC32, HUNK_SYMBOL, HUNK_END, HUNK_OVERLAY = 0x3EC, 0x3F0, 0x3F2, 0x3F5
CHIP_MEMORY = 0x40000000


def _read_relocs(longs: Iterator[int]) -> Iterator[tuple[int, int]]:
    """Yield where each pointer is in its hunk, and the hunk it points to."""
    while count := next(longs):
        target = next(longs)
        for _ in range(count):
            yield next(longs), target


def _skip_symbols(longs: Iterator[int]) -> None:
    while name_size := next(longs):
        for _ in range(name_size + 1):  # the name and its value
            next(longs)


def load_executable(exe: bytes, base: int) -> tuple[bytearray, dict[int, int]]:
    """Return the memory image at base, and its pointers by address."""
    longs = (value for (value,) in struct.iter_unpack(">I", exe))
    if (next(longs), next(longs)) != (HUNK_HEADER, 0):
        raise GameError("not an Amiga executable")
    _, first, last = next(longs), next(longs), next(longs)
    count = last - first + 1  # without overlays, which load later
    sizes = [(next(longs) & 0x3FFFFFFF) * 4 for _ in range(count)]
    starts = [base + sum(sizes[:i]) for i in range(count)]
    image, relocs, hunk = bytearray(sum(sizes)), {}, 0
    for tag in longs:
        kind = tag & 0x3FFFFFFF
        if kind in (HUNK_CODE, HUNK_DATA):
            size = next(longs) & 0x3FFFFFFF
            data = struct.pack(f">{size}I", *(next(longs) for _ in range(size)))
            start = starts[hunk] - base
            image[start : start + len(data)] = data
        elif kind == HUNK_BSS:
            next(longs)
        elif kind == HUNK_RELOC32:
            for at, target in _read_relocs(longs):
                relocs[starts[hunk] + at] = starts[target]
        elif kind == HUNK_SYMBOL:
            _skip_symbols(longs)
        elif kind == HUNK_END:
            hunk += 1
        elif kind == HUNK_OVERLAY:
            break
        else:
            raise GameError(f"unexpected hunk type {kind:#x}")
    pointers = {}
    for at, target in relocs.items():
        # Offsets may be negative, so the sum wraps as it does on the Amiga.
        pointers[at] = (u32(image, at - base) + target) & 0xFFFFFFFF
        struct.pack_into(">I", image, at - base, pointers[at])
    return image, pointers


class Assembler:
    """Collects code and data that refer to each other by label."""

    def __init__(self) -> None:
        self._data = bytearray()
        self._labels: dict[str, int] = {}
        self._pointers: dict[int, str] = {}
        self._branches: dict[int, str] = {}

    def label(self, name: str) -> None:
        if name in self._labels:
            raise ValueError(f"duplicate label {name}")
        self._labels[name] = len(self._data)

    def words(self, *items: int | str) -> None:
        """Add 16-bit words; a string adds a 32-bit pointer to that label."""
        if len(self._data) % 2:
            raise ValueError("words at an odd address; align(2) first")
        for item in items:
            if isinstance(item, str):
                self._pointers[len(self._data)] = item
                self._data += bytes(4)
            else:
                self._data += struct.pack(">H", item)

    def branch(self, opcode: int, label: str) -> None:
        """Add a short branch."""
        self._branches[len(self._data)] = label
        self.words(opcode)

    def blob(self, data: bytes) -> None:
        """Add bytes as they are; align(2) before any words that follow."""
        self._data += data

    def text(self, text: str) -> None:
        """Add a C string, padded so that words can follow."""
        self.blob(text.encode("latin1") + b"\0")
        self.align(2)

    def align(self, size: int, offset: int = 0) -> None:
        self._data += bytes((offset - len(self._data)) % size)

    def executable(self, memory: int = 0) -> bytes:
        """Link everything into one relocatable hunk."""
        self.align(4)
        for at, name in self._branches.items():
            distance = self._labels[name] - at - 2
            if not 0 < abs(distance) < 128:
                raise ValueError(f"branch to {name} out of range")
            self._data[at + 1] = distance & 0xFF
        for at, name in self._pointers.items():
            struct.pack_into(">I", self._data, at, self._labels[name])
        relocs = sorted(self._pointers)
        longs = len(self._data) // 4
        header = struct.pack(
            ">8I", HUNK_HEADER, 0, 1, 0, 0, longs | memory, HUNK_CODE, longs
        )
        table = struct.pack(f">{len(relocs)}I", *relocs)
        relocation = struct.pack(">3I", HUNK_RELOC32, len(relocs), 0) + table + bytes(4)
        return header + self._data + relocation + struct.pack(">I", HUNK_END)
