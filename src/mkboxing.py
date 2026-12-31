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
"""Build a DeliTracker/UADE custom module from 4D Sports Boxing for the Amiga.

usage: mkboxing.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (0421). Other releases are refused, as the replayer's addresses
may differ.

The replayer is Distinctive Software's own code, lifted from the game. The licence above
covers this script, not the module it builds.
"""

import hashlib
import struct
import sys
import zipfile
import zlib
from itertools import pairwise
from pathlib import Path
from typing import NamedTuple

from amigadisk import GameError, adf_tree, read_disks
from amigahunk import CHIP_MEMORY, Assembler, load_executable
from custom import (
    BNE,
    CALL_A0,
    JSR,
    PAL_CLOCK,
    RESTORE,
    RTS,
    SAVE,
    add_header,
    add_servers,
    add_setup,
    add_texts,
)
from gameinfo import write_info

PROGRAM = "4dboxing"
PROGRAM_SHA256 = "df885b06e07d812d9155ce84e46fc800302e9847b88cb65fc58a614e206ee475"
BANK, SAMPLES = "boxms.vce", "boxnew.slb"


class Tune(NamedTuple):
    file: str
    key: bytes  # what the song is called inside its file
    ticks: int  # until it loops or has faded out
    scene: str


TUNES = [
    Tune("theme.kms", b"THEM", 3279, "theme"),
    Tune("heart.kms", b"HEAR", 3605, "heart"),
    Tune("train.kms", b"MENU", 3688, "training and menu"),
    Tune("winn.kms", b"WINN", 2627, "winner"),
]

# --- Replayer: where it sits, with the program's hunks laid out from 0 --------

ENGINE = range(0x315DA, 0x34C08)
RESOURCES = range(0x2B37E, 0x2B4FA)  # finds things in files; moved next to the engine
LOAD_SONG, PLAY_SONG, MUSIC_ON = 0x315DA, 0x31642, 0x31864
OPEN, LINK_SAMPLES, TICK = 0x31F5E, 0x325FC, 0x32CA4
AUDIO_INTERRUPT, AUDIO_OFF = 0x3461C, 0x346F2
FIND, COUNT, NAME = 0x2B37E, 0x2B426, 0x2B48E
ABSOLUTE, NOTHING = 0x34BFE, 0x34BBE

# The engine calls the rest of the program through a table before the variables.
# Only these two matter here; the others load files, wait or print.
TABLE_CALLS = {-0x79B0: FIND, -0x7770: ABSOLUTE}
CALLS = {0x32614: COUNT, 0x32640: NAME}  # its direct calls
JSR_A4 = 0x4EAC
PATCHES = {
    0x346AE: (0x4E73, RTS),  # the system calls the interrupt, so it must return
    0x346C8: (0x228A, 0x4E71),  # and leave the system's vector alone
    0x34712: (0xE64B, 0x7603),  # count channels from 3, not from a stray register
}

A4 = 0x36200 + 0x7FFE  # the compiler points a4 this far into the data
VARIABLES = range(-0x1D30, 0x2940)  # from a4
CONSTANTS = 0x38  # bytes at the start that the program sets; the rest is 0
OPENED, HAS_PATH = -0x1D30, -0x1CFE
MUSIC_VOLUME, EFFECT_VOLUME = 0x1E5D, 0x28C6

FRAME = round(PAL_CLOCK / 50)


def cut_replayer(image: bytes) -> bytes:
    """Return the resource code and the engine, joined and made to stand alone."""
    code = bytearray(image[RESOURCES.start : RESOURCES.stop])
    code += image[ENGINE.start : ENGINE.stop]
    for address, (old, new) in PATCHES.items():
        at = _place(address)
        if code[at : at + 2] != struct.pack(">H", old):
            raise GameError("replayer not as expected")
        struct.pack_into(">H", code, at, new)
    calls = dict(CALLS)
    for address in range(ENGINE.start, ENGINE.stop - 2, 2):
        opcode, offset = struct.unpack_from(">Hh", code, _place(address))
        if opcode == JSR_A4 and offset < VARIABLES.start:
            calls[address] = TABLE_CALLS.get(offset, NOTHING)
    for address, target in calls.items():
        at = _place(address)
        struct.pack_into(">Hh", code, at, 0x4EBA, _place(target) - at - 2)  # jsr (pc)
    return bytes(code)


def _place(address: int) -> int:
    if address in RESOURCES:
        return address - RESOURCES.start
    return address - ENGINE.start + len(RESOURCES)


# --- Module: the DeliTracker interface around the replayer --------------------


def build_module(files: dict[str, bytes]) -> bytes:
    """Return a custom module that plays TUNES as subsongs from 1 up."""
    image, _ = load_executable(files[PROGRAM], 0)
    asm = Assembler()
    add_header(asm, "4D Sports Boxing (Amiga, 1991), KMUS custom module", len(TUNES))
    add_setup(asm, FRAME)
    _add_player_functions(asm)
    _add_interrupt(asm)
    _add_audio_server(asm)
    _add_data(asm, image, files)

    asm.align(4)
    entries = {_place(LOAD_SONG): "load_song", _place(PLAY_SONG): "play_song"}
    entries |= {_place(MUSIC_ON): "music_on", _place(OPEN): "open"}
    entries |= {_place(LINK_SAMPLES): "link_samples", _place(TICK): "tick"}
    entries |= {_place(AUDIO_INTERRUPT): "audio_interrupt"}
    entries |= {_place(AUDIO_OFF): "audio_off"}
    replayer = cut_replayer(image)
    cuts = [0, *sorted(entries), len(replayer)]
    for start, stop in pairwise(cuts):
        if start in entries:
            asm.label(entries[start])
        asm.blob(replayer[start:stop])
    return asm.executable(CHIP_MEMORY)


def _load_a4(asm: Assembler) -> None:
    asm.words(0x49F9, "variables", 0xD9FC, *divmod(-VARIABLES.start, 0x10000))


def _copy(asm: Assembler, source: str, target: str, size: int) -> None:
    """Add a loop that copies some longs."""
    asm.words(0x41F9, source, 0x43F9, target, 0x303C, (size + 3) // 4 - 1)
    asm.words(0x22D8, 0x51C8, 0xFFFC)


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, JSR, "audio_off", 0x4279, "ended")
    asm.words(0x302D, 44, 0x5340, 0xC0FC, 12)  # (dtg_SndNum - 1) * 12
    asm.words(0x45F9, "tunes", 0xD4C0)  # a2: its entry
    asm.words(0x23EA, 8, "ticks_left")
    # The replayer writes in everything but the samples, so start from clean copies.
    asm.words(0x41F9, "variables", 0x303C, len(VARIABLES) // 4 - 1)
    asm.words(0x4298, 0x51C8, 0xFFFC)
    _copy(asm, "constants", "variables", CONSTANTS)
    _copy(asm, "clean_bank", "bank", BUFFER)
    asm.words(0x2052, 0x43F9, "song", 0x303C, BUFFER // 4 - 1)
    asm.words(0x22D8, 0x51C8, 0xFFFC)
    _load_a4(asm)
    # What its start-up routine does, less the part that looks for files.
    for variable, value in (
        (OPENED, 1),
        (HAS_PATH, 1),
        (MUSIC_VOLUME, 127),
        (EFFECT_VOLUME, 127),
    ):
        asm.words(0x197C, value, variable & 0xFFFF)
    asm.words(0x42A7, JSR, "open", 0x588F)
    asm.words(0x4879, "samples", 0x4879, "bank", JSR, "link_samples", 0x508F)
    asm.words(JSR, "music_on")
    asm.words(0x486A, 4, 0x4879, "bank", 0x4879, "song", JSR, "load_song")
    asm.words(0x4FEF, 12, 0x2F00, JSR, "play_song", 0x588F)
    asm.words(*RESTORE, RTS)

    asm.label("end_sound")
    asm.words(*SAVE, JSR, "audio_off")
    asm.words(0x41F9, 0x00DF, 0xF000, 0x7000)
    for volume in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, volume)
    asm.words(*RESTORE, RTS)


def _add_interrupt(asm: Assembler) -> None:
    asm.label("interrupt")
    asm.words(*SAVE)
    _load_a4(asm)
    asm.words(JSR, "tick", 0x4A79, "ended")
    asm.branch(BNE, "tick_done")
    asm.words(0x53B9, "ticks_left")
    asm.branch(BNE, "tick_done")
    asm.words(0x33FC, 1, "ended")
    asm.words(0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("tick_done")
    asm.words(*RESTORE, RTS)


def _add_audio_server(asm: Assembler) -> None:
    """Add the audio interrupt, which also silences the interrupts of idle channels.

    The replayer leaves them on when a sample ends. The channel may then go on asking
    for more, and answering can take all of the processor's time.
    """
    asm.label("audio_server")
    asm.words(JSR, "audio_interrupt")
    asm.words(0x40C1, 0x007C, 0x0700)  # the tick must not start a note in between
    asm.words(0x3039, 0x00DF, 0xF002)  # which channels play
    asm.words(0x4640, 0x0240, 0x000F, 0xEF48)
    asm.words(0x33C0, 0x00DF, 0xF09A, 0x46C1, RTS)


BUFFER = 2560  # room for the instruments, or for any of the songs


def _add_data(asm: Assembler, image: bytes, files: dict[str, bytes]) -> None:
    asm.label("ended")
    asm.words(0)
    asm.label("ticks_left")
    asm.words(0, 0)
    add_servers(asm, ["audio_server"] * 4)
    asm.label("tunes")
    for tune in TUNES:
        asm.words(tune.file)
        asm.blob(tune.key)
        asm.words(*divmod(tune.ticks, 0x10000))
    add_texts(
        asm,
        "4D Sports Boxing (KMUS)",
        "4D Sports Boxing",
        "Michael J. Sokyrka, Kris Hatlelid. (C) 1991 Distinctive Software",
    )

    asm.align(4)
    asm.label("constants")
    start = A4 + VARIABLES.start
    asm.blob(image[start : start + CONSTANTS])
    originals = {"clean_bank": files[BANK]}
    originals |= {tune.file: files[tune.file] for tune in TUNES}
    for name, data in originals.items():
        if len(data) > BUFFER:
            raise GameError(f"{name} is too long")
        asm.label(name)
        asm.blob(data.ljust(BUFFER, b"\0"))
    for name, size in (
        ("variables", len(VARIABLES)),
        ("bank", BUFFER),
        ("song", BUFFER),
    ):
        asm.label(name)
        asm.blob(bytes(size))
    asm.label("samples")
    asm.blob(files[SAMPLES])


def read_game(source: Path) -> dict[str, bytes]:
    """Return the files on both disks by lower-case name."""
    files: dict[str, bytes] = {}
    for adf in read_disks(source):
        files |= adf_tree(adf)
    if hashlib.sha256(files.get(PROGRAM, b"")).hexdigest() != PROGRAM_SHA256:
        raise GameError("not a supported release of 4D Sports Boxing")
    return files


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        module = build_module(read_game(source))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, struct.error) as e:
        sys.exit(f"{source}: damaged game data ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(
        target,
        source,
        "boxing",
        (tune.scene for tune in TUNES),
        program=PROGRAM,
        code=[RESOURCES, ENGINE],
        load_song=LOAD_SONG,
        play_song=PLAY_SONG,
        tick=TICK,
        audio_interrupt=AUDIO_INTERRUPT,
        data_register_a4=A4,
    )
    print(f"{target}: {len(module)} bytes, {len(TUNES)} subsongs")
    for n, tune in enumerate(TUNES, 1):
        print(f"{n:3}  {tune.scene}")


if __name__ == "__main__":
    main()
