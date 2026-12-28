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
"""Build custom modules around SoundX, the SMUS replayer of SSI's and Westwood's games.

Hides the interface to DeliTracker and UADE, the replayer's data in memory, and
the system's audio device, which the replayer needs and UADE lacks.
"""

import struct
from collections.abc import Iterator
from typing import NamedTuple

from amigadisk import GameError
from amigahunk import CHIP_MEMORY, Assembler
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


class Replayer(NamedTuple):
    tick: bytes
    frequencies: bytes
    lengths: bytes
    instrument_slots: int
    ends_with_last_track: bool  # else with the longest


class Instrument(NamedTuple):
    pitch: bytes  # script; may be empty, as the next
    volume: bytes
    header: bytes  # of the sample: its VHDR
    body: bytes


class Song(NamedTuple):
    tempo: int
    tracks: list[bytes]
    instruments: list[Instrument]


class Score(NamedTuple):
    tempo: int
    tracks: list[bytes]
    instruments: list[str]


# --- Replayer's data ----------------------------------------------------------

# The replayer calls the system through its base in a6. "device" stands in for that;
# some versions also load it themselves, so a pointer to it follows their state.
LOAD_EXEC = (bytes.fromhex("2c7900000004"), bytes.fromhex("2c780004"))

FRAME = round(PAL_CLOCK / 60)  # PAL clock; the tempo is right on NTSC screens

DEVICE_POINTER = 0x6C0
STATE_BYTES = DEVICE_POINTER + 4
CLOCK_STEP, VOICES, NEW_NOTES = 0x04, 0x94, 0x254
FREE_REQUESTS, PLAYING = 0x69C, 0x6A0
FREQUENCIES_POINTER, LENGTHS_POINTER = 0x6A8, 0x6AC

SONG_NODE, INSTRUMENT_NODE = 0x11, 2  # kinds; 0x10 marks it as playing
NODE_BYTES, SONG_BYTES, TRACK_BYTES = 0x10, 0x6A, 0x16
TRACKS, TRACK_SLOTS = 4, 8
INSTRUMENT_SLOTS = 16  # at most; the replayers differ
WORK_BYTES = STATE_BYTES + NODE_BYTES + SONG_BYTES + TRACKS * TRACK_BYTES
TEMPO_PER_STEP = 68  # the game turns SMUS tempo into clock steps so
FULL_VOLUME = 0x40

# --- Sound chip and the system's audio device ---------------------------------

FINISH, PER_VOL = 11, 12  # device commands; any other is a write
MAX_LINES = 64  # to wait for a channel to stop; reached by broken notes only
GET_MESSAGE, BEGIN_IO = 0x174, 0x1E  # offsets below the library and device
JMP = 0x4EF9
# registers.l, loop start.l, .w each: loop length, period, volume; state, period now
CHANNEL_BYTES = 18
IDLE, LOOPING, NEXT_IS_LOOP, STARTED = range(4)


# --- Scores -------------------------------------------------------------------


def chunks(
    data: bytes, at: int = 0, padded: bool = True
) -> Iterator[tuple[bytes, bytes]]:
    """Yield (tag, contents) of IFF chunks, which should be padded to even sizes."""
    while at + 8 <= len(data):
        tag, size = struct.unpack_from(">4sI", data, at)
        yield tag, data[at + 8 : at + 8 + size]
        at += 8 + size + (size % 2 if padded else 0)


def read_name(text: bytes) -> str:
    """Return a name from a file; their case varies."""
    return text.split(b"\0")[0].decode("latin1").lower()


def read_score(form: bytes) -> Score:
    """Return what a SMUS form holds, with its instruments' names."""
    parts = list(chunks(form, 4))
    (tempo,) = struct.unpack_from(">H", dict(parts)[b"SHDR"])
    tracks = [part for tag, part in parts if tag == b"TRAK"]
    if len(tracks) > TRACKS:
        raise GameError("song has too many tracks")
    names = [read_name(part[4:]) for tag, part in parts if tag == b"INS1"]
    return Score(tempo, tracks, names)


# --- Module: the DeliTracker interface around the replayer --------------------


def build_module(
    title: str, year: int, author: str, replayer: Replayer, songs: list[Song]
) -> bytes:
    """Return a custom module that plays the songs as subsongs from 1 up."""
    asm = Assembler()
    add_header(asm, f"{title} (Amiga, {year}), SoundX custom module", len(songs))
    add_setup(asm, FRAME)
    _add_player_functions(asm)
    _add_interrupt(asm)
    _add_device(asm)
    _add_begin_io(asm)
    _add_audio_interrupts(asm)
    asm.label("songs")
    asm.words(*(f"start{i}" for i in range(len(songs))))
    asm.label("ended")
    asm.words(0)
    add_servers(asm, [f"audio{i}" for i in range(4)])
    add_texts(asm, "SoundX SMUS", title, author)
    _add_replayer(asm, replayer)
    labels: dict[tuple[bytes, ...], str] = {}
    for song in songs:
        for instrument in song.instruments:
            _add_instrument(asm, instrument, labels)
    for i, song in enumerate(songs):
        names = [labels[instrument] for instrument in song.instruments]
        _add_song(asm, i, song, names, replayer)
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
    asm.words(0x2569, 0x2A, 6, 0x3169, 0x2A, 16)  # period and volume
    asm.words(0x317C, STARTED, 14)
    asm.words(0x3002, 0xEF48, 0x33C0, 0x00DF, 0xF09C)  # forget old interrupts
    asm.words(0x0042, 0x8200, 0x33C2, 0x00DF, 0xF096)
    asm.branch(BRA, "io_done")

    asm.label("set_per_vol")
    asm.words(0x2569, 0x2A, 6, 0x3169, 0x2A, 16)
    asm.branch(BRA, "io_done")

    asm.label("write_loop")
    asm.words(0x2169, 0x22, 4, 0x2029, 0x26, 0xE288, 0x3140, 8)
    asm.words(0x2169, 0x2A, 10)
    asm.words(0xEF4A, 0x0042, 0x8000, 0x33C2, 0x00DF, 0xF09A)
    asm.branch(BRA, "io_done")

    # Drops the loop too: many notes end before their loop begins.
    asm.label("finish")
    asm.words(0x4268, 14, 0x33C2, 0x00DF, 0xF096)
    asm.words(0xEF4A, 0x33C2, 0x00DF, 0xF09A)
    # The channel still plays up to four samples. A new note must wait for that,
    # or it won't start. A line lasts 227 of the clocks that periods count.
    asm.words(0x7400, 0x3428, 16, 0x84FC, 227 // 4, 0x5242)
    asm.words(0x0C42, MAX_LINES, 0x6302, 0x7400 | MAX_LINES)  # d2: at most that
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
        asm.words(IDLE, 0)


def _add_replayer(asm: Assembler, replayer: Replayer) -> None:
    code = replayer.tick
    for load in LOAD_EXEC:  # movea.l DEVICE_POINTER(a5),a6, and a nop if needed
        load_pointer = struct.pack(">2H", 0x2C6D, DEVICE_POINTER)
        code = code.replace(load, load_pointer + b"\x4e\x71" * (len(load) // 2 - 2))
    asm.label("tick")
    asm.blob(code)
    asm.label("frequencies")
    asm.blob(replayer.frequencies)
    asm.label("lengths")
    asm.blob(replayer.lengths)


def _add_instrument(
    asm: Assembler, instrument: Instrument, labels: dict[tuple[bytes, ...], str]
) -> None:
    """Add an instrument and its sample as the game has them in memory, once."""
    if instrument in labels:
        return
    sample = (instrument.header, instrument.body)
    if sample not in labels:
        labels[sample] = f"sample{len(labels)}"
        _add_sample(asm, *sample, labels[sample])
    label = labels[instrument] = f"instrument{len(labels)}"
    scripts = {"pitch": instrument.pitch, "volume": instrument.volume}
    asm.label(label)
    _add_node(asm, f"{label}.voice", INSTRUMENT_NODE)
    asm.label(f"{label}.voice")
    for name, script in scripts.items():
        asm.words(*([f"{label}.{name}"] if script else [0, 0]))
    asm.words(labels[sample], *[0] * 6)
    for name, script in scripts.items():
        if script:
            asm.label(f"{label}.{name}")
            asm.blob(script)
            asm.align(2)


def _add_sample(asm: Assembler, header: bytes, body: bytes, label: str) -> None:
    _, loop = struct.unpack_from(">2I", header)
    if not loop:
        raise GameError("a sample doesn't loop")
    asm.label(label)
    asm.blob(header)
    asm.words(*divmod(len(body), 0x10000), f"{label}.body")
    asm.label(f"{label}.body")
    asm.blob(body)
    asm.align(2)


def _add_node(asm: Assembler, content: str, kind: int) -> None:
    asm.words(0, 0, 0, content, 0, 0, kind << 8)


def _add_song(
    asm: Assembler, number: int, song: Song, instruments: list[str], replayer: Replayer
) -> None:
    """Add a song as the game has it in memory when it starts.

    Playing changes all of this, so it runs from a copy that the pointers expect.
    """
    tracks, slots = song.tracks, replayer.instrument_slots
    fields = {
        CLOCK_STEP: (0, song.tempo // TEMPO_PER_STEP),
        FREE_REQUESTS: ("request",),
        PLAYING: ("node",),
        FREQUENCIES_POINTER: ("frequencies",),
        LENGTHS_POINTER: ("lengths",),
        DEVICE_POINTER: ("device",),
    }
    asm.label(f"start{number}")
    at = 0
    for offset, words in fields.items():
        asm.blob(bytes(offset - at))
        asm.words(*words)
        at = offset + 4
    asm.blob(bytes(STATE_BYTES - at))

    _add_node(asm, "song", SONG_NODE)
    asm.words(len(tracks), len(instruments))
    asm.words(*(f"track{i}" for i in range(len(tracks))))
    asm.blob(bytes(4 * (TRACK_SLOTS - len(tracks))))
    asm.words(*instruments)
    asm.blob(bytes(4 * (slots - len(instruments))))
    last = 1 << len(tracks) - 1
    playing = last if replayer.ends_with_last_track else 2 * last - 1
    asm.words(FULL_VOLUME, song.tempo // TEMPO_PER_STEP, playing << 8)
    asm.blob(bytes(4 * (INSTRUMENT_SLOTS - slots)))
    for i in range(len(tracks)):
        notes = f"notes{number}.{i}"
        asm.words(0, 0, instruments[0], 0x8000, notes, notes, f"{notes}.end")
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
