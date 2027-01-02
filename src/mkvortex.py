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
"""Build a DeliTracker custom module with the music of Vortex.

usage: mkvortex.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (1412). OUTFILE is a DeliTracker custom module. By convention its
name ends in .cus.

The song is a stream of MIDI bytes, with a clock byte for each tick. The disk has a
format of its own, with the player and the samples packed. The module has the game's
player, changed to run at any address.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from pathlib import Path

from amigadisk import GameError, ipf_blocks, join_odd_even, read_images
from amigahunk import CHIP_MEMORY, Assembler
from custom import (
    BNE,
    CALL_A0,
    JSR,
    RESTORE,
    RTS,
    SAVE,
    add_header,
    add_parts,
    add_servers,
    add_setup,
    add_texts,
    find_addresses,
)
from gameinfo import write_info

TRACK_LENGTH, HALF, HALVES = 6600, 3300, (3307, 3)
BLOCK_LENGTH = 6611  # of the game's own tracks, not those of AmigaDOS

# Packed files: where they end on the disk and in memory, and the part that's needed
PROGRAM_END, PROGRAM = 293312, range(0x5C000, 0x7F000)
SAMPLES_END, SAMPLES = 542548, range(0x1AC80, 0x5A848)
PROGRAM_PART_CRC, SAMPLES_CRC = 0xE0399509, 0xFEAD0DAB

# Places in the program
SONG = range(0x5C000, 0x62EB7)
PLAYER = range(0x69F6C, 0x6A854)
STATUS, SAMPLE_VOICES, NOTES_ON, VOICES = 0x69FBC, 0x69FBE, 0x69FC2, 0x6A5BC
VOLUME_CUT = 0x661CA
FIND_SAMPLES, TICK, END_OF_NOTE = 0x6A834, 0x6A298, 0x6A79C
SONG_END = 0xFC  # MIDI's stop

TICK_LENGTH = 717 * 19  # timers A and B of the second CIA, one after the other


def build_module(ipf: bytes) -> bytes:
    disk = _read_tracks(ipf)
    program = _unpack(disk, PROGRAM_END, len(PROGRAM))
    samples = _unpack(disk, SAMPLES_END, len(SAMPLES))
    song = program[: len(SONG)]
    player = program[PLAYER.start - PROGRAM.start : PLAYER.stop - PROGRAM.start]
    if zlib.crc32(song + player) != PROGRAM_PART_CRC:
        raise GameError("not a supported release")
    if zlib.crc32(samples) != SAMPLES_CRC:
        raise GameError("not a supported release")
    asm = Assembler()
    add_header(asm, "Vortex (Amiga, 1988), custom module", 1)
    add_setup(asm, TICK_LENGTH)
    _add_player_functions(asm)
    add_servers(asm, ["end_of_note"] * 4)
    add_texts(asm, "Vortex", "Vortex", "unknown")
    parts = {PLAYER.start: player, VOLUME_CUT: bytes(2)}
    targets = {*PLAYER, VOLUME_CUT}
    labels = (STATUS, SAMPLE_VOICES, NOTES_ON, VOICES, FIND_SAMPLES, TICK, END_OF_NOTE)
    add_parts(asm, parts, find_addresses(player, PLAYER.start, targets), labels)
    asm.align(4)
    asm.label("song")
    asm.blob(song)
    asm.align(4)
    asm.label("samples")
    asm.blob(samples)
    return asm.executable(CHIP_MEMORY)


def _read_tracks(ipf: bytes) -> bytes:
    """Return the game's own tracks, the second side first."""
    tracks = {}
    for track, block in ipf_blocks(ipf):
        if len(block) == BLOCK_LENGTH:
            halves = b"".join(block[at : at + HALF] for at in HALVES)
            tracks[track ^ 1] = join_odd_even(halves)
    return b"".join(tracks[track] for track in sorted(tracks))


class _Packed:
    """The bits of a packed file, read from its end. A last 1 bit ends each long."""

    def __init__(self, data: bytes, end: int) -> None:
        self.data, self.at = data, end
        self.long = self._next_long()

    def _next_long(self) -> int:
        self.at -= 4
        if self.at < 0:
            raise GameError("bad packed data")
        return struct.unpack_from(">I", self.data, self.at)[0]

    def bits(self, count: int) -> int:
        value = 0
        for _ in range(count):
            bit, self.long = self.long & 1, self.long >> 1
            if not self.long:
                long = self._next_long()
                bit, self.long = long & 1, long >> 1 | 1 << 31
            value = value << 1 | bit
        return value

    def byte(self) -> int:
        """Read a byte. Its bits are the other way round if they're in one long."""
        if self.long > 0xFF:
            value, self.long = self.long & 0xFF, self.long >> 8
        elif self.long == 1:
            long = self._next_long()
            value, self.long = long & 0xFF, (long >> 1 | 1 << 31) >> 7
        else:
            value = self.bits(8)
        return value


def _unpack(disk: bytes, end: int, size: int) -> bytes:
    packed, out = _Packed(disk, end), bytearray()  # out is backwards
    while len(out) < size:
        new = 0
        if not packed.bits(1):
            if packed.bits(1):
                count, distance = 2, packed.byte()
            else:
                new = packed.bits(3) + 1
        elif not packed.bits(1):
            long = packed.bits(1)
            count, distance = 3 + long, packed.bits(9 + long)
        elif packed.bits(1):
            new = packed.byte() + 9
        else:
            count = packed.byte() + 5
            distance = packed.byte()
        if new:
            out += bytes(packed.byte() for _ in range(new))
            continue
        if not 0 < distance <= len(out):
            raise GameError("bad packed data")
        for _ in range(count):
            out.append(out[-distance])
    return bytes(out[size - 1 :: -1])


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, 0x33FC, 0x0780, 0x00DF, 0xF09A)
    asm.words(0x23FC, 0x0001, 0x0203, f"at_{SAMPLE_VOICES:x}")
    asm.words(0x42B9, f"at_{NOTES_ON:x}", 0x4279, f"at_{STATUS:x}")
    asm.words(0x203C, "samples", JSR, f"at_{FIND_SAMPLES:x}")
    asm.words(0x41F9, f"at_{VOICES:x}", 0x223C, 0x00DF, 0xF0A0, 0x7401)
    asm.label("next_voice")
    asm.words(0x20C1, 0x20C2, 0x4298)  # registers, DMA bit, loops left
    asm.words(0x0681, 0x0000, 0x0010, 0xD442, 0x0C42, 0x0010)
    asm.branch(BNE, "next_voice")
    asm.words(0x41F9, "song", 0x23C8, "place")
    asm.words(0x33FC, 0x0780, 0x00DF, 0xF09C, 0x33FC, 0xC780, 0x00DF, 0xF09A)
    asm.words(*RESTORE, RTS)

    asm.label("end_sound")
    asm.words(*SAVE, 0x41F9, 0x00DF, 0xF000, 0x7000, 0x317C, 0x0780, 0x009A)
    asm.words(0x317C, 0x000F, 0x0096)
    for register in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, register)
    asm.words(*RESTORE, RTS)

    asm.label("interrupt")
    asm.words(*SAVE, 0x2F0D, 0x2C79, "place")
    asm.words(JSR, f"at_{TICK:x}", 0x2A5F, 0x0C06, SONG_END)
    asm.branch(BNE, "tick_done")
    asm.words(0x4DF9, "song", 0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("tick_done")
    asm.words(0x23CE, "place", *RESTORE, RTS)

    asm.label("end_of_note")
    asm.words(*SAVE, JSR, f"at_{END_OF_NOTE:x}", *RESTORE, RTS)

    asm.label("place")
    asm.words(0, 0)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        module = build_module(next(read_images(source)))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, source, "vortex", ["song"])
    print(f"{target}: {len(module)} bytes")


if __name__ == "__main__":
    main()
