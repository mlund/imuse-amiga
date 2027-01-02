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
"""Build a DeliTracker custom module with the music of Winter Games for the Amiga.

usage: mkwintergames.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip, 2894. OUTFILE is a DeliTracker custom module. By convention its
name ends in .cus.

The events are overlays: parts of the program that load over each other, each with its
own sounds. Their tunes are easily missed, as the program's main list has only those
outside the events. The module has the game's player, changed to run at any address.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from pathlib import Path
from typing import NamedTuple

from amigadisk import GameError, adf_tree, read_disks, u32
from amigahunk import (
    CHIP_MEMORY,
    HUNK_BSS,
    HUNK_CODE,
    HUNK_DATA,
    HUNK_END,
    HUNK_HEADER,
    HUNK_OVERLAY,
    HUNK_RELOC32,
    Assembler,
)
from custom import (
    BNE,
    JSR,
    RESTORE,
    RTS,
    SAVE,
    add_header,
    add_parts,
    add_servers,
    add_setup,
    add_texts,
)
from gameinfo import write_info

PROGRAM, WAVES, NOISE = "wg", "dwave.snd", "noise.samples"
CHECKSUMS = {PROGRAM: 0xA7DA2ACD, WAVES: 0xA2B833BA, NOISE: 0x8FC6225C}

HUNK_BREAK = 0x3F6
TYPE = 0x3FFFFFFF  # the bits above say which memory to use

JMP_A0 = 0x4ED0
FRAME = 14209  # the timer's value for a screen of 313 lines

WAVE_BYTES, OCTAVES = 0x100, 6


def _place(section: int, hunk: int) -> int:
    """Return where we pretend a hunk is. Section 0 stays; the rest are overlays."""
    return section << 24 | hunk << 16


# Where the player is, and what it needs of the program's variables
CODE, STATE, VARIABLES = _place(0, 21), _place(0, 22), _place(0, 5)
PLAYER = range(CODE + 0x14A, CODE + 0x974)  # the rest of this hunk reads the keys
PLAY, STOP, TICK = CODE + 0x14A, CODE + 0x3C0, CODE + 0x432
PLACES_IN_PROGRAM = {"play": 0x64B6, "tick": 0x679E}  # with the hunks in a row
SONGS_IN_USE, SAMPLES = VARIABLES + 0x17C, VARIABLES + 0x190
WAVES_PLACE, NOISE_PLACE = _place(0xF0, 0), _place(0xF1, 0)

# The voices, and a copy: what one song leaves there can change the pitch of the next
VOICES = range(STATE + 0xB4, STATE + 0x190)
FRESH_VOICES = _place(0xF2, 0)

ANTHEMS, HOT_DOG, BIATHLON = _place(0, 25), _place(3, 78), _place(4, 76)
SKATING, FREE_SKATING = _place(5, 76), _place(5, 77)  # one list, in the first
SKI_JUMP, BOBSLED, SPEED_SKATING = _place(6, 78), _place(7, 77), _place(8, 82)
SCORES = (
    *(ANTHEMS, HOT_DOG, BIATHLON, SKATING, FREE_SKATING),
    *(SKI_JUMP, BOBSLED, SPEED_SKATING),
)


class _Hunk(NamedTuple):
    data: bytes
    targets: dict[int, int]  # the hunk that the address at each offset is in


class _Song(NamedTuple):
    songs: int  # the list it is in
    number: int
    ticks: int  # until it ends, or the longest loop of its voices starts again


SONGS = {
    "opening ceremony": _Song(ANTHEMS, 20, 1441),
    "world records": _Song(ANTHEMS, 19, 1633),
    "final standings": _Song(ANTHEMS, 18, 697),
    "hot dog": _Song(HOT_DOG, 0, 2049),
    "biathlon": _Song(BIATHLON, 0, 1249),
    "speed skating": _Song(SPEED_SKATING, 0, 1106),
    "figure skating": _Song(SKATING, 0, 3635),
    "ski jump": _Song(SKI_JUMP, 0, 881),
    "free skating": _Song(SKATING, 4, 7204),
    "bobsled": _Song(BOBSLED, 0, 1567),
    "anthem: U.S.A.": _Song(ANTHEMS, 0, 637),
    "anthem: France": _Song(ANTHEMS, 1, 439),
    "anthem: G. Britain": _Song(ANTHEMS, 2, 481),
    "anthem: U.S.S.R.": _Song(ANTHEMS, 3, 553),
    "anthem: Canada": _Song(ANTHEMS, 4, 745),
    "anthem: Mexico": _Song(ANTHEMS, 5, 385),
    "anthem: Japan": _Song(ANTHEMS, 6, 1057),
    "anthem: Netherlands": _Song(ANTHEMS, 7, 673),
    "anthem: Epyx": _Song(ANTHEMS, 8, 785),
    "anthem: W. Germany": _Song(ANTHEMS, 9, 409),
    "anthem: Austria": _Song(ANTHEMS, 10, 577),
    "anthem: Italy": _Song(ANTHEMS, 11, 769),
    "anthem: Spain": _Song(ANTHEMS, 12, 769),
    "anthem: Denmark": _Song(ANTHEMS, 13, 1130),
    "anthem: Australia": _Song(ANTHEMS, 14, 409),
    "anthem: Norway": _Song(ANTHEMS, 15, 745),
    "anthem: Ireland": _Song(ANTHEMS, 16, 809),
    "anthem: Brazil": _Song(ANTHEMS, 17, 457),
}


def build_module(files: dict[str, bytes]) -> bytes:
    asm = Assembler()
    add_header(asm, "Winter Games (Amiga), custom module", len(SONGS))
    add_setup(asm, FRAME)
    _add_player_functions(asm)
    add_servers(asm, ["audio_server"] * 4)
    asm.label("audio_server")  # the system calls it again until it clears INTREQ
    asm.words(0x33FC, 0x0780, 0x00DF, 0xF09C, RTS)
    add_texts(asm, "Winter Games", "Winter Games", "unknown")

    hunks = _read_hunks(files[PROGRAM])
    parts, addresses = {}, set()
    for place in (CODE, STATE, *SCORES):
        parts[place], found = _link(hunks, place)
        addresses |= found
    fresh = FRESH_VOICES - VOICES.start
    parts[FRESH_VOICES] = parts[STATE][VOICES.start - STATE : VOICES.stop - STATE]
    addresses |= {at + fresh for at in addresses if at in VOICES}
    parts[PLAYER.start] = parts.pop(CODE)[PLAYER.start - CODE : PLAYER.stop - CODE]
    waves = files[WAVES]
    starts = range(0, len(waves), WAVE_BYTES)
    octaves = [_make_octaves(waves[at : at + WAVE_BYTES]) for at in starts]
    parts[WAVES_PLACE] = b"".join(octaves)
    parts[NOISE_PLACE] = files[NOISE]
    places = [WAVES_PLACE + OCTAVES * at for at in starts]
    places.insert(1, NOISE_PLACE)
    parts[SONGS_IN_USE] = struct.pack(">I", ANTHEMS)
    parts[SAMPLES] = struct.pack(f">{len(places)}I", *places)
    addresses |= {SONGS_IN_USE, *(SAMPLES + 4 * i for i in range(len(places)))}
    lists = {song.songs for song in SONGS.values()}
    add_parts(
        asm, parts, addresses, {PLAY, STOP, TICK, VOICES.start, FRESH_VOICES, *lists}
    )
    return asm.executable(CHIP_MEMORY)


def _read_hunks(exe: bytes) -> dict[int, _Hunk]:
    """Return the hunks by our place for them, those of the overlays too."""
    longs = (value for (value,) in struct.iter_unpack(">I", exe))
    hunks, section, number = {}, -1, 0
    for tag in longs:
        kind = tag & TYPE
        if kind == HUNK_HEADER:
            _, _, number, last = (next(longs) for _ in range(4))
            for _ in range(number, last + 1):
                next(longs)  # sizes
            section += 1
        elif kind in (HUNK_CODE, HUNK_DATA):
            size = next(longs) & TYPE
            data = struct.pack(f">{size}I", *(next(longs) for _ in range(size)))
            hunks[_place(section, number)] = _Hunk(data, {})
        elif kind == HUNK_BSS:
            hunks[_place(section, number)] = _Hunk(bytes(4 * next(longs)), {})
        elif kind == HUNK_RELOC32:
            while count := next(longs):
                target = next(longs)
                for _ in range(count):
                    hunks[_place(section, number)].targets[next(longs)] = target
        elif kind == HUNK_OVERLAY:
            for _ in range(next(longs) + 1):
                next(longs)
        elif kind == HUNK_END:
            number += 1
        elif kind != HUNK_BREAK:
            raise GameError(f"unexpected hunk type {kind:#x}")
    return hunks


def _link(hunks: dict[int, _Hunk], place: int) -> tuple[bytes, set[int]]:
    """Return a hunk with its addresses made ours, and where they are."""
    data, targets = bytearray(hunks[place].data), hunks[place].targets
    for at, number in targets.items():
        overlay = place & ~0xFFFFFF | number << 16
        target = overlay if overlay in hunks else _place(0, number)
        struct.pack_into(">I", data, at, u32(data, at) + target)
    return bytes(data), {place + at for at in targets}


def _make_octaves(wave: bytes) -> bytes:
    """Return a wave as the game keeps it: higher octaves skip bytes and repeat."""
    return b"".join(wave[:: 1 << i] * (1 << i) for i in range(OCTAVES))


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    play, stop, tick, songs_in_use, voices, fresh = (
        f"at_{at:x}"
        for at in (PLAY, STOP, TICK, SONGS_IN_USE, VOICES.start, FRESH_VOICES)
    )
    asm.label("init_sound")
    asm.words(*SAVE, 0x41F9, voices, 0x43F9, fresh)  # a0, a1
    asm.words(0x7000 | len(VOICES) // 4 - 1, 0x20D9, 0x51C8, 0xFFFC, JSR, stop)
    asm.words(0x302D, 44, 0x5340, 0xC0FC, 10)  # (dtg_SndNum - 1) * 10
    asm.words(0x45F9, "songs", 0xD4C0)  # its entry in a2
    asm.words(0x23DA, songs_in_use, 0x33DA, "ticks_left")
    asm.words(0x2F12, JSR, play, 0x588F, *RESTORE, RTS)  # its number, on the stack

    asm.label("end_sound")
    asm.words(*SAVE, JSR, stop, *RESTORE, RTS)

    asm.label("interrupt")
    asm.words(*SAVE, JSR, tick, *RESTORE)  # it changes a5
    asm.words(0x5379, "ticks_left")
    asm.branch(BNE, "goes_on")
    asm.words(0x206D, 92, JMP_A0)  # dtg_SongEnd
    asm.label("goes_on")
    asm.words(RTS)

    asm.label("ticks_left")
    asm.words(0)
    asm.label("songs")
    for song in SONGS.values():
        asm.words(f"at_{song.songs:x}", song.ticks, 0, song.number)


def _read_files(source: Path) -> dict[str, bytes]:
    files = {name: data for disk in read_disks(source) for name, data in adf_tree(disk)}
    for name, checksum in CHECKSUMS.items():
        if name not in files:
            raise GameError(f"not a supported game: no {name}")
        if zlib.crc32(files[name]) != checksum:
            raise GameError("not a supported release")
    return files


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        module = build_module(_read_files(source))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, source, "wintergames", SONGS, **PLACES_IN_PROGRAM)
    print(f"{target}: {len(module)} bytes, {len(SONGS)} subsongs")


if __name__ == "__main__":
    main()
