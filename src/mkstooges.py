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
"""Build a DeliTracker/UADE custom module from The Three Stooges for the Amiga.

usage: mkstooges.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (0740, US) or its Reel 1 .ipf disk image. Other releases
are refused, as the replayer's addresses differ.

The replayer is Cinemaware's own code, lifted from the game. The licence above
covers this script, not the module it builds.
"""

import hashlib
import random
import struct
import sys
import zipfile
import zlib
from pathlib import Path
from typing import NamedTuple

from amigadisk import GameError, adf_files, adf_folder, read_reel, u32
from amigahunk import CHIP_MEMORY, Assembler, load_executable
from gameinfo import write_info

EXE_SHA256 = "3fd61a5f4fe3e65d05deb867917a1668f647d712f8aea6a0e81467ddaa15c7f3"


class Tune(NamedTuple):
    sequence: int  # the one that starts the others
    ticks: int  # until all channels have looped, or 0 if the tune ends
    tempo: int  # ticks per 256 frames
    scene: str


TUNES = [
    Tune(0x01, 0, 0, "title and story"),
    Tune(0x00, 0, 0, "title and story"),
    Tune(0x02, 0, 0, "title and story"),
    Tune(0x03, 0, 0, "title and story"),
    Tune(0x04, 0, 0, "title and story"),
    Tune(0x6A, 6912, 208, "between games"),
    Tune(0x6E, 0, 0, "street"),
    Tune(0xAE, 0, 0, "street, variation"),
    Tune(0x75, 1536, 255, "boxing"),
    Tune(0x79, 3072, 224, "radio quiz"),
    Tune(0xA7, 0, 0, "between games"),
    Tune(0xB6, 2784, 255, "slapping"),
    Tune(0xB9, 1920, 184, "between games"),
]

# --- Replayer: where it sits, with the program's hunks laid out from 0 --------

CODE = range(0x3D10, 0x45C6)
DATA = range(0x14BC, 0x3FD4)  # from the start of the data hunk
PLAY, RESET, TICK = 0x4096, 0x4102, 0x4156
AUDIO_INTERRUPTS = (0x3E5A, 0x3EDA, 0x3F5A, 0x3FDA)
CHANNELS = 0x1D70  # what follows is in the data hunk
CHANNEL_SIZE = 0x3E
SEQUENCES, SEQUENCES_POINTER = 0x206A, 0x3DD2
SAMPLES = 0x1B24
A4 = 0x7FFE  # the compiler points a4 this far into the data
UNPACK_PAIRS = range(0x47A6, 0x4826)
UNPACK_STEPS = range(0x4780, 0x4790)

FRAME = round(709379 / 60)  # PAL clock; the US game counts NTSC frames


# --- Instruments: rebuilds what the game computes when it starts --------------

OCTAVES = 6
WAVE_BYTES = 256
FOREVER = 0x8000
NOISE = 36  # number of the drum sound
SAMPLED = {55: ("waa", "wal"), 61: ("wsa", "wsl")}  # attack, then loop


def _average(a: int, b: int) -> int:
    signed = [(value ^ 0x80) - 0x80 for value in (a, b)]
    return sum(signed) >> 1 & 0xFF


class Unpacker:
    """Unpacks Cinemaware's samples, following the game's routine step by step."""

    def __init__(self, program: bytes) -> None:
        self._pairs = program[UNPACK_PAIRS.start : UNPACK_PAIRS.stop]
        self._steps = program[UNPACK_STEPS.start : UNPACK_STEPS.stop]

    def unpack(self, packed: bytes) -> bytes:
        self._packed, self._at, self._out = packed, 1, bytearray()
        self._pair = 0
        shift = 1 if packed[0] & 1 else packed[0] & 2
        while True:
            code = self._next()
            if code != 0x81:
                self._expand(code, self._packed[self._at])
            elif self._packed[self._at] == 0x81:
                return bytes(self._out)
            else:
                self._unpack_steps(shift)

    def _next(self) -> int:
        self._at += 1
        return self._packed[self._at - 1]

    def _expand(self, code: int, after: int) -> None:
        if not after & 3 and code != 0x18 and after not in (0, 4, 0xFC):
            self._pair = after >> 1
            after = self._pairs[self._pair]
            self._pair += 1
        value, after = code & 0xFC, after & 0xFC
        if code & 1:
            self._out.append(value)
            middle = _average(value, after)
            if not code & 2:
                size, size_after = (min(v, 256 - v) for v in (value, after))
                middle = _average(middle, after if size_after > size else value)
            self._out.append(middle)
        elif code & 2:
            self._out.append(value)
        elif code == 0x14:
            self._out += bytes(6)
        elif code == 0x18:
            self._out += bytes(2 * self._next())
        elif code in (0, 4, 0xFC):
            self._out += bytes([code, code])
        else:
            self._pair = code >> 1
            first = self._pairs[self._pair]
            self._pair += 1
            self._expand(first, self._pairs[self._pair])
            self._expand(self._pairs[self._pair], self._packed[self._at])

    def _unpack_steps(self, shift: int) -> None:
        value = self._out[-1]
        while True:
            steps = self._next()
            if steps == 0 and self._packed[self._at] == 0x8A:
                self._at += 1
                return
            for step in (self._steps[steps >> 4], self._steps[steps & 15]):
                if step == 1:
                    self._out += bytes([value, value])
                else:
                    value = value + (((step ^ 0x80) - 0x80) >> shift) & 0xFF
                    self._out.append(value)


def make_instruments(
    program: bytes, sounds: dict[str, bytes]
) -> dict[int, list[bytes]]:
    """Return the samples of each instrument, one per octave; the last one loops."""
    pulse = b"\x90" * 32 + b"\x5f" * 224
    rise = [2 * i + 1 for i in range(128)]
    triangle = bytes(value ^ 0x80 for value in rise + [255 - value for value in rise])
    drawn = Unpacker(program).unpack(sounds["tw"])
    waves = [pulse, triangle, *(drawn[i : i + 256] for i in range(0, 1024, 256))]
    made = {}
    for i, wave in enumerate(waves):
        for octave in range(OCTAVES):
            sample = bytes(wave[(k << octave) % 256] for k in range(WAVE_BYTES))
            made[i * OCTAVES + octave] = [sample]
    # The game seeds its noise by chance; a fixed seed makes builds repeatable.
    made[NOISE] = [random.Random(1987).randbytes(2048)]
    for first, names in SAMPLED.items():
        attack, loop = (sounds[name] for name in names)
        for octave in range(OCTAVES):
            step = 1 << octave
            faster = attack[::step][: len(attack) >> octave]
            faster = faster[: len(faster) & ~1]
            looped = bytes(loop[k * step % len(loop)] for k in range(len(loop)))
            made[first + octave] = [faster, looped]
    return made


# --- Module: the DeliTracker interface around the replayer --------------------

JSR, RTS = 0x4EB9, 0x4E75
BRA, BNE, BEQ = 0x6000, 0x6600, 0x6700
SAVE = (0x48E7, 0x3F3E)  # movem.l d2-d7/a2-a6,-(sp)
RESTORE = (0x4CDF, 0x7CFC)
CALL_A0 = 0x4E90
SET_INT_VECTOR = 0xFF5E  # -162(a6)


def build_module(program: bytes, instruments: dict[int, list[bytes]]) -> bytes:
    """Return a custom module that plays TUNES as subsongs from 1 up."""
    asm = Assembler()
    _add_header(asm)
    _add_player_functions(asm)
    _add_interrupt(asm)
    _add_variables(asm)
    _add_replayer(asm, program, instruments)
    for i, samples in instruments.items():
        asm.label(f"instrument{i}")
        for k, sample in enumerate(samples):
            asm.words(1, len(sample) // 2, f"sample{i}.{k}")
        asm.words(FOREVER)
        for k, sample in enumerate(samples):
            asm.label(f"sample{i}.{k}")
            asm.blob(sample)
    return asm.executable(CHIP_MEMORY)


def _add_header(asm: Assembler) -> None:
    asm.words(0x70FF, RTS)
    asm.blob(b"DELIRIUM")
    asm.words("tags")
    asm.text("$VER: The Three Stooges (Amiga, 1987), Cinemaware custom module 1.0")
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
    asm.words(1, 1, len(TUNES))
    asm.label("subsong_count")
    asm.words(0x7001, 0x7200 | len(TUNES), RTS)


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_player")
    asm.words(*SAVE)
    asm.words(0x206D, 76, CALL_A0, 0x4A80)  # dtg_AudioAlloc
    asm.branch(BNE, "init_failed")
    asm.words(0x3B7C, FRAME, 54)  # dtg_Timer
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

    asm.label("init_sound")
    asm.words(*SAVE, JSR, f"code{RESET}", 0x4279, "ended")
    asm.words(0x302D, 44, 0x5340, 0xC0FC, 6)  # (dtg_SndNum - 1) * 6
    asm.words(0x45F9, "tunes", 0xD4C0)  # a2: its entry
    asm.words(0x23EA, 2, "frames_left")
    asm.words(0x7000, 0x3012, 0x2F00, JSR, f"code{PLAY}", 0x588F)
    asm.words(*RESTORE, RTS)

    asm.label("end_sound")
    asm.words(*SAVE, JSR, f"code{RESET}")
    asm.words(0x41F9, 0x00DF, 0xF000, 0x7000)
    for volume in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, volume)
    asm.words(0x317C, 0x0780, 0x009A)  # audio interrupts off
    asm.words(*RESTORE, RTS)


def _add_interrupt(asm: Assembler) -> None:
    asm.label("interrupt")
    asm.words(*SAVE)
    asm.words(0x49F9, f"data{DATA.start}", 0xD9FC, *divmod(A4 - DATA.start, 0x10000))
    asm.words(JSR, f"code{TICK}")
    asm.words(0x4A79, "ended")
    asm.branch(BNE, "tick_done")
    asm.words(0x4AB9, "frames_left")
    asm.branch(BEQ, "watch_channels")
    asm.words(0x53B9, "frames_left")
    asm.branch(BNE, "tick_done")
    asm.branch(BRA, "tell_end")
    asm.label("watch_channels")  # done when none has a position in its sequence
    asm.words(0x41F9, f"data{CHANNELS}", 0x2028, 4)
    for i in range(1, 4):
        asm.words(0x80A8, i * CHANNEL_SIZE + 4)
    asm.branch(BNE, "tick_done")
    asm.label("tell_end")
    asm.words(0x33FC, 1, "ended")
    asm.words(0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("tick_done")
    asm.words(*RESTORE, RTS)


def _add_variables(asm: Assembler) -> None:
    asm.label("ended")
    asm.words(0)
    asm.label("frames_left")
    asm.words(0, 0)
    asm.label("old_servers")
    asm.words(*[0] * 8)
    asm.label("servers")  # struct Interrupt
    for address in AUDIO_INTERRUPTS:
        asm.words(0, 0, 0, 0, 0x0200, "player_name", 0, 0, f"code{address}")
    asm.label("tunes")
    for tune in TUNES:
        frames = tune.ticks * 256 // tune.tempo if tune.ticks else 0
        asm.words(tune.sequence, *divmod(frames, 0x10000))
    for name, text in (
        ("player_name", "Three Stooges (Cinemaware)"),
        ("title", "The Three Stooges"),
        ("author", "Cinemaware"),
    ):
        asm.label(name)
        asm.text(text)


def _add_replayer(
    asm: Assembler, program: bytes, instruments: dict[int, list[bytes]]
) -> None:
    """Add the game's code and data, with its pointers turned into labels."""
    image, pointers = load_executable(program, 0)
    data_start = u32(program, 20) % CHIP_MEMORY * 4
    parts = {
        "code": (CODE, 0),
        "data": (DATA, data_start),
    }

    def label_of(address: int) -> str | None:
        for name, (cut, start) in parts.items():
            if address - start in cut:
                return f"{name}{address - start}"
        return None

    replaced = {}
    labels = {f"code{a}" for a in (PLAY, RESET, TICK, *AUDIO_INTERRUPTS)}
    labels |= {f"data{a}" for a in (DATA.start, CHANNELS, SEQUENCES)}
    for at, target in pointers.items():
        if label_of(at) and (label := label_of(target)):
            replaced[at] = label
            labels.add(label)
    # The game fills these in when it starts.
    replaced[data_start + SEQUENCES_POINTER] = f"data{SEQUENCES}"
    for i in instruments:
        replaced[data_start + SAMPLES + 4 * i] = f"instrument{i}"
    for name, (cut, start) in parts.items():
        asm.align(4)
        at = start + cut.start
        while at < start + cut.stop:
            if f"{name}{at - start}" in labels:
                asm.label(f"{name}{at - start}")
            if at in replaced:
                asm.words(replaced[at])
                at += 4
            else:
                asm.blob(image[at : at + 1])
                at += 1


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        adf = read_reel(source)
        program = dict(adf_files(adf)).get("3s", b"")
        if hashlib.sha256(program).hexdigest() != EXE_SHA256:
            raise GameError("not the US release of The Three Stooges")
        image, _ = load_executable(program, 0)
        module = build_module(program, make_instruments(image, adf_folder(adf, "z")))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, struct.error) as e:
        sys.exit(f"{source}: damaged game data ({e!r})")
    target.write_bytes(module)
    write_info(target, "stooges", (tune.scene for tune in TUNES))
    print(f"{target}: {len(module)} bytes, {len(TUNES)} subsongs")
    for n, tune in enumerate(TUNES, 1):
        print(f"{n:3}  {tune.scene}")


if __name__ == "__main__":
    main()
