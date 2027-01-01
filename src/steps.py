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
"""Play songs as a list of steps, for games whose own player needs the system.

A script works out what the game would have the sound chip do, and when. The module this
makes only carries that out.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import NamedTuple

from amigahunk import CHIP_MEMORY, Assembler
from custom import (
    BEQ,
    BNE,
    CALL_A0,
    JSR,
    RESTORE,
    RTS,
    SAVE,
    add_header,
    add_servers,
    add_setup,
    add_texts,
)

CHANNELS = 4
DEFAULT_TIMER = 14187  # 50 Hz, until the first step sets its own
PERIOD, VOLUME = 0xA6, 0xA8  # registers of the first channel; the next are 16 apart

# In screen lines. A channel plays up to four more samples before it stops.
STOP_LINES, START_LINES = 10, 4
JMP = 0x4EF9
THE_END = 1  # in place of a timer


class Start(NamedTuple):
    """A note. The samples are named, and their lengths are in words."""

    sample: str
    length: int
    loop: str
    loop_length: int
    period: int
    volume: int


@dataclass
class Step:
    """What happens at one time. Zero leaves the timer as it was."""

    wait: int  # ticks before it
    timer: int = 0
    stops: set[int] = field(default_factory=set)
    starts: dict[int, Start] = field(default_factory=dict)
    writes: list[tuple[int, int]] = field(default_factory=list)  # to other registers


class Credits(NamedTuple):
    title: str
    game: str
    author: str
    year: int


def build_module(
    credits: Credits, songs: Iterable[Iterable[Step]], samples: dict[str, bytes]
) -> bytes:
    songs = list(songs)
    asm = Assembler()
    add_header(
        asm, f"{credits.game} (Amiga, {credits.year}), custom module", len(songs)
    )
    add_setup(asm, DEFAULT_TIMER)
    _add_player_functions(asm, len(songs))
    _add_step_player(asm)
    add_servers(asm, ["unused_server"] * CHANNELS)
    asm.label("unused_server")
    asm.words(RTS)
    add_texts(asm, credits.title, credits.game, credits.author)

    asm.align(2)
    for number, steps in enumerate(songs):
        asm.label(f"song {number}")
        for step in steps:
            _add_step(asm, step)
        asm.words(0, THE_END)
    for name, data in samples.items():
        asm.align(2)
        asm.label(f"sample {name}")
        asm.blob(data)
    return asm.executable(CHIP_MEMORY)


def _add_step(asm: Assembler, step: Step) -> None:
    asm.words(step.wait, step.timer, sum(1 << channel for channel in step.stops))
    started = sum(1 << channel for channel in step.starts)
    asm.words(0x8000 | started if started else 0, max(0, len(step.starts) - 1))
    for channel, note in step.starts.items():
        asm.words(0xA0 + 16 * channel, f"sample {note.sample}")
        asm.words(note.length, note.period, note.volume)
        asm.words(f"sample {note.loop}", note.loop_length)
    asm.words(len(step.writes))
    for write in step.writes:
        asm.words(*write)


def _add_player_functions(asm: Assembler, songs: int) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, JSR, "silence")
    asm.words(0x302D, 44, 0x5340, 0xE548)  # 4 * (dtg_SndNum - 1)
    asm.words(0x41F9, "songs", 0x47F9, "state", 0x2470, 0x0000)
    asm.words(0x375A, 4, 0x268A, 0x526B, 4)  # one tick from now
    asm.words(0x3B52, 54, 0x206D, 100, CALL_A0)  # dtg_Timer, dtg_SetTimer
    asm.words(*RESTORE, RTS)
    asm.label("songs")
    asm.words(*(f"song {number}" for number in range(songs)))
    asm.label("state")  # the next step, and how many ticks until then
    asm.words(0, 0, 0)

    asm.label("end_sound")
    asm.words(*SAVE, JSR, "silence", *RESTORE, RTS)

    asm.label("silence")
    asm.words(0x41F9, 0x00DF, 0xF000, 0x7000)
    asm.words(0x317C, 0x0780, 0x009A, 0x317C, 0x000F, 0x0096)
    for volume in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, volume)
    asm.words(RTS)


def _add_step_player(asm: Assembler) -> None:
    """Add what plays the steps, laid out as _add_step does."""
    asm.label("interrupt")
    asm.words(*SAVE, 0x47F9, "state", 0x4A93)  # a3
    asm.branch(BEQ, "tick_done")
    asm.words(0x536B, 4)
    asm.branch(BEQ, "play_step")
    asm.label("tick_done")
    asm.words(*RESTORE, RTS)

    asm.label("song_over")
    asm.words(0x4293, JSR, "silence", 0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.words(*RESTORE, RTS)

    asm.label("play_step")
    asm.words(0x2453, 0x301A)  # a2: the step
    asm.branch(BEQ, "same_timer")
    asm.words(0x0C40, THE_END)
    asm.branch(BEQ, "song_over")
    asm.words(0x3B40, 54, 0x206D, 100, CALL_A0)  # dtg_Timer, dtg_SetTimer
    asm.label("same_timer")
    asm.words(0x49F9, 0x00DF, 0xF000, 0x301A)
    asm.branch(BEQ, "none_stop")
    asm.words(0x3940, 0x0096, 0x7000 | STOP_LINES - 1, JSR, "wait_lines")
    asm.label("none_stop")
    asm.words(0x3A1A, 0x3E1A, 0x4A45)  # d5: DMA, d7: number less one
    asm.branch(BEQ, "none_start")
    asm.words(0x2C4A, 0x3C07)
    asm.label("next_start")
    asm.words(0x305A, 0xD1CC, 0x209A, 0x215A, 4, 0x315A, 8, 0x5C8A, 0x51CF, 0xFFEE)
    asm.words(0x3945, 0x0096, 0x7000 | START_LINES - 1, JSR, "wait_lines")
    asm.label("next_loop")
    asm.words(0x305E, 0xD1CC, 0x4DEE, 10, 0x209E, 0x315E, 4, 0x51CE, 0xFFF0)
    asm.label("none_start")
    asm.words(0x3C1A)  # d6: number of other writes
    asm.branch(BEQ, "step_done")
    asm.label("next_write")
    asm.words(0x305A, 0xD1CC, 0x309A, 0x5346)
    asm.branch(BNE, "next_write")
    asm.label("step_done")
    asm.words(0x301A, 0x268A, 0x3740, 4)
    asm.branch(BNE, "steps_done")
    asm.words(JMP, "play_step")
    asm.label("steps_done")
    asm.words(*RESTORE, RTS)

    asm.label("wait_lines")
    asm.words(0x122C, 6)
    asm.label("same_line")
    asm.words(0xB22C, 6)
    asm.branch(BEQ, "same_line")
    asm.words(0x51C8, 0xFFF4, RTS)
