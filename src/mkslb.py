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
"""Build a custom module with the songs of games by Origin, SSI and Binary Systems.

usage: mkslb.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip of AutoDuel (0916), Windwalker (1391), Starflight (0855), Curse of
the Azure Bonds (0982), Gateway to the Savage Frontier (2160) or Treasures of the Savage
Frontier (0992). OUTFILE is a custom module; by convention its name ends in .cus.

These games share a format and, but for details, a player, which Moebius has too. It is
compiled anew in each and needs the system, so this script works out the notes by its
rules. The songs have no names: they go by the game's numbers, the longest first.

The licence above covers this script only, not the game's music in OUTFILE.
"""

import struct
import sys
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from amigadisk import GameError, adf_tree, read_disks
from custom import PAL_CLOCK
from gameinfo import write_info
from steps import VOLUME, Credits, Start, Step, build_module


class Game(NamedTuple):
    key: str  # in games.json
    title: str
    year: int
    checksum: int  # of the songs
    obeys_loudness: bool = True
    has_instruments: bool = False
    has_noise: bool = False  # as the fourth voice
    stops_at_rests: bool = False  # else only silent
    skips_first_track: bool = False


GAMES = {
    "autoduel.slb": Game(
        "autoduel", "AutoDuel", 1988, 0x5FD6175D, obeys_loudness=False, has_noise=True
    ),
    "windwalk.slb": Game(
        "windwalker", "Windwalker", 1989, 0x2F31E57F, has_instruments=True
    ),
    "starflt.slb": Game(
        "starflight", "Starflight", 1986, 0x1497399E, has_instruments=True
    ),
    "curse.slb": Game(
        "curse-azure-bonds",
        "Curse of the Azure Bonds",
        1991,
        0x54519AD1,
        stops_at_rests=True,
    ),
    "gateway.slb": Game(
        "gateway-savage-frontier",
        "Gateway to the Savage Frontier",
        1991,
        0xA19A64D8,
        stops_at_rests=True,
        skips_first_track=True,
    ),
    "treasure.slb": Game(
        "treasures-savage-frontier",
        "Treasures of the Savage Frontier",
        1992,
        0x74C3D414,
        stops_at_rests=True,
        skips_first_track=True,
    ),
}

RATE = 200  # of the player's clock, per second
TIMER = round(PAL_CLOCK / RATE) - 1

# In the songs' file
MAGIC, SONG_COUNT, OFFSETS = b"SLBR", 8, 10
TRACKS = 14  # in a song

REST, INSTRUMENT, LOUDNESS, END = 0x80, 0x81, 0x84, 0xFF
LOUDER, MUTED = 4, 7  # instruments
TIED = 0x40  # with a length
WHOLE = 0x6900

PITCHES = (760, 717, 677, 639, 603, 569, 537, 507, 479, 452, 427, 403)
# Each wave is one ramp. Low notes have longer ones, by these factors.
WAVE_FACTORS = (1, 3, 6)
WAVE_LIMITS = (375, 750)
WAVE_LENGTH = 18
WAVES_START = bytes(range(7, 128, 15))  # in the program
WAVES_CONTENTS = 0xF6012D2E  # CRC
NOISE_LENGTH = 512  # made by the game as it starts, from the time of day
NOISE_SCALE = 1 << 22


@dataclass
class Voice:
    at: int
    loudness: int
    time: int = 1
    rest: int = 0  # of the last division
    instrument: int = 0
    sounding: bool = False
    tied: bool = False
    gap: bool = False  # after a note, as the next is the same


def read_game(source: Path) -> tuple[Game, bytes, dict[str, bytes]]:
    """Return the game, its songs and its waves."""
    files = [file for disk in read_disks(source) for file in adf_tree(disk)]
    for name, data in files:
        game = GAMES.get(name)
        if game and zlib.crc32(data) == game.checksum:
            return game, data, _find_waves([data for _, data in files])
    raise GameError("not a supported release")


def _find_waves(files: list[bytes]) -> dict[str, bytes]:
    for data in files:
        at = data.find(WAVES_START)
        waves = data[at : at + sum(WAVE_FACTORS) * WAVE_LENGTH]
        if at >= 0 and zlib.crc32(waves) == WAVES_CONTENTS:
            return {
                f"wave {n}": waves[sum(WAVE_FACTORS[:i]) * WAVE_LENGTH :][
                    : n * WAVE_LENGTH
                ]
                for i, n in enumerate(WAVE_FACTORS)
            }
    raise GameError("no waves in the program")


def make_noise() -> bytes:
    """Make noise by the game's own sums. It differs each time in the game."""
    state, noise = 1, bytearray()
    for _ in range(NOISE_LENGTH):
        state = (state * 0x6D25 + 1) & 0xFFFFFFFF
        noise.append((state & 0x3FFFFFFF) // NOISE_SCALE)
    return bytes(noise)


def split_songs(data: bytes) -> list[bytes]:
    if not data.startswith(MAGIC):
        raise GameError("no songs")
    count = data[SONG_COUNT]
    *starts, _ = struct.unpack_from(f">{count + 1}H", data, OFFSETS)
    songs = data[OFFSETS + 2 * (count + 1) :]
    return [songs[start:] for start in starts]


def read_length(code: int) -> int:
    length = WHOLE >> (code & 7)
    if code & 8:  # dotted
        length = (length >> 1) * 3
    if tuplet := code >> 3 & 6:
        length = length // (tuplet + 1) * tuplet
    return length


def play(game: Game, song: bytes) -> Iterator[tuple[int, dict[int, Start | None]]]:
    """Yield when something changes, and the new notes by channel. None is a rest."""
    tempo, loudness, count = struct.unpack_from(">HBB", song)
    tempo = tempo * 105 // 24000
    tracks = struct.unpack_from(f">{count}H", song, 4)
    voices = [Voice(TRACKS + at, loudness) for at in tracks[game.skips_first_track :]]
    now = 0
    while any(voice.time for voice in voices):
        now = min(voice.time for voice in voices if voice.time)
        changes = {}
        for channel, voice in enumerate(voices):
            if voice.time == now:
                sound = _advance(game, song, tempo, channel, voice)
                if sound != "same":
                    changes[channel] = sound
        yield now, changes


def _advance(
    game: Game, song: bytes, tempo: int, channel: int, voice: Voice
) -> Start | str | None:
    """Play a voice's next event. Return the note, or "same" if the last one goes on."""
    if voice.gap:
        voice.gap = voice.sounding = False
        voice.time += 1
        return None
    was_sounding = voice.sounding
    while REST < song[voice.at] < END:
        command, value = song[voice.at : voice.at + 2]
        if command == INSTRUMENT and game.obeys_loudness:
            voice.tied = False
            voice.instrument = value if game.has_instruments else 0
        elif command == LOUDNESS and game.obeys_loudness:
            voice.loudness = value
        voice.at += 2
    if song[voice.at] == END:
        voice.time, voice.sounding = 0, False
        return None if was_sounding else "same"

    pitch, code = song[voice.at : voice.at + 2]
    length, rest = divmod(read_length(code), tempo)
    voice.time += length
    voice.rest += rest
    if voice.rest >= tempo:
        voice.time += 1
        voice.rest -= tempo
    voice.at += 2
    if pitch == REST:
        voice.sounding = voice.tied = False
        return None
    goes_on, voice.tied = voice.tied, bool(code & TIED)
    voice.sounding = True
    if not voice.tied and song[voice.at] == pitch:
        voice.gap = True
        voice.time -= 1
    return "same" if goes_on else _make_note(game, channel, voice, pitch)


def _make_note(game: Game, channel: int, voice: Voice, pitch: int) -> Start | None:
    loudness = voice.loudness
    if voice.instrument == MUTED or not loudness:
        return None
    if voice.instrument == LOUDER:
        loudness = min(2 * loudness, 127)
    octave = pitch // 12 - 5
    period = PITCHES[pitch % 12]
    period = period >> min(octave, 2) if octave > 0 else period << min(-octave, 2)
    volume = (loudness >> 3) + 3
    if game.has_noise and channel == 3:
        words = NOISE_LENGTH // 2
        return Start("noise", words, "noise", words, period, volume)
    factor = WAVE_FACTORS[sum(period >= limit for limit in WAVE_LIMITS)]
    wave, words = f"wave {factor}", factor * WAVE_LENGTH // 2
    return Start(wave, words, wave, words, (period + factor // 2) // factor, volume)


def make_steps(game: Game, song: bytes) -> Iterator[Step]:
    before, sounding = 0, set()
    for now, played in play(game, song):
        changes = {channel: note for channel, note in played.items() if channel < 4}
        notes = {channel: note for channel, note in changes.items() if note}
        rests = (changes.keys() - notes.keys()) & sounding
        # A note changes the wave of a channel that is on without restarting it
        yield Step(
            now - before,
            timer=0 if before else TIMER,
            stops=rests if game.stops_at_rests else set(),
            starts=notes,
            writes=[(VOLUME + 16 * channel, 0) for channel in sorted(rests)],
        )
        sounding = (sounding - rests) | notes.keys()
        before = now


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        game, data, samples = read_game(source)
        songs = [list(make_steps(game, song)) for song in split_songs(data)]
        longest_first = sorted(
            range(len(songs)), key=lambda n: -sum(step.wait for step in songs[n])
        )
        credits = Credits(game.title, game.title, "unknown", game.year)
        if game.has_noise:
            samples["noise"] = make_noise()
        module = build_module(credits, [songs[n] for n in longest_first], samples)
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, source, game.key, [f"song {n}" for n in longest_first])
    print(f"{target}: {len(module)} bytes, {len(songs)} songs")


if __name__ == "__main__":
    main()
