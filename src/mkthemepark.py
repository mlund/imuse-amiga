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
"""Build a DeliTracker custom module from Theme Park for the Amiga.

usage: mkthemepark.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip of the AGA version (0153), as the other one has no music. OUTFILE
is a DeliTracker custom module. By convention its name ends in .cus.

The songs are MIDI files, which the game's own player turns into notes. It mixes them
by itself, so the sound chip only gets the result. It leaves out some notes by mistake,
so corrected versions of four songs come after the others.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from collections.abc import Iterator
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
from propack import unpack_huffman

# The first disk has the introduction, whose program has the same player as the game's
PROGRAM = "main"
CONTENTS = 0xFD366232  # CRC of all the files used, unpacked and in order
TITLE_SOUNDS, GAME_SOUNDS = "m_patch", "i-0"
# Named after a ride that has the song in the game's table. No ride has the two unused
# ones. Those with the last are silent, as the game takes the song's number modulo 17.
SONGS = {
    "stpamiga": "Introduction",
    "amride1": "Big wheel",
    "amride2": "Roller coaster",
    "amride3": "Observatory",
    "aride4": "Ghost house",
    "amride5": "Tree house",
    "aride6": "Pirate boat",
    "aride7": "Cowboy acts",
    "aride8": "Clown acts",
    "aride9": "Rubber tubing",
    "aride10": "Medieval acts",
    "aride11": "Snakes and ladders",
    "aride12": "Observation tower",
    "aride14": "unused",
    "aride15": "Race car ride",
    "aride16": "unused",
    "aride17": "Monorail, unheard",
}
# With more room for notes, these lose fewer. Two other songs would lose more.
CORRECTED = ("aride6", "aride9", "aride10", "aride17")

# Places in the program, which is laid out from 0
PLAY, TICK, MIX, DIVIDE = 0x7612, 0x7854, 0x146364, 0xB7CE
CODE = (
    range(PLAY, 0x769C),
    range(0x7714, 0x7824),
    range(TICK, 0x884E),
    range(0x973A, 0x979A),  # stops and starts a note
    range(DIVIDE, 0xB85E),
    range(0x146036, 0x146586),
)
MUSIC_ON, VOLUME, INSTRUMENTS = 0x964D, 0x964E, 0x9658
VOICES, BUFFERS = 0x146586, 0x147064
VARIABLES = (
    range(0x964C, 0x965C),
    range(VOICES, 0x146B1C),
    range(BUFFERS, 0x147224),
    range(0x1481DC, 0x1481E6),
    range(0x148540, 0x148CA4),
)
# A note looks for a free voice among the four of its channel. The loop counts with the
# wrong register, which has the channel's number, so low channels get fewer.
NEXT_VOICE = 0x146236
LOOP_WITH_D1, LOOP_WITH_D3 = 0x51C9, 0x51CB
FREE_FILE, OLD_BUFFER = 0xA44E, 0x146E40  # only for bad files, and never used

FULL_VOLUME = 64
FILE_ENTRY = 44  # what the game knows about a file
SONG_ENTRY = 10 + FILE_ENTRY  # and what comes before it
SCORE_POINTER = 28  # in there
ENTRY = 30  # of an instrument
SAMPLE, SIZE = 10, 18
TICKS = 2  # for each frame
STOP_LINES = 10  # screen lines in which a channel stops
FRAME = PAL_CLOCK // 50

META, SYSTEM, CONTROL = 0xFF, 0xF0, 0xB0
SHORT_EVENTS = (0xC0, 0xD0)
LOOP_END = 117

PACKED = b"RNC\1"


class Song(NamedTuple):
    name: str
    score: bytes
    sounds: str
    frames: int  # until it is over, or starts again
    corrected: bool = False


def _unpack(data: bytes) -> bytes:
    return unpack_huffman(data, PACKED) if data.startswith(PACKED) else data


def read_files(source: Path) -> dict[str, bytes]:
    files = {}
    for disk in read_disks(source):
        for name, data in adf_tree(disk):
            files.setdefault(name, data)
    names = [PROGRAM]
    for sounds in (TITLE_SOUNDS, GAME_SOUNDS):
        names += [f"{sounds}.tab", f"{sounds}.dat"]
    names += [f"{song}.mid" for song in SONGS]
    if any(name not in files for name in names):
        raise GameError("not a supported release")
    used = {name: _unpack(files[name]) for name in names}
    if zlib.crc32(b"".join(used.values())) != CONTENTS:
        raise GameError("not a supported release")
    return used


def read_times(score: bytes) -> Iterator[tuple[int, bool]]:
    """Yield when each event is, and if it sends the song back."""
    at = 14
    for _ in range(struct.unpack_from(">H", score, 10)[0]):
        end = at + 8 + struct.unpack_from(">I", score, at + 4)[0]
        at, now, status = at + 8, 0, 0
        while at < end:
            wait, at = _read_length(score, at)
            now += wait
            if score[at] & 0x80:
                status = score[at]
                at += 1
            yield now, status & 0xF0 == CONTROL and score[at] == LOOP_END
            if status >= SYSTEM:
                size, at = _read_length(score, at + (status == META))
                at += size
            else:
                at += 1 if status & 0xF0 in SHORT_EVENTS else 2


def _read_length(data: bytes, at: int) -> tuple[int, int]:
    value = 0
    while True:
        value = value << 7 | data[at] & 0x7F
        at += 1
        if data[at - 1] < 0x80:
            return value, at


def count_frames(score: bytes) -> int:
    """Return when the song starts again; one without a loop ends with its tracks."""
    times = list(read_times(score))
    loops = [time for time, is_loop in times if is_loop]
    return -(-(loops[0] if loops else max(times)[0]) // TICKS)


def build_module(files: dict[str, bytes]) -> tuple[bytes, list[str]]:
    songs, fixed = [], []
    for number, (file, name) in enumerate(SONGS.items()):
        score = files[f"{file}.mid"]
        sounds = GAME_SOUNDS if number else TITLE_SOUNDS
        songs.append(Song(f"{name} ({file})", score, sounds, count_frames(score)))
        if file in CORRECTED:
            fixed.append(songs[-1]._replace(name=f"{name} ({file}, corrected)"))
    songs += [song._replace(corrected=True) for song in fixed]

    asm = Assembler()
    add_header(asm, "Theme Park (Amiga, 1994), custom module", len(songs))
    add_setup(asm, FRAME)
    _add_player_functions(asm)
    _add_songs(asm, songs)
    add_servers(asm, ["mix"] * 4)
    add_texts(asm, "Bullfrog", "Theme Park", "Russell Shaw")
    _add_program(asm, files[PROGRAM])
    for sounds in (TITLE_SOUNDS, GAME_SOUNDS):
        _add_sounds(asm, sounds, files[f"{sounds}.tab"], files[f"{sounds}.dat"])
    return asm.executable(CHIP_MEMORY), [song.name for song in songs]


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, JSR, "silence")
    for part in VARIABLES:
        asm.words(0x41F9, f"game_{part.start:x}", 0x303C, len(part) // 2 - 1)
        asm.words(0x4258, 0x51C8, 0xFFFC)
    asm.words(0x302D, 44, 0x5340, 0xC0FC, SONG_ENTRY)  # dtg_SndNum - 1
    asm.words(0x45F9, "songs", 0xD5C0)
    asm.words(0x23DA, f"game_{INSTRUMENTS:x}", 0x23DA, "frames_left")
    asm.words(0x33DA, f"game_{NEXT_VOICE:x}")
    asm.words(0x13FC, 1, f"game_{MUSIC_ON:x}")
    asm.words(0x33FC, FULL_VOLUME, f"game_{VOLUME:x}")
    asm.words(0x2F0A, JSR, f"game_{PLAY:x}", 0x588F)
    asm.words(0x33FC, 0x8080, 0x00DF, 0xF09A, *RESTORE, RTS)

    asm.label("end_sound")
    asm.words(*SAVE, JSR, "silence", *RESTORE, RTS)

    asm.label("silence")
    asm.words(0x41F9, 0x00DF, 0xF000, 0x7000)
    asm.words(0x317C, 0x0780, 0x009A, 0x317C, 0x000F, 0x0096)
    asm.words(0x317C, 0x0780, 0x009C)
    for volume in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, volume)
    # A channel that starts again at once goes on with its old sample
    asm.words(0x7200 | STOP_LINES - 1, 0x1028, 6, 0xB028, 6, 0x67FA, 0x51C9, 0xFFF4)
    asm.label("unused")
    asm.words(RTS)

    asm.label("interrupt")
    asm.words(*SAVE, *(JSR, f"game_{TICK:x}") * TICKS)
    asm.words(0x53B9, "frames_left")
    asm.branch(BNE, "tick_done")
    asm.words(0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("tick_done")
    asm.words(*RESTORE, RTS)
    asm.label("frames_left")
    asm.words(0, 0)

    # Notes must not change halfway. In the game they can't, as they come from an
    # interrupt that has to wait for this one.
    asm.label("mix")
    asm.words(*SAVE, 0x40E7, 0x46FC, 0x2700)
    asm.words(0x33FC, 0x0080, 0x00DF, 0xF09C, JSR, f"game_{MIX:x}")
    asm.words(0x46DF, *RESTORE, RTS)


def _add_songs(asm: Assembler, songs: list[Song]) -> None:
    asm.label("songs")
    for song in songs:
        asm.words(f"instruments {song.sounds}", *divmod(song.frames, 0x10000))
        asm.words(LOOP_WITH_D1 if song.corrected else LOOP_WITH_D3)
        asm.blob(bytes(SCORE_POINTER))
        asm.words(f"pointer {song.name}")
        asm.blob(bytes(FILE_ENTRY - SCORE_POINTER - 4))
    for song in songs:
        asm.label(f"pointer {song.name}")
        asm.words(f"score {song.name}")
    for song in songs:
        asm.label(f"score {song.name}")
        asm.blob(song.score)
        asm.align(2)


def _add_program(asm: Assembler, program: bytes) -> None:
    """Add the player, its tables and its variables."""
    image, pointers = load_executable(program, 0)
    parts = sorted((*CODE, *VARIABLES), key=lambda part: part.start)
    filled = {}
    labels = {PLAY, TICK, MIX, NEXT_VOICE, MUSIC_ON, VOLUME, INSTRUMENTS}
    labels |= {part.start for part in VARIABLES}
    for part in CODE:
        for at in pointers.keys() & set(part):
            target = pointers[at]
            if target in (FREE_FILE, OLD_BUFFER):
                filled[at] = "unused"
                continue
            if not any(target in place for place in parts):
                raise GameError("not a supported release")
            filled[at] = f"game_{target:x}"
            labels.add(target)
    for part in parts:
        asm.align(4, part.start % 4)
        done = part.start
        for at in sorted({*labels, *filled} & set(part)):
            asm.blob(image[done:at])
            done = at
            if at in labels:
                asm.label(f"game_{at:x}")
            if at in filled:
                asm.words(filled[at])
                done += 4
        asm.blob(image[done : part.stop])


def _add_sounds(asm: Assembler, name: str, table: bytes, data: bytes) -> None:
    """Add the instruments, which point at their samples, and the samples."""
    asm.align(2)
    asm.label(f"instruments {name}")
    starts = set()
    for at in range(0, len(table), ENTRY):
        entry = table[at : at + ENTRY]
        start = struct.unpack_from(">I", entry, SAMPLE)[0]
        starts.add(start)
        asm.blob(entry[:SAMPLE])
        asm.words(f"{name} {start}")
        asm.blob(entry[SAMPLE + 4 :])
    done = 0
    for start in sorted(starts):
        asm.blob(data[done:start])
        asm.label(f"{name} {start}")
        done = start
    asm.blob(data[done:])


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        module, songs = build_module(read_files(source))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(
        target,
        source,
        "themepark",
        songs,
        program=PROGRAM,
        start=PLAY,
        tick=TICK,
        mix=MIX,
    )
    print(f"{target}: {len(module)} bytes, {len(songs)} subsongs")
    for n, name in enumerate(songs, 1):
        print(f"{n:3}  {name}")


if __name__ == "__main__":
    main()
