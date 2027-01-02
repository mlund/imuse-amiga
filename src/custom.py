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
"""The DeliTracker side of a custom module: what is the same whatever it plays."""

from collections.abc import Container, Iterable
from itertools import pairwise

from amigahunk import Assembler

JSR, RTS = 0x4EB9, 0x4E75
BRA, BNE, BEQ = 0x6000, 0x6600, 0x6700
BHI, BLS, BCS = 0x6200, 0x6300, 0x6500
SAVE = (0x48E7, 0x3F3E)  # movem.l d2-d7/a2-a6,-(sp)
RESTORE = (0x4CDF, 0x7CFC)
CALL_A0 = 0x4E90
SET_INT_VECTOR = 0xFF5E  # -162(a6)
PAL_CLOCK = 709379


def add_header(asm: Assembler, version: str, subsongs: int) -> None:
    """Add the tags; the caller adds the labels they refer to."""
    asm.words(0x70FF, RTS)
    asm.blob(b"DELIRIUM")
    asm.words("tags")
    asm.text(f"$VER: {version} 1.0")
    asm.label("tags")
    tags = {
        5: "player_name",
        6: "author",
        10: "interrupt",
        14: "subsong_count",
        15: "init_player",
        16: "end_player",
        17: "init_sound",
        18: "end_sound",
        30: "subsong_range",
        47: "title_pointer",
    }
    asm.words(0x8000, 0x4455, 0, 1)  # DTP_CustomPlayer
    for tag, name in tags.items():
        asm.words(0x8000, 0x4454 + tag, name)
    asm.words(0, 0)
    asm.label("title_pointer")
    asm.words("title")
    asm.label("subsong_range")
    asm.words(1, 1, subsongs)
    asm.label("subsong_count")
    asm.words(0x7001, 0x7200 | subsongs, RTS)


def add_setup(asm: Assembler, frame: int) -> None:
    """Add what claims and frees the audio channels; frame is the timer's value."""
    asm.label("init_player")
    asm.words(*SAVE)
    asm.words(0x206D, 76, CALL_A0, 0x4A80)  # dtg_AudioAlloc
    asm.branch(BNE, "init_failed")
    asm.words(0x3B7C, frame, 54)  # dtg_Timer
    asm.words(0x45F9, "servers", 0x47F9, "old_servers")  # a2, a3
    asm.words(0x7607)  # d3: number of the first audio interrupt
    asm.label("next_server")
    asm.words(0x2003, 0x224A, 0x2C78, 4, 0x4EAE, SET_INT_VECTOR, 0x26C0)
    asm.words(0x45EA, 22, 0x5283, 0x0C43, 11)
    asm.branch(BNE, "next_server")
    asm.words(0x7000)
    asm.branch(BRA, "init_done")
    asm.label("init_failed")
    asm.words(0x70FF)
    asm.label("init_done")
    asm.words(*RESTORE, RTS)

    asm.label("end_player")
    asm.words(*SAVE)
    asm.words(0x47F9, "old_servers", 0x7607)
    asm.label("next_old")
    asm.words(0x2003, 0x225B, 0x2C78, 4, 0x4EAE, SET_INT_VECTOR)
    asm.words(0x5283, 0x0C43, 11)
    asm.branch(BNE, "next_old")
    asm.words(0x206D, 80, CALL_A0, *RESTORE, RTS)  # dtg_AudioFree


def find_addresses(data: bytes, load: int, targets: Container[int]) -> set[int]:
    """Return where `data`, made to run at `load`, has an address among the targets."""
    return {
        load + at
        for at in range(0, len(data) - 3, 2)
        if int.from_bytes(data[at : at + 4]) in targets
    }


def add_parts(
    asm: Assembler, parts: dict[int, bytes], addresses: set[int], labels: Iterable[int]
) -> None:
    """Add code and data made to run at fixed places, so that they run anywhere.

    The keys of `parts` are those places. `addresses` is where there is an address to
    change, and `labels` the places the caller needs; they become `at_` and the place.
    """
    values = {}
    for load, data in parts.items():
        for at in addresses:
            if load <= at < load + len(data):
                values[at] = int.from_bytes(data[at - load : at - load + 4])
    wanted = {*labels, *values.values()}
    for load, data in parts.items():
        end = load + len(data)
        asm.align(4)
        edges = {load, end, *wanted, *values, *(at + 4 for at in values)}
        for at, after in pairwise(sorted(e for e in edges if load <= e <= end)):
            if at in wanted:
                asm.label(f"at_{at:x}")
            if at in values:
                asm.words(f"at_{values[at]:x}")
            else:
                asm.blob(data[at - load : after - load])


def add_servers(asm: Assembler, handlers: list[str]) -> None:
    """Add the interrupt servers, given the label of each channel's handler."""
    asm.label("old_servers")
    asm.words(*[0] * 8)
    asm.label("servers")  # struct Interrupt
    for handler in handlers:
        asm.words(0, 0, 0, 0, 0x0200, "player_name", 0, 0, handler)


def add_texts(asm: Assembler, player: str, title: str, author: str) -> None:
    for name, text in (("player_name", player), ("title", title), ("author", author)):
        asm.label(name)
        asm.text(text)
