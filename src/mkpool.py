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
"""Build a DeliTracker custom module from Archer Maclean's Pool or Snooker.

usage: mkpool.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip: Archer Maclean's Pool (1096) or Jimmy White's 'Whirlwind' Snooker
(2467). OUTFILE is a DeliTracker custom module. By convention its name ends in .cus.

Each game plays two standard MIDI files with a few samples. The timer interrupt clears
the request while the timer still asks, so an Amiga runs it twice. The game counts on
that, and sets the timer to half the speed. After a chord it runs only once, as it
clears the request again. The module therefore keeps the game's interrupt and timer,
rather than use DeliTracker's. UADE doesn't repeat such a request, so the module asks
for the second run itself, in a way that gives two on an Amiga as well.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from itertools import pairwise
from pathlib import Path
from typing import NamedTuple

from amigadisk import GameError, read_disks, u32
from amigahunk import CHIP_MEMORY, Assembler
from custom import (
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
from gameinfo import write_info
from propack import HEADER_BYTES, unpack

PACKED = 0x2E88  # where the program is on the disk, which has no file system


class Game(NamedTuple):
    """Where things are in memory, once the game has put its program at base."""

    key: str
    title: str
    year: int
    base: int
    player: range  # with its variables, samples and songs
    code: range
    tables: range
    samples: tuple[int, ...]
    start: int
    stop: int
    timer: int
    audio: int
    audio_end: int
    old_timer: int  # the interrupt to put back
    idle: int  # counts for each channel what is left to play
    volume: int
    fading: int
    playing: int
    timer_address: int  # operand of the instruction that sets the interrupt
    repeat: int  # once a song that starts again is silent
    no_repeat: int
    requests: tuple[range, range]  # clear one, then the timer
    unwanted: tuple[range, ...]  # what the player does for the rest of the game
    not_pointers: tuple[int, ...] = ()  # numbers that look like addresses


GAMES = {  # by CRC of the program
    0xF739A5FB: Game(
        key="pool",
        title="Archer Maclean's Pool",
        year=1992,
        base=0x5D82,
        player=range(0x4787C, 0x51A4C),
        code=range(0x47A10, 0x483CC),
        tables=range(0x483E0, 0x4864A),
        samples=(0x4864A, 0x48950, 0x49656, 0x4B05C, 0x4C122, 0x4CDA8),
        start=0x48062,
        stop=0x481C4,
        timer=0x47A72,
        audio=0x47AFA,
        audio_end=0x47B26,
        old_timer=0x47880,
        idle=0x47888,
        volume=0x47964,
        fading=0x47966,
        playing=0x48024,
        timer_address=0x47A2A,
        repeat=0x482B4,
        no_repeat=0x482D8,
        requests=(range(0x47A98, 0x47AA6), range(0x47AD4, 0x47AE2)),
        unwanted=(
            range(0x47A74, 0x47A7E),  # counts beats for the pictures
            range(0x47FB8, 0x47FBE),
            range(0x4806C, 0x48088),  # stops the effects and clears the beats
            range(0x48134, 0x4813C),
            range(0x47A06, 0x47A0E),  # sets the audio interrupt
            range(0x48152, 0x48156),  # checks for changes to the program
        ),
    ),
    0x81C45CB6: Game(
        key="snooker",
        title="Jimmy White's 'Whirlwind' Snooker",
        year=1991,
        base=0x5ED2,
        player=range(0x401F6, 0x4A1FE),
        code=range(0x4038C, 0x40CE6),
        tables=range(0x40D00, 0x40F66),
        samples=(
            *(0x40F66, 0x4156C, 0x42172, 0x42C78, 0x4397E),
            *(0x44A44, 0x456CA, 0x472D0, 0x480D8),
        ),
        start=0x409DC,
        stop=0x40B10,
        timer=0x40416,
        audio=0x4049A,
        audio_end=0x404C6,
        old_timer=0x401FA,
        idle=0x40202,
        volume=0x402DE,
        fading=0x402E0,
        playing=0x4099C,
        timer_address=0x403A6,
        repeat=0x40BFC,
        no_repeat=0x40C20,
        requests=(range(0x40438, 0x40446), range(0x40474, 0x40482)),
        unwanted=(
            range(0x40382, 0x4038A),  # sets the audio interrupt
            range(0x40A98, 0x40AA0),
            range(0x40AB6, 0x40ABA),  # checks for changes to the program
        ),
        not_pointers=(
            *(0x406AA, 0x406B6, 0x4082A, 0x408BC),
            *(0x40920, 0x40950, 0x40990, 0x40CD2),
        ),
    ),
}
SONGS = "Title", "High score"
FULL_VOLUME = 0x3E

NOP, JMP = 0x4E71, 0x4EF9
BPL = 0x6A00
TIMER_VECTOR = 0x78
TIMER_REQUESTS, REQUEST = (0x00BF, 0xDD00), (0x00DF, 0xF09C)


def read_game(source: Path) -> tuple[Game, bytes]:
    """Return the game and its program."""
    disk = next(read_disks(source))
    size = HEADER_BYTES + u32(disk, PACKED + 8)
    packed = disk[PACKED : PACKED + size]
    program = unpack(packed, b"RNC\2")
    if not (game := GAMES.get(zlib.crc32(program))):
        raise GameError("not a supported release")
    return game, program


def build_module(game: Game, program: bytes) -> bytes:
    asm = Assembler()
    add_header(asm, f"{game.title} (Amiga, {game.year}), custom module", len(SONGS))
    add_setup(asm, 0)
    _add_player_functions(asm, game)
    add_servers(asm, [f"game_{game.audio:x}"] * 4)
    add_texts(asm, game.title, game.title, "unknown")
    asm.label("globals")
    asm.words(0, 0)
    asm.label("ended")
    asm.words(0)
    asm.align(4)
    _add_game(asm, game, bytes(game.base) + program)
    return asm.executable(CHIP_MEMORY)


def _add_game(asm: Assembler, game: Game, image: bytes) -> None:
    """Add the player, with its addresses made relative to the module."""
    code = bytearray(image)
    for part in game.unwanted:
        code[part.start : part.stop] = struct.pack(">H", NOP) * (len(part) // 2)
    # The system calls the audio interrupt, so it must return
    code[game.audio_end : game.audio_end + 2] = struct.pack(">H", RTS)
    struct.pack_into(">H", code, game.repeat, JMP)
    for part in game.requests:
        struct.pack_into(">7H", code, part.start, JSR, *[NOP] * 6)

    places = {*game.code[::2], *game.tables[::2], *game.samples}
    places -= {*game.not_pointers}
    pointers = {at: to for at in places if (to := u32(code, at)) in game.player}
    entries = game.start, game.stop, game.timer, game.audio, game.old_timer, game.idle
    entries += game.volume, game.fading, game.playing, game.no_repeat
    targets = {*entries, *pointers.values()}
    names = {at: f"game_{to:x}" for at, to in pointers.items()}
    names |= {game.timer_address: "timer", game.repeat + 2: "repeat"}
    names |= {part.start + 2: "clear_request" for part in game.requests}
    cuts = {
        game.player.start,
        game.player.stop,
        *targets,
        *names,
        *(at + 4 for at in names),
    }
    for start, stop in pairwise(sorted(cuts)):
        if start in targets:
            asm.label(f"game_{start:x}")
        if start in names:
            asm.words(names[start])
        else:
            asm.blob(code[start:stop])


def _add_player_functions(asm: Assembler, game: Game) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals, and the interrupt."""
    asm.label("init_sound")
    asm.words(*SAVE, 0x23CD, "globals", 0x4279, "ended", 0x302D, 44, 0x5340)
    asm.words(
        0x33FC, FULL_VOLUME, f"game_{game.volume:x}", 0x4279, f"game_{game.fading:x}"
    )
    asm.words(JSR, f"game_{game.start:x}", *RESTORE, RTS)

    asm.label("end_sound")
    asm.words(*SAVE, JSR, f"game_{game.stop:x}")
    asm.words(0x13FC, 0x007F, *TIMER_REQUESTS)  # no more requests from the timer
    asm.words(0x21F9, f"game_{game.old_timer:x}", TIMER_VECTOR, *RESTORE, RTS)

    asm.label("interrupt")  # DeliTracker's, which has no use here
    asm.words(RTS)

    asm.label("timer")
    asm.words(0x4A79, f"game_{game.playing:x}")
    asm.branch(BNE, "play")
    # The last notes may still sound; a channel counts below 0 when it's done
    asm.words(0x2F00, 0x2039, f"game_{game.idle:x}", 0xC0B9, f"game_{game.idle + 4:x}")
    asm.words(0x4680, 0x0280, 0x8000, 0x8000, 0x4CDF, 0x0001)
    asm.branch(BNE, "play")
    asm.words(JSR, "song_end")
    asm.label("play")
    asm.words(JMP, f"game_{game.timer:x}")

    asm.label("clear_request")
    asm.words(0x1039, *TIMER_REQUESTS, 0x33FC, 0x2000, *REQUEST, 0x4A00)
    asm.branch(BPL, "cleared")
    asm.words(0x33FC, 0xA000, *REQUEST)
    asm.label("cleared")
    asm.words(RTS)

    asm.label("repeat")
    asm.words(JSR, "song_end", JMP, f"game_{game.no_repeat:x}")

    asm.label("song_end")
    asm.words(0x4A79, "ended")
    asm.branch(BNE, "told")
    asm.words(*SAVE, 0x48E7, 0xC0C0, 0x33FC, 1, "ended")
    asm.words(0x2A79, "globals", 0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.words(0x4CDF, 0x0303, *RESTORE)
    asm.label("told")
    asm.words(RTS)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        game, program = read_game(source)
        module = build_module(game, program)
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(
        target,
        source,
        game.key,
        SONGS,
        program=PACKED,
        code=game.code,
        start=game.start,
        timer_interrupt=game.timer,
        audio_interrupt=game.audio,
    )
    print(f"{target}: {len(module)} bytes, {len(SONGS)} songs")


if __name__ == "__main__":
    main()
