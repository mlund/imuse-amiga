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
"""Build a DeliTracker/UADE custom module from Eye of the Beholder for the Amiga.

usage: mkbeholder.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (0116, English). Other releases are refused, as the
replayer's addresses differ.

The replayer is Westwood's own code, lifted from the game. The licence above
covers this script, not the module it builds.
"""

import hashlib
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
    BEQ,
    BNE,
    BRA,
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

EXE_SHA256 = "e291b41a5678c7c1fc7f726e098112d67e9e55e131d4b3995e2fe7428b200991"


class Song(NamedTuple):
    file: str
    sounds: tuple[str, ...]  # files with its instruments and samples
    scene: str


INTRO_SOUNDS = ("intro1", "intro2", "intro4", "intro5")
SONGS = [
    Song("newintro1", INTRO_SOUNDS, "introduction"),
    Song("chargen1", INTRO_SOUNDS, "creating characters"),
    Song("finale", ("finale1", "finale2"), "ending"),
]

# --- Replayer: where it sits, with the program's hunks laid out from 0 --------

# The game has this code three times, one in each program that plays a song.
TICK = range(0x2D1E, 0x348C)
FREQUENCIES = range(0x9360, 0x9560)
LENGTHS = range(0x9560, 0x95E0)
LOAD_EXEC = bytes.fromhex("2c7900000004")  # movea.l 4,a6

FRAME = round(PAL_CLOCK / 60)  # PAL clock; the tempo is right on NTSC screens

STATE_BYTES = 0x6C0
CLOCK_STEP, VOICES, NEW_NOTES = 0x04, 0x94, 0x254
FREE_REQUESTS, PLAYING = 0x69C, 0x6A0
FREQUENCIES_POINTER, LENGTHS_POINTER = 0x6A8, 0x6AC

SONG_NODE, INSTRUMENT_NODE = 0x11, 2  # kinds; 0x10 marks it as playing
NODE_BYTES, SONG_BYTES, TRACK_BYTES = 0x10, 0x6A, 0x16
TRACKS, TRACK_SLOTS, INSTRUMENT_SLOTS = 4, 8, 16
WORK_BYTES = STATE_BYTES + NODE_BYTES + SONG_BYTES + TRACKS * TRACK_BYTES
TEMPO_PER_STEP = 68  # the game turns SMUS tempo into clock steps so
FULL_VOLUME = 0x40

# --- Sound chip and the system's audio device ---------------------------------

FINISH, PER_VOL = 11, 12  # device commands; any other is a write
LINES_TO_STOP = 10  # a channel stops within two samples; a slow one takes 5 lines
GET_MESSAGE, BEGIN_IO = 0x174, 0x1E  # offsets below the library and device
JMP = 0x4EF9
CHANNEL_BYTES = 16  # registers.l, loop start.l, .w each: length, period, volume, state
IDLE, LOOPING, NEXT_IS_LOOP, STARTED = range(4)


# --- Game files ---------------------------------------------------------------


def unpack(packed: bytes) -> bytes:
    """Return the contents of a CPS file."""
    _, method, size, palette = struct.unpack_from("<HHIH", packed)
    at, out = 10 + palette, bytearray()
    if method == 0:
        return packed[at : at + size]
    if method != 3:
        raise GameError(f"unknown packing method {method}")
    while len(out) < size:
        code = packed[at]
        if code == 0:
            out += packed[at + 3 : at + 4] * int.from_bytes(packed[at + 1 : at + 3])
            at += 4
        elif code < 128:
            out += packed[at + 1 : at + 1 + code]
            at += 1 + code
        else:
            out += packed[at + 1 : at + 2] * (256 - code)
            at += 2
    return bytes(out)


def chunks(data: bytes, at: int = 0) -> Iterator[tuple[bytes, bytes]]:
    """Yield (tag, contents) of IFF chunks."""
    while at + 8 <= len(data):
        tag, size = struct.unpack_from(">4sI", data, at)
        yield tag, data[at + 8 : at + 8 + size]
        at += 8 + size + size % 2


# --- Module: the DeliTracker interface around the replayer --------------------


def build_module(program: bytes, files: dict[str, bytes]) -> bytes:
    """Return a custom module that plays SONGS as subsongs from 1 up."""
    asm = Assembler()
    add_header(asm, "Eye of the Beholder (Amiga, 1991), Westwood custom module", 3)
    add_setup(asm, FRAME)
    _add_player_functions(asm)
    _add_interrupt(asm)
    _add_device(asm)
    _add_begin_io(asm)
    _add_audio_interrupts(asm)
    asm.label("songs")
    asm.words(*(f"start{i}" for i in range(len(SONGS))))
    asm.label("ended")
    asm.words(0)
    add_servers(asm, [f"audio{i}" for i in range(4)])
    add_texts(asm, "Westwood SMUS", "Eye of the Beholder", "Paul Mudra")
    _add_replayer(asm, program)
    known = set()
    for song in SONGS:
        for sound in song.sounds:
            if sound not in known:
                known.add(sound)
                _add_sounds(asm, unpack(files[f"{sound}.cps"]))
    for i, song in enumerate(SONGS):
        _add_song(asm, i, unpack(files[f"{song.file}.cps"]))
    _add_work_area(asm)
    return asm.executable(CHIP_MEMORY)


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, JSR, "silence", 0x4279, "ended")
    asm.words(0x302D, 44, 0x5340, 0xE548)  # (dtg_SndNum - 1) * 4
    asm.words(0x41F9, "songs", 0x2070, 0x0000)  # a0: the song as it starts
    asm.words(0x43F9, "state", 0x303C, WORK_BYTES // 2 - 1)
    asm.label("copy")
    asm.words(0x32D8, 0x51C8, 0xFFFC)
    asm.words(*RESTORE, RTS)

    asm.label("end_sound")
    asm.words(*SAVE, JSR, "silence", *RESTORE, RTS)

    asm.label("silence")
    asm.words(0x41F9, 0x00DF, 0xF000, 0x7000)
    asm.words(0x317C, 0x0780, 0x009A, 0x317C, 0x000F, 0x0096)
    for volume in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, volume)
    for i in range(4):
        asm.words(0x33C0, f"channel{i}.state")
    asm.words(RTS)


def _add_interrupt(asm: Assembler) -> None:
    asm.label("interrupt")
    asm.words(*SAVE, 0x43F9, "state", 0x4DF9, "device", JSR, "tick")
    asm.words(0x4A79, "ended")
    asm.branch(BNE, "tick_done")
    # The song is over when it has no tracks left and no note still sounds.
    asm.words(0x41F9, "state", 0x2028, PLAYING)
    for offset in (NEW_NOTES, *range(VOICES, VOICES + 16, 4)):
        asm.words(0x80A8, offset)
    asm.branch(BNE, "tick_done")
    asm.words(0x33FC, 1, "ended")
    asm.words(0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("tick_done")
    asm.words(*RESTORE, RTS)


def _add_device(asm: Assembler) -> None:
    """Add what the replayer needs of exec.library and audio.device.

    UADE has neither. A note is two writes: the start of its sample once, then
    the loop forever. The first plays at once, the other waits for it to end.
    """
    asm.words(JMP, "get_message")
    asm.blob(bytes(GET_MESSAGE - BEGIN_IO - 6))
    asm.words(JMP, "begin_io")
    asm.blob(bytes(BEGIN_IO - 6))
    asm.label("device")

    # One request will do, as it is used up before the next is fetched.
    asm.label("get_message")
    asm.words(0x203C, "request", RTS)
    asm.label("request")
    asm.words(*[0] * 10, "device", *[0] * 22)


def _add_begin_io(asm: Assembler) -> None:
    asm.label("begin_io")  # a1: request
    asm.words(0x48E7, 0x2020)  # movem.l d2/a2,-(sp)
    asm.words(0x3029, 0x1A, 0x3400)  # d2: channel's bit
    asm.words(0x41F9, "channels")
    asm.label("find_channel")
    asm.words(0xE248)
    asm.branch(0x6500, "found_channel")
    asm.words(0x41E8, CHANNEL_BYTES)
    asm.branch(BRA, "find_channel")
    asm.label("found_channel")  # a0: channel, a2: its registers
    asm.words(0x2450, 0x3029, 0x1C, 0x0C40, FINISH)
    asm.branch(BEQ, "finish")
    asm.words(0x0C40, PER_VOL)
    asm.branch(BEQ, "set_per_vol")

    asm.words(0x0C68, STARTED, 14)
    asm.branch(BEQ, "write_loop")
    asm.words(0x24A9, 0x22, 0x2029, 0x26, 0xE288, 0x3540, 4)
    asm.words(0x2569, 0x2A, 6)  # period and volume
    asm.words(0x317C, STARTED, 14)
    asm.words(0x3002, 0xEF48, 0x33C0, 0x00DF, 0xF09C)  # forget old interrupts
    asm.words(0x0042, 0x8200, 0x33C2, 0x00DF, 0xF096)
    asm.branch(BRA, "io_done")

    asm.label("set_per_vol")
    asm.words(0x2569, 0x2A, 6)
    asm.branch(BRA, "io_done")

    asm.label("write_loop")
    asm.words(0x2169, 0x22, 4, 0x2029, 0x26, 0xE288, 0x3140, 8)
    asm.words(0x2169, 0x2A, 10)
    asm.words(0xEF4A, 0x0042, 0x8000, 0x33C2, 0x00DF, 0xF09A)
    asm.branch(BRA, "io_done")

    # Drops the loop too: here most notes end before their loop begins.
    asm.label("finish")
    asm.words(0x4268, 14, 0x33C2, 0x00DF, 0xF096)
    asm.words(0xEF4A, 0x33C2, 0x00DF, 0xF09A)
    asm.words(0x343C, LINES_TO_STOP - 1)
    asm.label("next_line")
    asm.words(0x1039, 0x00DF, 0xF006)
    asm.label("same_line")
    asm.words(0xB039, 0x00DF, 0xF006)
    asm.branch(BEQ, "same_line")
    asm.words(0x51CA, 0xFFF0)  # to next_line
    asm.label("io_done")
    asm.words(0x4CDF, 0x0404, RTS)


def _add_audio_interrupts(asm: Assembler) -> None:
    """Add the switch from a sample's start to its loop, as the device does it."""
    for i in range(4):
        asm.label(f"audio{i}")
        asm.words(0x43F9, f"channel{i}", 0x323C, 0x80 << i)
        asm.words(JMP, "audio")
    asm.label("audio")
    asm.words(0x33C1, 0x00DF, 0xF09C, 0x2051)
    asm.words(0x0C69, STARTED, 14)
    asm.branch(BNE, "loop_begins")
    asm.words(0x337C, NEXT_IS_LOOP, 14)
    asm.words(0x20A9, 4, 0x3169, 8, 4, RTS)
    asm.label("loop_begins")
    asm.words(0x33C1, 0x00DF, 0xF09A)
    asm.words(0x0C69, NEXT_IS_LOOP, 14)
    asm.branch(BNE, "audio_done")
    asm.words(0x337C, LOOPING, 14)
    # This undoes any fade so far; the next tick resumes it.
    asm.words(0x2169, 10, 6)
    asm.label("audio_done")
    asm.words(RTS)
    asm.label("channels")
    for i in range(4):
        asm.label(f"channel{i}")
        asm.words(0x00DF, 0xF0A0 + 16 * i, *[0] * 5)
        asm.label(f"channel{i}.state")
        asm.words(IDLE)


def _add_replayer(asm: Assembler, program: bytes) -> None:
    image, pointers = load_executable(program, 0)
    if any(at in TICK for at in pointers):
        raise GameError("replayer isn't where it should be")
    asm.label("tick")
    first, *rest = bytes(image[TICK.start : TICK.stop]).split(LOAD_EXEC)
    asm.blob(first)
    for part in rest:
        asm.words(0x4DF9, "device")  # lea device,a6
        asm.blob(part)
    for name, table in (("frequencies", FREQUENCIES), ("lengths", LENGTHS)):
        asm.label(name)
        asm.blob(image[table.start : table.stop])


def _add_sounds(asm: Assembler, data: bytes) -> None:
    """Add a file's samples and instruments as the game lays them out in memory."""
    for _, form in chunks(data):
        parts = dict(chunks(form, 4))
        name = _name(parts[b"NAME"])
        if form[:4] == b"8SVX":
            attack, loop = struct.unpack_from(">2I", parts[b"VHDR"])
            if not attack or not loop:
                raise GameError(f"sample {name} doesn't loop")
            asm.label(f"sample {name}")
            asm.blob(parts[b"VHDR"])
            asm.words(*divmod(len(parts[b"BODY"]), 0x10000), f"body {name}")
            asm.label(f"body {name}")
            asm.blob(parts[b"BODY"])
            asm.align(2)
        else:
            asm.label(f"instrument {name}")
            _add_node(asm, f"voice {name}", INSTRUMENT_NODE)
            scripts = {tag: parts[tag] for tag in (b"PTCH", b"VLUM") if tag in parts}
            asm.label(f"voice {name}")
            for tag in (b"PTCH", b"VLUM"):
                asm.words(*([f"{tag} {name}"] if tag in scripts else [0, 0]))
            asm.words(f"sample {_name(parts[b'SAMP'])}", *[0] * 6)
            for tag, script in scripts.items():
                asm.label(f"{tag} {name}")
                asm.blob(script)
                asm.align(2)


def _name(text: bytes) -> str:
    """Return a name from a file; their case varies."""
    return text.split(b"\0")[0].decode("latin1").lower()


def _add_node(asm: Assembler, content: str, kind: int) -> None:
    asm.words(0, 0, 0, content, 0, 0, kind << 8)


def _add_song(asm: Assembler, number: int, data: bytes) -> None:
    """Add a song as the game has it in memory when it starts.

    Playing changes all of this, so it runs from a copy that the pointers expect.
    """
    parts = [part for _, form in chunks(data) for part in chunks(form, 4)]
    tracks = [part for tag, part in parts if tag == b"TRAK"]
    names = [_name(part[4:]) for tag, part in parts if tag == b"INS1"]
    (tempo,) = struct.unpack_from(">H", dict(parts)[b"SHDR"])
    if len(tracks) > TRACKS:
        raise GameError("song has too many tracks")

    fields = {
        CLOCK_STEP: (0, tempo // TEMPO_PER_STEP),
        FREE_REQUESTS: ("request",),
        PLAYING: ("node",),
        FREQUENCIES_POINTER: ("frequencies",),
        LENGTHS_POINTER: ("lengths",),
    }
    asm.label(f"start{number}")
    at = 0
    for offset, words in fields.items():
        asm.blob(bytes(offset - at))
        asm.words(*words)
        at = offset + 4
    asm.blob(bytes(STATE_BYTES - at))

    _add_node(asm, "song", SONG_NODE)
    asm.words(len(tracks), len(names))
    asm.words(*(f"track{i}" for i in range(len(tracks))))
    asm.blob(bytes(4 * (TRACK_SLOTS - len(tracks))))
    asm.words(*(f"instrument {name}" for name in names))
    asm.blob(bytes(4 * (INSTRUMENT_SLOTS - len(names))))
    # As in the game, the song ends with its last track, whatever the others do.
    asm.words(FULL_VOLUME, tempo // TEMPO_PER_STEP, 1 << len(tracks) - 1 << 8)
    for i in range(len(tracks)):
        notes = f"notes{number}.{i}"
        asm.words(0, 0, f"instrument {names[0]}", 0x8000, notes, notes, f"{notes}.end")
    asm.blob(bytes(TRACK_BYTES * (TRACKS - len(tracks))))
    for i, track in enumerate(tracks):
        asm.label(f"notes{number}.{i}")
        asm.blob(track)
        asm.label(f"notes{number}.{i}.end")


def _add_work_area(asm: Assembler) -> None:
    sizes = {"state": STATE_BYTES, "node": NODE_BYTES, "song": SONG_BYTES}
    sizes |= {f"track{i}": TRACK_BYTES for i in range(TRACKS)}
    for name, size in sizes.items():
        asm.label(name)
        asm.blob(bytes(size))


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        files = {
            name: data for adf in read_disks(source) for name, data in adf_tree(adf)
        }
        program = files.get("eob1", b"")
        if hashlib.sha256(program).hexdigest() != EXE_SHA256:
            raise GameError("not the English release of Eye of the Beholder")
        module = build_module(program, files)
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, struct.error) as e:
        sys.exit(f"{source}: damaged game data ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, "beholder", (song.scene for song in SONGS))
    print(f"{target}: {len(module)} bytes, {len(SONGS)} subsongs")
    for n, song in enumerate(SONGS, 1):
        print(f"{n:3}  {song.scene}")


if __name__ == "__main__":
    main()
