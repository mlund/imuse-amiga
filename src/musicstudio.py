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
"""The player of Activision's The Music Studio, for games that have it built in.

It is three tasks that talk to each other, the timer and the audio device. Players for
custom modules offer none of that, so the module brings just enough of an operating
system for these three.
"""

import struct
from collections.abc import Iterator
from dataclasses import dataclass

from amigadisk import u32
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


@dataclass(frozen=True)
class Player:
    """Where the player is in a game's program, and the rest counted from there."""

    base: int
    blocks: tuple[tuple[int, int], ...]
    data: int
    cleared: int  # memory that starts as zeros, right after the data
    cleared_end: int
    init: int
    start: int
    start_mode: int  # as the game passes it
    state: int  # 0 when nothing plays
    sine: int
    system_calls: dict[str, int]  # a call to each thing the module has to replace
    library_calls: dict[
        int, int
    ]  # calls to the compiler's library, and the code's size
    open_audio: int | None = None  # where it is not part of init
    repeats_left: int | None = (
        None  # of the part that repeats, for songs without an end
    )


@dataclass(frozen=True)
class Subsong:
    song: bytes
    sounds: bytes  # the song with the instruments to use


# A song: a header, the instruments, the title, the notes
SONG_INSTRUMENTS, INSTRUMENT_BYTES, INSTRUMENTS = 0xA0, 80, 15
SONG_TITLE, SONG_NOTES = 0x618, 0x640
# An instrument: 7 volumes for each step of its envelope, then the steps' lengths and
# the harmonics that the volumes are for
STEPS, HARMONICS, ROW = 7, 7, 8
LENGTHS, FREQUENCIES, FLAGS = 0x38, 0x46, 0x4D
KEEPS_TIMBRE = 0x10
JUMP, HOLD = 0x8000, 0x4000  # in a length
NOISE = 0x20  # as a harmonic; above is silence
# What the game computes from it
WAVE_BYTES = 0x1C0
WAVE_CHANGES, VOLUME_CHANGES, HELD_WAVE = 0x50, 0xCB0, 0xCBE
SCALES, SCALE, SOUND_BYTES = 0xE7E, 0xE9A, 0xE9C
WAVE_POINTS = WAVE_BYTES // 2
MASTER_VOLUME = 64

WAVE_BUFFERS = 0x38A
STACK, HEAP = 0x800, 0x200
FRAME_MICROSECONDS = 20000
ENDLESS = 127  # repeats: the most there can be
FRAME = round(PAL_CLOCK / 50)
BCC, BCS, BHI = 0x6400, 0x6500, 0x6200

TASKS = ("main", "audio", "sequencer", "envelope")  # in the order they start
# Cleared when a song starts, and their sizes
VARIABLES_BY_NAME = {"clock": 4, "clock_micros": 4, "tasks": 4 * len(TASKS)}
VARIABLES_BY_NAME |= {"task": 4, "task_next": 4, "stack_next": 4, "outer_stack": 4}
VARIABLES_BY_NAME |= {"ports": 4, "heap_next": 4, "playing": 16, "song": 4, "sounds": 4}
VARIABLES_BY_NAME |= {"active": 2, "song_over": 2, "heap": HEAP}
VARIABLES = sum(VARIABLES_BY_NAME.values())


def read_title(song: bytes) -> str:
    """Return the title from the song, without the composer's name after it."""
    text = song[SONG_TITLE:SONG_NOTES].split(b"\0")[0].decode("latin1")
    return text.partition(" by ")[0]


def _read_instruments(song: bytes) -> bytes:
    size = INSTRUMENTS * INSTRUMENT_BYTES
    return song[SONG_INSTRUMENTS : SONG_INSTRUMENTS + size]


def compute_sounds(instruments: bytes, sine: list[int]) -> bytes:
    """Do what the game does at startup, which takes a 68000 many seconds."""
    noise = _make_noise()
    sounds = bytearray()
    for at in range(0, len(instruments), INSTRUMENT_BYTES):
        instrument = instruments[at : at + INSTRUMENT_BYTES]
        sounds += _compute_sound(instrument, sine, noise)
    return bytes(sounds)


def _make_noise() -> Iterator[int]:
    """Yield the numbers of the compiler's rand()."""
    seed = 1
    while True:
        seed = (seed * 3677 + 3) % 0x8000
        yield seed


def _compute_sound(instrument: bytes, sine: list[int], noise: Iterator[int]) -> bytes:
    sound = bytearray(SOUND_BYTES)
    sound[:INSTRUMENT_BYTES] = instrument
    lengths = struct.unpack_from(f">{STEPS}H", instrument, LENGTHS)
    frequencies = instrument[FREQUENCIES : FREQUENCIES + HARMONICS]
    previous, held, loudest = [0] * WAVE_POINTS, 0, 0
    for step, length in enumerate(lengths):
        if not length & 0x3FFF:
            break
        following = lengths[step + 1] if step + 1 < STEPS else 0
        timbre = step
        if following & JUMP:
            held = step
        elif following & HOLD and instrument[FLAGS] & KEEPS_TIMBRE:
            timbre = held
        volumes = instrument[timbre * ROW : timbre * ROW + HARMONICS]
        wave = _add_harmonics(volumes, frequencies, sine, noise)
        scale = max(0, *wave, -min(wave)) // 0x7FFF + 1
        loudest = max(loudest, scale)
        struct.pack_into(">I", sound, SCALES + 4 * step, scale)
        wave = [_divide(point, scale) for point in wave]
        if following & JUMP:
            struct.pack_into(f">{WAVE_POINTS}h", sound, HELD_WAVE, *wave)
        changes = (
            _divide(new - old, length & 0x3FFF) & 0xFFFF
            for new, old in zip(wave, previous, strict=True)
        )
        at = WAVE_CHANGES + step * WAVE_BYTES
        struct.pack_into(f">{WAVE_POINTS}H", sound, at, *changes)
        previous = wave
    struct.pack_into(">H", sound, SCALE, loudest)

    volume = 0
    for step, length in enumerate(lengths):
        # The volume comes from the first row, also in later steps.
        scale = u32(sound, SCALES + 4 * step)
        new = _divide(scale * MASTER_VOLUME, loudest) * 256 * instrument[7] // 127
        change = _divide(new - volume, length & 0x3FFF) & 0xFFFF
        struct.pack_into(">H", sound, VOLUME_CHANGES + 2 * step, change)
        volume = new
    return bytes(sound)


def _add_harmonics(
    volumes: bytes, frequencies: bytes, sine: list[int], noise: Iterator[int]
) -> list[int]:
    if not any(v for v, f in zip(volumes, frequencies, strict=True) if f <= NOISE):
        return [0] * WAVE_POINTS
    wave = []
    for point in range(WAVE_POINTS):
        level = 0
        for volume, frequency in zip(volumes, frequencies, strict=True):
            if frequency < NOISE:
                level += volume * sine[point * frequency % WAVE_POINTS]
            elif frequency == NOISE:
                level += volume * next(noise)
        wave.append(level)
    return wave


def _divide(a: int, b: int) -> int:
    """Divide as the game does: towards zero, and anything by 0 is 0."""
    return 0 if not b else a // b if a >= 0 else -(-a // b)


def build_module(
    exe: bytes, player: Player, subsongs: list[Subsong], title: str, by: str
) -> bytes:
    image, pointers = load_executable(exe, 0)
    base = player.base

    def is_inside(at: int) -> bool:
        return any(start <= at < end for start, end in player.blocks)

    targets = {at - base: target - base for at, target in pointers.items()}
    targets = {at: target for at, target in targets.items() if is_inside(at)}
    # Whatever the player needs of the system and has no name here, it never gets to.
    links = {
        at: _at(target) if is_inside(target) else "not_used"
        for at, target in targets.items()
    }
    replaced = {targets[at]: name for name, at in player.system_calls.items()}
    replaced |= {targets[at]: f"library_{at:x}" for at in player.library_calls}
    links |= {at: replaced[to] for at, to in targets.items() if to in replaced}

    songs = list(dict.fromkeys(each.song for each in subsongs))
    sounds = [_read_instruments(each.sounds) for each in subsongs]
    different = list(dict.fromkeys(sounds))

    asm = Assembler()
    add_header(asm, f"{title} (Amiga), custom module", len(subsongs))
    add_setup(asm, FRAME)
    _add_player_functions(asm, player)
    _add_main_task(asm, player)
    asm.label("songs")
    asm.words(*(f"song_{songs.index(each.song)}" for each in subsongs))
    asm.label("song_sounds")
    asm.words(*(f"sounds_{different.index(each)}" for each in sounds))
    _add_scheduler(asm)
    _add_messages(asm)
    _add_timer(asm)
    _add_audio_device(asm)
    add_servers(asm, ["not_used"] * 4)
    add_texts(asm, title, title, by)

    for at, size in player.library_calls.items():
        asm.label(f"library_{at:x}")
        start = base + targets[at]
        asm.blob(image[start : start + size])
    for start, end in player.blocks:
        code = bytes(image[base + start : base + end])
        _add_game_code(asm, code, links, start)
    asm.label("fresh_data")  # a second copy, as the player changes the first
    data = bytes(image[base + player.data : base + player.cleared])
    _add_game_code(asm, data, links, player.data, labels=False)

    sine = struct.unpack_from(f">{WAVE_POINTS}h", image, base + player.sine)
    for i, each in enumerate(different):
        asm.label(f"sounds_{i}")
        asm.blob(compute_sounds(each, list(sine)))
    for i, song in enumerate(songs):
        asm.label(f"song_{i}")
        asm.blob(song)
        asm.align(2)
    return asm.executable(CHIP_MEMORY)


def _at(address: int) -> str:
    """Name a place in the game's player."""
    return f"game_{address:x}"


def _add_game_code(
    asm: Assembler, code: bytes, links: dict[int, str], start: int, labels: bool = True
) -> None:
    at = 0
    while at < len(code):
        if labels:
            asm.label(_at(start + at))
        link = links.get(start + at)
        if link:
            asm.words(link)
        else:
            asm.blob(code[at : at + 1])
        at += 4 if link else 1


def _add_player_functions(asm: Assembler, player: Player) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, JSR, "silence")
    # Start from scratch: the game never changes songs in the middle of one.
    asm.words(0x41F9, "fresh_data", 0x43F9, _at(player.data))
    asm.words(0x303C, (player.cleared - player.data) // 4 - 1, 0x22D8, 0x51C8, 0xFFFC)
    asm.words(
        0x303C, (player.cleared_end - player.cleared) // 4 - 1, 0x4299, 0x51C8, 0xFFFC
    )
    asm.words(0x41F9, "variables", 0x303C, VARIABLES // 2 - 1)
    asm.words(0x4258, 0x51C8, 0xFFFC)
    asm.words(0x23FC, "heap", "heap_next", 0x23FC, "tasks", "task_next")
    asm.words(0x23FC, "first_stack_end", "stack_next")
    asm.words(0x302D, 44, 0x5340, 0xE548)  # 4 * (dtg_SndNum - 1)
    asm.words(0x41F9, "songs", 0x23F0, 0x0000, "song")
    asm.words(0x41F9, "song_sounds", 0x23F0, 0x0000, "sounds")
    asm.words(0x4879, "main_task", 0x42A7, 0x42A7, JSR, "create_task")
    asm.words(0x4FEF, 12, *RESTORE, RTS)
    asm.label("end_sound")
    asm.words(*SAVE, JSR, "silence", *RESTORE, RTS)

    asm.label("silence")
    asm.words(0x41F9, 0x00DF, 0xF000, 0x7000)
    asm.words(0x317C, 0x0780, 0x009A, 0x317C, 0x000F, 0x0096)
    for volume in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, volume)
    asm.label("not_used")
    asm.words(0x7000, RTS)

    asm.label("interrupt")
    asm.words(*SAVE)
    asm.words(0x06B9, *_long(FRAME_MICROSECONDS), "clock_micros")
    asm.words(0x0CB9, *_long(1000000), "clock_micros")
    asm.branch(BNE, "clock_done")
    asm.words(0x42B9, "clock_micros", 0x52B9, "clock")
    asm.label("clock_done")
    asm.words(JSR, "run_tasks")
    if player.repeats_left is not None:
        repeats = _at(player.repeats_left)
        asm.words(0x0CB9, *_long(ENDLESS - 2), repeats)
        asm.branch(BNE, "not_repeated")
        asm.words(0x23FC, *_long(ENDLESS - 1), repeats, 0x50F9, "song_over")
        asm.label("not_repeated")
    asm.words(0x4A39, "song_over")
    asm.branch(BEQ, "interrupt_done")
    asm.words(0x4239, "song_over", 0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("interrupt_done")
    asm.words(*RESTORE, RTS)


def _add_main_task(asm: Assembler, player: Player) -> None:
    """Add what stands in for the game."""
    asm.label("main_task")
    asm.words(0x4878, INSTRUMENTS, JSR, _at(player.init), 0x588F)
    if player.open_audio is not None:
        asm.words(JSR, _at(player.open_audio))
    asm.label("play_song")
    asm.words(0x42A7, 0x4878, 1, 0x4878, player.start_mode, 0x2F39, "song")
    asm.words(JSR, _at(player.start), 0x4FEF, 16)
    asm.label("wait_for_end")
    asm.words(JSR, "yield", 0x4A39, _at(player.state))
    asm.branch(BNE, "wait_for_end")
    asm.words(0x50F9, "song_over")
    asm.branch(BRA, "play_song")


def _long(value: int) -> tuple[int, int]:
    return value >> 16, value & 0xFFFF


def _add_scheduler(asm: Assembler) -> None:
    """Add what runs each task until it waits for something.

    A task runs inside the timer interrupt, but on its own stack.
    """
    asm.label("run_tasks")
    asm.words(0x4239, "active")
    # As on the Amiga, the less urgent have to wait for the others.
    for name in ("sequencer", "audio"):
        asm.words(0x41F9, "tasks", 0x41E8, 4 * TASKS.index(name), JSR, "resume")
    asm.words(0x4A39, "active")
    asm.branch(BNE, "run_tasks")
    for name in ("envelope", "main"):
        asm.words(0x41F9, "tasks", 0x41E8, 4 * TASKS.index(name), JSR, "resume")
    asm.words(0x4A39, "active")
    asm.branch(BNE, "run_tasks")
    asm.words(RTS)

    asm.label("resume")  # the task whose stack is at a0
    asm.words(0x4A90)
    asm.branch(BEQ, "resumed")
    asm.words(*SAVE, 0x23CF, "outer_stack", 0x23C8, "task", 0x2E50, *RESTORE)
    asm.label("resumed")
    asm.words(RTS)

    asm.label("yield")
    asm.words(*SAVE, 0x2079, "task", 0x208F, 0x2E79, "outer_stack", *RESTORE, RTS)

    asm.label("create_task")  # name, priority, code, stack size
    asm.words(0x2279, "stack_next", 0x06B9, *_long(STACK), "stack_next")
    asm.words(0x232F, 12, 0x43E9, 0xFFD4)  # room for the registers of RESTORE
    asm.words(0x2079, "task_next", 0x58B9, "task_next", 0x2089, 0x2008, RTS)

    asm.align(4)
    asm.label("variables")
    for name, size in VARIABLES_BY_NAME.items():
        asm.label(name)
        asm.blob(bytes(size))
    asm.blob(bytes(STACK))
    asm.label("first_stack_end")
    asm.blob(bytes(STACK * (len(TASKS) - 1)))
    asm.label("wave_buffers")
    asm.blob(bytes(WAVE_BUFFERS))


def _add_messages(asm: Assembler) -> None:
    """Add message ports: here a name, the first message and the next port."""
    asm.label("alloc_memory")  # size, type
    asm.words(0x203C, "wave_buffers", 0x0CAF, *_long(WAVE_BUFFERS), 4)
    asm.branch(BEQ, "allocated")
    asm.words(0x2039, "sounds")
    asm.label("allocated")
    asm.words(RTS)

    asm.label("create_port")  # name, priority
    asm.words(0x2079, "heap_next", 0x06B9, 0, 12, "heap_next")
    asm.words(0x20AF, 4, 0x2179, "ports", 8, 0x23C8, "ports", 0x2008, RTS)

    asm.label("create_request")  # port for the reply
    asm.words(0x2079, "heap_next", 0x06B9, 0, 48, "heap_next")
    asm.words(0x216F, 4, 14, 0x2008, RTS)

    asm.label("find_port")  # name, always the same copy of it
    asm.words(0x2039, "ports")
    asm.label("next_port")
    asm.branch(BEQ, "no_port")
    asm.words(0x2040, 0x226F, 4, 0xB3D0)
    asm.branch(BEQ, "port_found")
    asm.words(0x2028, 8)
    asm.branch(BRA, "next_port")
    # The game may try again at once, but another task has to create it first.
    asm.label("no_port")
    asm.words(JSR, "yield", 0x7000)
    asm.label("port_found")
    asm.words(RTS)

    asm.label("reply_message")  # message
    asm.words(0x226F, 4, 0x2069, 14)
    asm.branch(BRA, "send")
    asm.label("put_message")  # port, message
    asm.words(0x206F, 4, 0x226F, 8)
    asm.label("send")  # a1 to a0
    asm.words(0x4291, 0x5888)
    asm.label("next_message")
    asm.words(0x4A90)
    asm.branch(BEQ, "last_message")
    asm.words(0x2050)
    asm.branch(BRA, "next_message")
    asm.label("last_message")
    asm.words(0x2089, 0x50F9, "active", RTS)

    asm.label("get_message")  # port
    asm.words(0x206F, 4, 0x5888, 0x2010)
    asm.branch(BEQ, "got_message")
    asm.words(0x2240, 0x2091)
    asm.label("got_message")
    asm.words(RTS)

    asm.label("wait_port")  # port
    asm.words(0x206F, 4, 0x2028, 4)
    asm.branch(BNE, "got_message")
    asm.words(JSR, "yield")
    asm.branch(BRA, "wait_port")


def _add_timer(asm: Assembler) -> None:
    """Add the timer device; the game's requests are to wait, or for the time."""
    asm.label("do_io")  # request
    asm.words(0x226F, 4, 0x0C69, 9, 28)  # TR_ADDREQUEST
    asm.branch(BEQ, "wait")
    asm.words(0x2379, "clock", 32, 0x2379, "clock_micros", 36, 0x7000, RTS)
    asm.label("wait")
    asm.words(0x2F29, 36, 0x2F29, 32, 0x204F)
    asm.words(0x4879, "clock", 0x2F08, JSR, "add_time", 0x508F)
    asm.label("check_time")
    asm.words(0x2039, "clock", 0xB097)
    asm.branch(BHI, "wait_over")
    asm.branch(BCS, "wait_more")
    asm.words(0x2039, "clock_micros", 0xB0AF, 4)
    asm.branch(BCC, "wait_over")
    asm.label("wait_more")
    asm.words(JSR, "yield")
    asm.branch(BRA, "check_time")
    asm.label("wait_over")
    asm.words(0x508F, 0x7000, RTS)

    asm.label("add_time")  # to, what; both in seconds and microseconds
    asm.words(0x206F, 4, 0x226F, 8, 0x2219, 0x2011, 0xD398, 0xD190)
    asm.words(0x0C90, *_long(1000000))
    asm.branch(BCS, "added")
    asm.words(0x0490, *_long(1000000), 0x52A0)
    asm.label("added")
    asm.words(RTS)

    asm.label("subtract_time")  # from, what
    asm.words(0x206F, 4, 0x226F, 8, 0x2219, 0x2011, 0x9398, 0x9190)
    asm.branch(BCC, "subtracted")
    asm.words(0x0690, *_long(1000000), 0x53A0)
    asm.label("subtracted")
    asm.words(RTS)

    asm.label("compare_time")  # returns 1 if the first is earlier, -1 if later
    asm.words(0x206F, 4, 0x226F, 8, 0x2018, 0xB099)
    asm.branch(BNE, "times_differ")
    asm.words(0x2010, 0xB091)
    asm.branch(BNE, "times_differ")
    asm.words(0x7000, RTS)
    asm.label("times_differ")
    asm.branch(BCS, "earlier")
    asm.words(0x70FF, RTS)
    asm.label("earlier")
    asm.words(0x7001, RTS)


def _add_audio_device(asm: Assembler) -> None:
    """Add the audio device: a note plays until the game wants the channel back."""
    asm.label("begin_io")  # request
    asm.words(0x226F, 4, 0x48E7, 0x2020, 0x41F9, "playing")
    asm.words(0x45F9, 0x00DF, 0xF0A0, 0x2029, 24, 0x2200)
    asm.label("next_channel")
    asm.words(0xE288)
    asm.branch(BCS, "channel_found")
    asm.words(0x5888, 0x45EA, 16)
    asm.branch(BRA, "next_channel")
    asm.label("channel_found")
    asm.words(0x0C69, 11, 28)  # ADCMD_FINISH
    asm.branch(BEQ, "finish")
    asm.words(0x4A69, 46)
    asm.branch(BNE, "io_done")  # the moment of silence between notes
    asm.words(0x2089, 0x33C1, 0x00DF, 0xF096)
    asm.words(0x24A9, 34, 0x2029, 38, 0xE288, 0x3540, 4)
    asm.words(0x3569, 42, 6, 0x3569, 44, 8)
    # Until the channel notices that it is off, it would not restart its wave.
    asm.words(0x7004)
    asm.label("next_line")
    asm.words(0x1439, 0x00DF, 0xF006)
    asm.label("same_line")
    asm.words(0xB439, 0x00DF, 0xF006)
    asm.branch(BEQ, "same_line")
    asm.words(0x51C8, 0xFFF0)
    asm.words(0x0041, 0x8200, 0x33C1, 0x00DF, 0xF096)
    asm.label("io_done")
    asm.words(0x4CDF, 0x0404, 0x7000, RTS)
    asm.label("finish")
    asm.words(0x4A90)
    asm.branch(BEQ, "io_done")
    asm.words(0x2250, 0x4290, 0x2069, 14, JSR, "send")
    asm.branch(BRA, "io_done")
