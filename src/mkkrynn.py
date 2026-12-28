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
"""Build a DeliTracker/UADE custom module from a Krynn game by SSI for the Amiga.

usage: mkkrynn.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip of Champions of Krynn (0986) or Death Knights of Krynn
(0987). Other releases are refused, as the replayer's address differs.

The replayer is SSI's own code, lifted from the game. The licence above covers
this script, not the module it builds.
"""

import hashlib
import struct
import sys
import zipfile
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

import soundx
from amigadisk import GameError, adf_tree, read_disks
from amigahunk import load_executable
from gameinfo import write_info
from imploder import explode


class Game(NamedTuple):
    id: str  # in games.json
    title: str
    year: int
    author: str
    sha256: str  # of the program
    load: Callable[[bytes, int], tuple[bytearray, dict[int, int]]]
    tick: int  # where the replayer starts, with the program's hunks from 0
    songs: dict[str, str]  # file and scene


GAMES = [
    Game(
        id="champions",
        title="Champions of Krynn",
        year=1990,
        author="John Halbleib",
        sha256="a4e922a1d17686bed2bc6e7d72ab6f6b534348a4bbd6c1ac526e54fb61038803",
        load=load_executable,
        tick=0x5C98E,
        songs={"krynn": "title"},
    ),
    Game(
        id="deathknights",
        title="Death Knights of Krynn",
        year=1991,
        author="George Sanger & Dave Govett",
        sha256="9c9d60837c954fb2c324df6703bbad59dcf360c5647a7c2b8ee09a82a80b263a",
        load=explode,
        tick=0x56A7A,
        songs={
            "krynn.smu": "title",
            "action.smu": "action",
            "undead.smu": "undead",
            "horror.smu": "horror",
            "lordsoth.smu": "Lord Soth",
            "sorrow.smu": "sorrow",
            "victory.smu": "victory",
        },
    ),
]
TICK_BYTES = 0x75A
FREQUENCY_BYTES, LENGTH_BYTES = 0x200, 0x80  # in the file "periodtable"
INSTRUMENT_SLOTS = 8


class _Sounds:
    """Finds forms by name as the game does: in their own file or the shared one."""

    def __init__(self, files: dict[str, bytes]) -> None:
        self._files, self._shared, name = files, {}, ""
        for tag, content in soundx.chunks(files["sounddata"], padded=False):
            if tag == b"NAME":
                name = soundx.read_name(content)
            else:
                self._shared[name] = content

    def find(self, name: str) -> bytes:
        if name not in self._files:
            return self._shared[name]
        ((_, form),) = soundx.chunks(self._files[name])
        return form

    def read_instrument(self, name: str) -> soundx.Instrument:
        parts = {
            tag: self.find(soundx.read_name(part))
            for tag, part in soundx.chunks(self.find(name), 4, padded=False)
        }
        sample = dict(soundx.chunks(parts[b"SAMP"], 4))
        scripts = (parts.get(tag, b"ENVL")[4:] for tag in (b"PTCH", b"VLUM"))
        return soundx.Instrument(*scripts, sample[b"VHDR"], sample[b"BODY"])


def _read_replayer(game: Game, files: dict[str, bytes]) -> soundx.Replayer:
    image, pointers = game.load(files["game"], 0)
    end = game.tick + TICK_BYTES
    if any(game.tick <= at < end for at in pointers):
        raise GameError("replayer isn't where it should be")
    tables = files["periodtable"]
    return soundx.Replayer(
        tick=bytes(image[game.tick : end]),
        frequencies=tables[:FREQUENCY_BYTES],
        lengths=tables[FREQUENCY_BYTES : FREQUENCY_BYTES + LENGTH_BYTES],
        instrument_slots=INSTRUMENT_SLOTS,
        ends_with_last_track=False,
    )


def _read_song(sounds: _Sounds, name: str) -> soundx.Song:
    score = soundx.read_score(sounds.find(name))
    instruments = [sounds.read_instrument(x) for x in score.instruments]
    return soundx.Song(score.tempo, score.tracks, instruments)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        files = {
            name: data for adf in read_disks(source) for name, data in adf_tree(adf)
        }
        digest = hashlib.sha256(files.get("game", b"")).hexdigest()
        game = next((game for game in GAMES if game.sha256 == digest), None)
        if not game:
            raise GameError("not a known release of a Krynn game")
        sounds = _Sounds(files)
        module = soundx.build_module(
            game.title,
            game.year,
            game.author,
            _read_replayer(game, files),
            [_read_song(sounds, name) for name in game.songs],
        )
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: damaged game data ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(target, game.id, game.songs.values())
    print(f"{target}: {len(module)} bytes, {len(game.songs)} subsongs")
    for n, scene in enumerate(game.songs.values(), 1):
        print(f"{n:3}  {scene}")


if __name__ == "__main__":
    main()
