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
"""Build a DeliTracker custom module with the music of Match Pairs for the Amiga.

usage: mkmatchpairs.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (2341). OUTFILE is a DeliTracker custom module. By convention its
name ends in .cus.

The songs are in the format of Sonix, but have chords, which it cannot play. The game
plays them with two programs of their own, which need the system. So this script works
out the notes by their rules, and the module has a small player for those.

The licence above covers this script, not the music.
"""

import struct
import sys
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks
from amigahunk import CHIP_MEMORY, Assembler
from custom import (
    BEQ,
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
from smus import INSTRUMENT, REST, read_score

# In the order the game lists them. It has no mention of the last.
SONGS = {
    "hsonana2.smus": "hsonana2",
    "musette.smus": "musette",
    "hsonata1.smus": "hsonata1",
    "rain.smus": "rain",
    "webfoot1.smus": "webfoot1",
    "loneranger.smus": "loneranger",
    "dvorakbike2.smus": "dvorakbike2",
    "dvorakbike.smus": "dvorakbike",
    "londonbridge.smus": "londonbridge",
    "marrfigaro.smus": "marrfigaro",
    "hunt.smus": "hunt",
    "halleluia1.smus": "halleluia1",
    "the1812.smus": "the1812",
}
SOUNDS = ("accordion", "ahhvoice", "buzzsynth", "clarinet", "hollowsynth")
SOUNDS += (
    "jazzguit",
    "phasesynth",
    "piano",
    "pipeorgan",
    "stratsynth",
    "strings",
    "trumpet",
)
CONTENTS = 0xE8F5A6C3  # CRC of these files

# More score events, and what a note's second byte has besides its length
TEMPO = 0x88
CHORD, TIED, LENGTH = 0x80, 0x40, 0x3F
WHOLE, TICK = 3072, 32  # a tick is a 24th of a quarter note
TUPLETS = ((1, 1), (2, 3), (4, 5), (6, 7))
MICROSECONDS, CLOCK_1000 = 60_000_000, 1397  # in a minute; in 1000 timer cycles

CHANNELS = 4
# The channels a voice tries, by whether its number is even or odd: each has its side
SIDES = ((2, 1, 3, 0), (3, 0, 2, 1))

# The pitches are those of the top octave, from note 108 up, in tenths of a hertz,
# as the program has them: its C sharp is too high.
TOP, TOP_PITCHES = 108, (41860, 44540, 46986, 49780, 52740, 55860)
TOP_PITCHES += (59200, 62720, 66448, 70400, 74586, 79022)
CLOCK = 35795450  # NTSC, in tenths of a hertz
SHORTEST_PERIOD = 124
VOLUME = 64  # all notes are at full volume

# In screen lines. A channel plays up to four more samples before it stops.
STOP_LINES, START_LINES = 10, 4
BMI = 0x6B00


@dataclass
class Sound:
    """An instrument, whose file has a recording for each octave, the highest first."""

    name: str
    attack: int  # bytes in the highest octave, as is the next
    loop: int
    octaves: int
    lowest: int  # note
    periods: list[int]
    data: bytes

    def find(self, note: int) -> tuple[int, int]:
        """Return the octave and the period for a note."""
        shift = 0
        while note < self.lowest:
            note, shift = note + 12, 1
        while note >= self.lowest + 12 * self.octaves:
            note, shift = note - 12, -1
        period = self.periods[note % 12]
        if shift > 0:
            period *= 2
        elif shift < 0 and period // 2 >= SHORTEST_PERIOD:
            period //= 2
        if period < SHORTEST_PERIOD:
            period *= 2
        return (note - self.lowest) // 12, period


def read_sound(name: str, data: bytes) -> Sound:
    chunks, at = {}, 12
    while at < len(data):
        size = struct.unpack_from(">I", data, at + 4)[0]
        chunks[data[at : at + 4]] = data[at + 8 : at + 8 + size]
        at += 8 + size + size % 2
    attack, loop, cycle, rate, octaves = struct.unpack_from(">3IHB", chunks[b"VHDR"])
    # The note of the highest octave when played at its own rate, by the game's own sums
    pitch, octave = rate * 10 // cycle, 0
    while pitch > 535 << octave:
        octave += 1
    limit, note = (275 << octave) * 103 // 100, octave * 12 + 21
    for _ in range(11):
        if pitch <= limit:
            break
        limit, note = limit * 106 // 100, note + 1
    base = note // 12 * 12
    above = 1 << max(0, (TOP - base) // 12)
    periods = [CLOCK * above // (cycle * top) for top in TOP_PITCHES]
    lowest = base - 12 * (octaves - 1)
    return Sound(name, attack, loop, octaves, lowest, periods, chunks[b"BODY"])


@dataclass
class Voice:
    number: int
    events: list[tuple[int, int]]  # as in the score, but with lengths for the rests
    sound: Sound
    left: int = 0  # until the next event
    tied: bool = False
    done: bool = False


@dataclass
class Note:
    voice: int
    note: int
    channel: int
    held: bool = True


@dataclass
class Step:
    """What happens at one time: a new timer, and channels to stop and to start."""

    wait: int  # ticks before it
    timer: int = 0
    stops: set[int] = field(default_factory=set)
    starts: dict[int, tuple[Sound, int, int]] = field(default_factory=dict)


def _length(byte: int) -> int:
    times, parts = TUPLETS[byte >> 4 & 3]
    return (WHOLE >> (byte & 7)) * (3 if byte & 8 else 2) * times // (2 * parts)


def _join_rests(track: bytes) -> list[tuple[int, int]]:
    """Return a voice's events. Joined rests are rounded to ticks once, not each."""
    events = []
    for event, value in zip(track[::2], track[1::2], strict=True):
        if event != REST:
            events.append((event, value))
        elif events and events[-1][0] == REST:
            events[-1] = (REST, events[-1][1] + _length(value & LENGTH))
        else:
            events.append((REST, _length(value & LENGTH)))
    return events


def _timer(tempo: int) -> int:
    return MICROSECONDS // (24 * tempo) * 1000 // CLOCK_1000


class Performance:
    """Plays a score as the game does, to find out which notes start and stop when."""

    def __init__(self, score: bytes, sounds: dict[str, Sound]) -> None:
        tempo, names, tracks = read_score(score)
        self.sounds = {number: sounds[name] for number, name in names.items()}
        first = self.sounds[min(self.sounds)]
        self.voices = [
            Voice(i, _join_rests(track), self.sounds.get(i, first))
            for i, track in enumerate(tracks)
        ]
        self.notes: list[Note | None] = [None] * CHANNELS
        self.step = Step(0, _timer(tempo >> 7))

    def steps(self) -> Iterator[Step]:
        elapsed = wait = 0
        while not all(voice.done for voice in self.voices):
            for voice in self.voices:
                voice.left -= elapsed
                while voice.left <= 0 and not voice.done:
                    self._play_event(voice)
            yield self.step
            left = min((v.left for v in self.voices if not v.done), default=0)
            elapsed = 0
            wait = 0
            while elapsed < left or not wait:
                ticks = max(1, (left - elapsed + TICK // 2) // TICK)
                elapsed, wait = elapsed + ticks * TICK, wait + ticks
            self.step = Step(wait)
        self.step.stops = set(range(CHANNELS))
        yield self.step

    def _play_event(self, voice: Voice) -> None:
        if not voice.events:
            self._stop(voice)
            voice.done = True
            return
        event, value = voice.events.pop(0)
        if event < REST:
            chord = [event]
            while value & CHORD:
                event, value = voice.events.pop(0)
                chord.append(event)
            self._play_chord(voice, chord)
            voice.tied = bool(value & TIED)
            voice.left += _length(value & LENGTH)
        elif event == REST:
            self._stop(voice)
            voice.left += value
        elif event == INSTRUMENT:
            voice.sound = self.sounds.get(value, voice.sound)
        elif event == TEMPO:
            self.step.timer = _timer(value)

    def _play_chord(self, voice: Voice, chord: list[int]) -> None:
        """Start the notes, except those that a tie holds from before."""
        if not voice.tied:
            self._stop(voice)
        mine = [n for n in self.notes if n and n.voice == voice.number]
        for note in mine:
            note.held = False
        for pitch in chord:
            held = next((n for n in mine if n.note == pitch), None)
            if held:
                held.held = True
            else:
                self._start(voice, pitch)
        self._stop(voice, unless_held=True)

    def _start(self, voice: Voice, pitch: int) -> None:
        if None not in self.notes:
            return
        taken = {n.channel for n in self.notes if n}
        channel = next(c for c in SIDES[voice.number % 2] if c not in taken)
        note = Note(voice.number, pitch, channel)
        self.notes[self.notes.index(None)] = note
        self.step.starts[channel] = (voice.sound, *voice.sound.find(pitch))

    def _stop(self, voice: Voice, *, unless_held: bool = False) -> None:
        for i, note in enumerate(self.notes):
            if note and note.voice == voice.number and not (unless_held and note.held):
                self.notes[i] = None
                self.step.stops.add(note.channel)
                self.step.starts.pop(note.channel, None)


def read_files(source: Path) -> dict[str, bytes]:
    files = dict(adf_tree(next(read_disks(source))))
    names = (*SONGS, *SOUNDS)
    if zlib.crc32(b"".join(files.get(name, b"") for name in names)) != CONTENTS:
        raise GameError("not a supported release")
    return {name: files[name] for name in names}


def build_module(files: dict[str, bytes]) -> bytes:
    asm = Assembler()
    add_header(asm, "Match Pairs (Amiga, 1989), custom module", len(SONGS))
    add_setup(asm, _timer(120))
    _add_player_functions(asm)
    _add_step_player(asm)
    add_servers(asm, ["unused_server"] * CHANNELS)
    asm.label("unused_server")
    asm.words(RTS)
    add_texts(asm, "Match Pairs", "Match Pairs", "Lynn Beckstrom (arranger)")

    sounds = {name: read_sound(name, files[name]) for name in SOUNDS}
    asm.align(2)
    for name in SONGS:
        asm.label(name)
        for step in Performance(files[name], sounds).steps():
            _add_step(asm, step)
        asm.words(0, 0x8000)  # the end, at once
    for sound in sounds.values():
        _add_sound(asm, sound)
    return asm.executable(CHIP_MEMORY)


def _add_step(asm: Assembler, step: Step) -> None:
    asm.words(step.wait, step.timer, sum(1 << channel for channel in step.stops))
    started = sum(1 << channel for channel in step.starts)
    asm.words(0x8000 | started if started else 0, max(0, len(step.starts) - 1))
    for channel, (sound, octave, period) in step.starts.items():
        size = 1 << (sound.octaves - 1 - octave)
        attack, loop = sound.attack * size // 2, sound.loop * size // 2
        name = f"{sound.name} {octave}"
        asm.words(0xA0 + 16 * channel, name, attack or loop, period, VOLUME)
        asm.words(f"{name} loop", loop)


def _add_sound(asm: Assembler, sound: Sound) -> None:
    asm.align(2)
    at = 0
    for octave in reversed(range(sound.octaves)):
        size = 1 << (sound.octaves - 1 - octave)
        for part, length in (("", sound.attack), (" loop", sound.loop)):
            asm.label(f"{sound.name} {octave}{part}")
            asm.blob(sound.data[at : at + length * size])
            at += length * size


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_sound")
    asm.words(*SAVE, JSR, "silence")
    asm.words(0x302D, 44, 0x5340, 0xE548)  # 4 * (dtg_SndNum - 1)
    asm.words(0x41F9, "songs", 0x47F9, "state", 0x2470, 0x0000)
    asm.words(0x375A, 4, 0x268A, 0x526B, 4)  # one tick from now
    asm.words(0x3B52, 54, 0x206D, 100, CALL_A0)  # dtg_Timer, dtg_SetTimer
    asm.words(*RESTORE, RTS)
    asm.label("songs")
    asm.words(*SONGS)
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

    asm.label("play_step")
    asm.words(0x2453, 0x301A)  # a2: the step
    asm.branch(BEQ, "same_timer")
    asm.branch(BMI, "song_over")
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
    asm.words(0x301A, 0x268A, 0x3740, 4)
    asm.branch(BEQ, "play_step")
    asm.words(*RESTORE, RTS)

    asm.label("song_over")
    asm.words(0x4293, JSR, "silence", 0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.words(*RESTORE, RTS)

    asm.label("wait_lines")
    asm.words(0x122C, 6)
    asm.label("same_line")
    asm.words(0xB22C, 6)
    asm.branch(BEQ, "same_line")
    asm.words(0x51C8, 0xFFF4, RTS)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        module = build_module(read_files(source))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, source, "matchpairs", list(SONGS.values()))
    print(f"{target}: {len(module)} bytes, {len(SONGS)} songs")


if __name__ == "__main__":
    main()
