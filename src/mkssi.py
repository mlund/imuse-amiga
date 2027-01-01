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
"""Build a DeliTracker/UADE custom module from a game by SSI for the Amiga.

usage: mkssi.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip of Champions of Krynn (0986), Death Knights of Krynn (0987),
Buck Rogers: Countdown to Doomsday (1994, or 0445 in German) or Sword of Aragon (2277).
Other releases are refused, as the replayer's address differs.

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


def _i16(data: bytes, at: int) -> int:
    return struct.unpack_from(">h", data, at)[0]


def _load_huffman(packed: bytes, base: int) -> tuple[bytearray, dict[int, int]]:
    """Load a program that the game's installer unpacks: Huffman codes for words."""
    size, tree, words = struct.unpack_from(">3I", packed)
    longs = struct.iter_unpack(">I", packed[12:tree])
    bits = (long >> n & 1 for (long,) in longs for n in range(31, -1, -1))

    def read(count: int) -> bytes:
        found = b""
        while len(found) < count:
            at = tree
            while step := _i16(packed, at):
                at += 2 + step * next(bits)
            leaf = _i16(packed, at + 2)  # a byte if negative, else where its word is
            at = words + leaf
            found += packed[at : at + 2] if leaf >= 0 else bytes([leaf & 0xFF])
        return found

    parts = []
    left = size
    while left > 0:
        repeats, value = read(2)
        part = bytes([value]) * (2 * repeats) if repeats else read(2 * value)
        parts.append(part)
        left -= len(part)
    return load_executable(b"".join(parts), base)


class Game(NamedTuple):
    id: str  # in games.json
    title: str
    year: int
    author: str | None
    load: Callable[[bytes, int], tuple[bytearray, dict[int, int]]]
    ticks: dict[str, int]  # where the replayer starts, by the program's SHA-256
    tick_bytes: int
    songs: dict[str, str]  # file and scene
    program: str = "game"  # the one with the replayer


GAMES = [
    Game(
        id="champions",
        title="Champions of Krynn",
        year=1990,
        author="John Halbleib",
        load=load_executable,
        ticks={
            "a4e922a1d17686bed2bc6e7d72ab6f6b534348a4bbd6c1ac526e54fb61038803": 0x5C98E
        },
        tick_bytes=0x75A,
        songs={"krynn": "title"},
    ),
    Game(
        id="deathknights",
        title="Death Knights of Krynn",
        year=1991,
        author="George Sanger & Dave Govett",
        load=explode,
        ticks={
            "9c9d60837c954fb2c324df6703bbad59dcf360c5647a7c2b8ee09a82a80b263a": 0x56A7A
        },
        tick_bytes=0x75A,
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
    Game(
        id="buckrogers",
        title="Buck Rogers: Countdown to Doomsday",
        year=1991,
        author="Tom Wahl",
        load=_load_huffman,
        ticks={
            "34b15bf97d5ac6f788a5913be3d64ed1d03b8a19b059247042b3d7a9cf12da59": 0x4C70A,
            "67e08f60804ce871b966b04183050ac5c43f0f358f38deb30031e09fb158a365": 0x4C95E,
        },
        tick_bytes=0x776,
        # Named after where the story plays them. x6 and x8 repeat x4 and x7, and x9
        # lacks its instrument.
        songs={
            "x0": "title",
            "x1": "danger",
            "x2": "monsters",
            "x3": "plight",
            "x4": "triumph",
            "x5": "success",
            "x7": "arrival",
        },
    ),
    Game(
        id="swordofaragon",
        title="Sword of Aragon",
        year=1990,
        author=None,
        load=load_executable,
        ticks={
            "991d7aa773a0d0d7e09c022d39da985026bb7968aaa32aa4db0e91e034f9d71f": 0x2136
        },
        tick_bytes=0x776,
        songs={"win": "win", "lose": "lose"},
        program="soundx",
    ),
]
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
        if (form := self.find(name)).startswith(b"8SVX"):  # only a sample
            sample = dict(soundx.chunks(form, 4))
            return soundx.Instrument(b"", b"", sample[b"VHDR"], sample[b"BODY"])
        parts = {
            tag: self.find(soundx.read_name(part))
            for tag, part in soundx.chunks(form, 4, padded=False)
        }
        sample = dict(soundx.chunks(parts[b"SAMP"], 4))
        scripts = (parts.get(tag, b"ENVL")[4:] for tag in (b"PTCH", b"VLUM"))
        return soundx.Instrument(*scripts, sample[b"VHDR"], sample[b"BODY"])


def _read_replayer(game: Game, start: int, files: dict[str, bytes]) -> soundx.Replayer:
    image, pointers = game.load(files[game.program], 0)
    end = start + game.tick_bytes
    if any(start <= at < end for at in pointers):
        raise GameError("replayer isn't where it should be")
    tables = files["periodtable"]
    return soundx.Replayer(
        tick=bytes(image[start:end]),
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
        for game in GAMES:
            digest = hashlib.sha256(files.get(game.program, b"")).hexdigest()
            if digest in game.ticks:
                break
        else:
            raise GameError("not a known release of these games")
        sounds = _Sounds(files)
        module = soundx.build_module(
            game.title,
            game.year,
            game.author or "unknown",
            _read_replayer(game, game.ticks[digest], files),
            [_read_song(sounds, name) for name in game.songs],
        )
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, StopIteration, ValueError, struct.error) as e:
        sys.exit(f"{source}: damaged game data ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    start = game.ticks[digest]
    write_info(
        target,
        source,
        game.id,
        game.songs.values(),
        program=game.program,
        code=range(start, start + game.tick_bytes),
        tick=start,
    )
    print(f"{target}: {len(module)} bytes, {len(game.songs)} subsongs")
    for n, scene in enumerate(game.songs.values(), 1):
        print(f"{n:3}  {scene}")


if __name__ == "__main__":
    main()
