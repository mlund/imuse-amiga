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
"""Rip the music of Les Manley in: Search for the King, or Altered Destiny, for UADE.

usage: mkmanley.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip (2671 or 0237). OUTFILE is a DeliTracker custom module. By
convention its name ends in .cus.

The player is part of the game, which needs the system. So this script works out the
notes by its rules, and the module has a small player for those.

An instrument has three parts: one for the start, one that repeats while the note is
held, and one for after it. The game moves on when the sound chip has finished a part.
So the script keeps track of where the chip is.

Most songs never end, as two repeats share one counter. Here such a song ends where it
goes back after all of it has been heard.

The licence above is for this script only. The music and samples stay with their owners.
"""

import struct
import sys
import zipfile
import zlib
from collections.abc import Iterator
from itertools import count
from pathlib import Path
from typing import NamedTuple

from amigadisk import GameError, adf_tree, read_disks
from amigahunk import load_executable
from custom import PAL_CLOCK
from gameinfo import write_info
from steps import CHANNELS, Credits, Start, Step, build_module

INSTRUMENTS, MUSIC_INDEX = "inst.dat", "music.ind"
FRAME = round(PAL_CLOCK / 60)  # the program counts NTSC frames
CLOCKS = PAL_CLOCK * 5  # of the sound chip, in a second


class Places(NamedTuple):
    """Where things are in a game's program."""

    hash_keys: int
    resources: int
    resource_disks: int
    periods: int
    drum_names: int
    drums: int
    drum_periods: int


class Game(NamedTuple):
    key: str
    title: str
    program: str
    contents: int  # CRC of the program
    places: Places
    # A room that has each song, as the songs have no names on the disks
    rooms: dict[str, int]


GAMES = (
    Game(
        key="lesmanley",
        title="Les Manley in: Search for the King",
        program="king",
        contents=0x3A6F7E72,
        places=Places(0xAB6E2, 0xAB914, 0xAD6B4, 0xAF7B6, 0xAF776, 0xAF82F, 0xAF850),
        rooms={  # "yellr" is what the game calls the scene
            "title": 35,
            "logo": 34,
            "meeting": 29,
            "yellr": 33,
            "New York": 64,
            "mansion": 342,
            "circus": 160,
            "Zarmooska": 213,
            "phone call": 232,
            "map": 244,
            "hotel": 255,
            "pool": 285,
            "plumbing": 320,
            "show": 334,
            "ending": 384,
        },
    ),
    Game(
        key="altereddestiny",
        title="Altered Destiny",
        program="ad",
        contents=0x98E124C5,
        places=Places(0xB83B4, 0xB5238, 0xB7CD4, 0xB8292, 0xB8252, 0xB833B, 0xB835C),
        rooms={
            f"room {room}": room
            for room in (
                32,
                35,
                36,
                38,
                51,
                62,
                64,
                86,
                87,
                120,
                140,
                141,
                182,
                186,
                200,
                207,
                211,
                224,
                231,
                237,
                244,
                261,
                263,
                275,
                278,
                295,
                310,
                315,
                318,
                326,
            )
        },
    ),
)
SWAPPED = {0x84DDEA18: 0x88A497DA, 0x88A497DA: 0x84DDEA18}  # by the program

TONES, DRUM_KEYS, DRUM_SOUNDS = 36, 31, 12
LOWEST_DRUM, DRUM_CHANNEL, DRUM_VOICE = 36, 9, 3
SILENCE = bytes(20)
MARGIN = CLOCKS * 3 // 1000  # the module may be this late or early


class Part(NamedTuple):
    """Some of a sample; the length is in words."""

    sample: str
    length: int


class Instrument(NamedTuple):
    parts: tuple[Part, Part, Part]  # start, held and release
    lowest: int


class Kit(NamedTuple):
    """What all songs share."""

    instruments: list[Instrument | None]
    drums: dict[int, tuple[Part, int]]  # with its period, by key
    periods: tuple[int, ...]


SILENT = Part("silence", len(SILENCE) // 2)


def read_files(source: Path) -> dict[str, bytes]:
    """Return the files of all disks; those on more than one are the same."""
    return {name: data for disk in read_disks(source) for name, data in adf_tree(disk)}


class Resources:
    """What is in the packed data files, by a hash of its name."""

    def __init__(self, program: bytes, places: Places, files: dict[str, bytes]) -> None:
        self.keys = struct.unpack_from(">24I", program, places.hash_keys)
        self.places = {}
        for number in count():
            entry = struct.unpack_from(">3I", program, places.resources + 12 * number)
            if not entry[0]:
                break
            disk = chr(program[places.resource_disks + number])
            self.places[entry[0]] = (f"data{disk}.dat", *entry[1:])
        self.files = files

    def read(self, key: int) -> bytes:
        file, start, size = self.places[key]
        return self.files[file][start : start + size]

    def read_named(self, name: str) -> bytes:
        products = (ord(c) * key for c, key in zip(name, self.keys, strict=False))
        return self.read(sum(products) & 0xFFFFFFFF)


def unpack(packed: bytes) -> bytes:
    """Undo LZW with codes of 9 to 12 bits, the lowest bit first."""
    bits = int.from_bytes(packed, "little")
    out = bytearray()
    strings, width, last = {}, 9, b""
    while (code := bits & (1 << width) - 1) != 0x101:
        bits >>= width
        if code == 0x100:
            strings, width, last = {}, 9, b""
            continue
        string = bytes([code]) if code < 0x100 else strings.get(code)
        string = string or last + last[:1]
        out += string
        if last:
            strings[0x102 + len(strings)] = last + string[:1]
            if 0x102 + len(strings) >= 1 << width and width < 12:
                width += 1
        last = string
    return bytes(out)


def read_sample(file: bytes) -> bytes:
    at = file.index(b"BODY")
    (size,) = struct.unpack_from(">I", file, at + 4)
    return file[at + 8 : at + 8 + size]


class Voice:
    """A channel of the sound chip, and what the game wants it to play next."""

    def __init__(self) -> None:
        self.next = SILENT
        self.period = self.volume = 0
        self.ends = 0  # when the chip takes the next part; 0 if it is off
        self.took = False  # since the game last looked
        self.took_at = 0
        self.state = ""
        self.instrument: Instrument | None = None
        self.key = 0

    def run(self, now: int) -> None:
        while self.ends and self.ends <= now:
            self._take(self.ends)

    def _take(self, when: int) -> None:
        self.took, self.took_at = True, when
        self.ends = when + 2 * self.next.length * self.period

    def start(self, now: int, part: Part, period: int, volume: int) -> None:
        self.next, self.period, self.volume = part, period, volume
        self._take(now)

    def look(self, now: int) -> bool:
        """Move on if the chip has, and tell if that changed what comes next."""
        self.run(now)
        # So close to the change, the module could cut off the part instead
        can_wait = now - self.took_at < MARGIN and self.ends > now + 5 * FRAME
        if not self.took or (self.state == "released" and can_wait):
            return False
        self.took = False
        if self.state == "started":
            self.state, self.next = "held", self.instrument.parts[1]
            return False  # the module has done so already
        if self.state in ("released", "drum"):
            was_drum = self.state == "drum"
            self.state, self.next = "", SILENT
            return not was_drum
        return False


class Player:
    """Work out what the game would have the sound chip do for one song."""

    def __init__(self, song: bytes, kit: Kit) -> None:
        self.song, self.kit = song, kit
        self.voices = [Voice() for _ in range(CHANNELS)]
        numbers = struct.unpack_from(f">{CHANNELS}h", song, 2)
        for voice, number in zip(self.voices, numbers, strict=True):
            voice.instrument = kit.instruments[number] if number >= 0 else None
        self.at = 2 + 2 * CHANNELS
        self.loops = [(0, 0, 0)] * CHANNELS  # where, the code there, and times left
        self.heard = 0  # the last note so far
        self.last_note: int | None = None  # of a song that never ends
        self.over = False

    def find_last_note(self) -> int | None:
        """Play on until the song ends, or is where it has been before."""
        seen = set()
        while (state := (self.at, *self.loops)) not in seen:
            seen.add(state)
            if self._read(Step(0), 0) is None:
                return None
        return self.heard

    def steps(self) -> Iterator[Step]:
        self.last_note = Player(self.song, self.kit).find_last_note()
        wait, pending = 1, 1
        for tick in count():
            step = Step(pending, FRAME - 1)
            now = 5 * FRAME * tick
            for channel, voice in enumerate(self.voices):
                if voice.look(now):
                    self._change(step, channel)
            wait -= 1
            if wait <= 0:
                wait = None if self.over else self._read(step, now)
            if step.starts or wait is None:
                yield step
                pending = 0
            pending += 1
            if wait is None:
                return

    def _change(self, step: Step, channel: int) -> None:
        """Replace what comes next, without a restart as the channel does not stop."""
        voice = self.voices[channel]
        if channel in step.stops:
            new = step.starts[channel]
            step.starts[channel] = new._replace(
                loop=voice.next.sample, loop_length=voice.next.length
            )
        else:
            step.starts[channel] = Start(
                *voice.next, *voice.next, voice.period, voice.volume
            )

    def _start(self, step: Step, now: int, voice: int, first: Part, then: Part) -> None:
        chip = self.voices[voice]
        chip.start(now, first, chip.period, chip.volume)
        step.stops.add(voice)
        step.starts[voice] = Start(*first, *then, chip.period, chip.volume)

    def _next(self) -> int:
        self.at += 1
        return self.song[self.at - 1]

    def _read(self, step: Step, now: int) -> int | None:
        """Carry out what is due, and return the wait or None at the end."""
        played = {}
        while True:
            status = self._next()
            kind, channel = (status | 0x80) & 0xF0, status & 0x0F
            if status | 0x80 == 0xFC:
                return None
            if kind == 0x90:
                key, volume = self._next(), self._next() >> 1
                self.heard = max(self.heard, self.at)
                if channel == DRUM_CHANNEL:
                    self._drum(step, now, key, volume)
                elif key >= played.get(channel, 0):  # the highest of a chord
                    played[channel] = key
                    self._note(step, now, channel, key, volume)
            elif kind == 0x80:
                key = self._next()
                if channel != DRUM_CHANNEL and key == self.voices[channel].key:
                    self._release(step, channel)
            elif kind == 0xC0:
                self._next()  # the game does not use it
            elif kind == 0xA0:
                status = self._loop(channel, status)
            elif kind != 0xB0:
                raise GameError(f"unknown code {status:#x} in a song")
            if status & 0x80:
                wait = self._next()
                return wait & 0x7F | self._next() << 7 if wait & 0x80 else wait

    def _loop(self, channel: int, status: int) -> int:
        """Return the code whose wait is next; a count of zero marks the start."""
        times = self._next()
        if not times:
            self.loops[channel] = (self.at, status, 0)
            return status
        start, first_status, left = self.loops[channel]
        if not start:  # some songs repeat from a mark they never set
            return status
        if left == 1:
            self.loops[channel] = (start, first_status, 0)
            return status
        self.loops[channel] = (start, first_status, (left or times) - 1)
        self.at = start
        self.over = self.last_note is not None and self.heard >= self.last_note
        return first_status

    def _note(self, step: Step, now: int, channel: int, key: int, volume: int) -> None:
        voice = self.voices[channel]
        voice.key = key
        tone = key - voice.instrument.lowest
        while tone < 0:
            tone += 12
        while tone >= TONES:
            tone -= 12
        voice.period, voice.volume = self.kit.periods[tone], volume
        voice.state = "started"
        self._start(step, now, channel, *voice.instrument.parts[:2])

    def _release(self, step: Step, channel: int) -> None:
        voice = self.voices[channel]
        if voice.ends:
            voice.state, voice.next = "released", voice.instrument.parts[2]
            self._change(step, channel)

    def _drum(self, step: Step, now: int, key: int, volume: int) -> None:
        if key not in self.kit.drums:
            return
        voice = self.voices[DRUM_VOICE]
        part, voice.period = self.kit.drums[key]
        voice.volume, voice.state = volume, "drum"
        self._start(step, now, DRUM_VOICE, part, SILENT)


def read_archives(files: dict[str, bytes]) -> dict[int, bytes]:
    """Return the instruments of Altered Destiny, by their place in the list."""
    found = {}
    for name, data in files.items():
        if name.endswith(".bulk"):
            (entries,) = struct.unpack_from(">H", data, 16)
            for entry in range(entries):
                number, at, size = struct.unpack_from(">H2I", data, 18 + 10 * entry)
                found[number] = data[at : at + size]
    return found


def read_kit(
    program: bytes, places: Places, files: dict[str, bytes]
) -> tuple[Kit, dict[str, bytes]]:
    """Return the sounds, and the samples they are parts of."""
    archived = read_archives(files)
    samples, instruments = {SILENT.sample: SILENCE}, []
    lines = files[INSTRUMENTS].decode("ascii").splitlines()
    for number, line in enumerate(lines):
        file, *numbers = line.split("\t")[:5]
        file = file.lower()
        data = files.get(file) or archived.get(number)
        if not data:  # a few are not on the disks, and no song needs them
            instruments.append(None)
            continue
        lowest, held, released = [int(number) for number in numbers if number][:3]
        body = read_sample(data)
        parts = []
        for name, start, end in zip(
            ("start", "held", "released"),
            (0, held, released),
            (held, released, len(body)),
            strict=True,
        ):
            part = Part(f"{file} {name}", (end - start) // 2)
            samples[part.sample] = body[start:end]
            parts.append(part)
        instruments.append(Instrument(tuple(parts), lowest))

    drums = {}
    for number in range(DRUM_KEYS):
        sound = program[places.drums + number] - CHANNELS
        if sound >= DRUM_SOUNDS:
            continue
        (name_at,) = struct.unpack_from(">I", program, places.drum_names + 4 * sound)
        name = program[name_at : program.index(0, name_at)].decode("ascii").lower()
        samples[name] = read_sample(files[name])
        (period,) = struct.unpack_from(">H", program, places.drum_periods + 2 * number)
        drums[LOWEST_DRUM + number] = (Part(name, len(samples[name]) // 2), period)
    periods = struct.unpack_from(f">{TONES}H", program, places.periods)
    return Kit(instruments, drums, periods), samples


def read_songs(game: Game, resources: Resources) -> Iterator[tuple[str, bytes]]:
    rooms = dict(struct.iter_unpack(">HI", resources.read_named(MUSIC_INDEX)))
    for name, room in game.rooms.items():
        key = rooms[room]
        yield name, unpack(resources.read(SWAPPED.get(key, key)))


def build(files: dict[str, bytes]) -> tuple[Game, bytes, list[str]]:
    for game in GAMES:
        if zlib.crc32(files.get(game.program, b"")) == game.contents:
            break
    else:
        raise GameError("not a supported game or release")
    program = bytes(load_executable(files[game.program], 0)[0])
    kit, samples = read_kit(program, game.places, files)
    songs = dict(read_songs(game, Resources(program, game.places, files)))
    steps = [list(Player(song, kit).steps()) for song in songs.values()]
    used = {
        name
        for song in steps
        for step in song
        for note in step.starts.values()
        for name in (note.sample, note.loop)
    }
    module = build_module(
        Credits("Music", game.title, "Russell Shiffer", 1991),
        steps,
        {name: data for name, data in samples.items() if name in used},
    )
    return game, module, list(songs)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        game, module, songs = build(read_files(source))
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, source, game.key, songs)
    print(f"{target}: {len(module)} bytes, {len(songs)} songs")


if __name__ == "__main__":
    main()
