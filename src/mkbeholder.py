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
"""Build a DeliTracker/UADE custom module from Eye of the Beholder I or II, Amiga.

usage: mkbeholder.py SOURCE OUTFILE    (Python 3.10 or newer)

SOURCE is the SPS zip of an English release (I: 0116, II: 0834). Others are
refused, as the replayer's addresses differ.

The replayer is Westwood's own code, lifted from the game. The licence above
covers this script, not the module it builds.
"""

import hashlib
import struct
import sys
import zipfile
import zlib
from pathlib import Path
from typing import NamedTuple

import soundx
from amigadisk import GameError, adf_tree, read_disks
from amigahunk import load_executable
from gameinfo import write_info


class Song(NamedTuple):
    name: str
    files: tuple[str, ...]  # in loading order: a name's first sound counts
    scene: str


class Game(NamedTuple):
    id: str  # in games.json
    title: str
    year: int
    author: str
    program: str
    sha256: str
    # Where the replayer sits, with the program's hunks laid out from 0.
    tick: tuple[range, ...]
    frequencies: range
    lengths: range
    songs: list[Song]


INTRO1_SOUNDS = ("intro1.cps", "intro2.cps", "intro4.cps", "intro5.cps")
# The game has this code three times, one in each program that plays a song.
BEHOLDER = Game(
    id="beholder",
    title="Eye of the Beholder",
    year=1991,
    author="Paul Mudra",
    program="eob1",
    sha256="e291b41a5678c7c1fc7f726e098112d67e9e55e131d4b3995e2fe7428b200991",
    tick=(range(0x2D1E, 0x348C),),
    frequencies=range(0x9360, 0x9560),
    lengths=range(0x9560, 0x95E0),
    songs=[
        Song("newintro1", (*INTRO1_SOUNDS, "newintro1.cps"), "introduction"),
        Song("chargen1", (*INTRO1_SOUNDS, "chargen1.cps"), "creating characters"),
        Song("finale", ("finale1.cps", "finale2.cps", "finale.cps"), "ending"),
    ],
)

SAMPLES = ("outtakes1.cps", "outtakes2.cps")
INTRO2 = ("bigpipe3a.cps", "panflute5.cps", *SAMPLES, "fin.sam", "intro.sam")
CHARGEN2 = ("bassguitar1", "flute3c", "panflute5", "chargen2", "chargen3")
FINALE2 = ("bigpipe3a.cps", *SAMPLES, "fin.sam", "finale.sam")
# Tunes that the game plays on events, by the area whose file has them first.
CUES = {
    "dung": "2guards calandra dream dwarf grdinsal insal kheban",
    "forest": "oldlady magicmth castle1 bdrtrick",
    "mezz": "2cleric 1cleric 4winddr blooddr",
    "silver": "beholder dransilv mantis2 tanglor1 tanglor2",
    "azure": "dran1azr frostgt frostded dran2azr",
    # Not implode, which is blooddr again.
    "crimson": "dran1crm dran2crm dran3crm dran4crm drandrag dyingman ojel stonegt",
}
AREAS = {
    "dung": "dungeon",
    "forest": "forest",
    "mezz": "mezzanine",
    "silver": "Silver Tower",
    "azure": "Azure Tower",
    "crimson": "Crimson Tower",
}
BEHOLDER2 = Game(
    id="beholder2",
    title="Eye of the Beholder II",
    year=1992,
    author="Frank Klepacki",
    program="eobii",
    sha256="8afb9ad5fd92e512df4983da232d0426655ec2fa182ab8c29da6a8bba95bb09c",
    # The gap tests the player's sound setting.
    tick=(range(0x21E16, 0x21E1A), range(0x21E22, 0x22594)),
    frequencies=range(0x3DCE8, 0x3DEE8),
    lengths=range(0x3DEE8, 0x3DF68),
    songs=[
        *(Song(f"intro1{x}", INTRO2, f"introduction, part {x}") for x in "abc"),
        Song("chargen3", tuple(f"{x}.cps" for x in CHARGEN2), "creating characters"),
        *(
            Song(name, (*SAMPLES, "outtakes3.cps", f"{area}.out"), f"{place}: {name}")
            for area, place in AREAS.items()
            for name in CUES[area].split()
        ),
        # finale1a is on the disk too, but the game neither plays it nor has its
        # timpani: that file is blank.
        *(Song(f"finale1{x}", FINALE2, f"ending, part {x}") for x in "bcd"),
    ],
)

GAMES = (BEHOLDER, BEHOLDER2)

Loaded = dict[tuple[bytes, str], bytes]  # an IFF form by type and name

# --- Game files ---------------------------------------------------------------


def unpack(packed: bytes) -> bytes:
    """Return the contents of a CPS file."""
    _, method, size, palette = struct.unpack_from("<HHIH", packed)
    at, out = 10 + palette, bytearray()
    if method == 0:
        return packed[at : at + size]
    if method == 4:
        return _unpack_lcw(packed[at:])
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


def _unpack_lcw(packed: bytes) -> bytes:
    """Undo Westwood's LCW packing, also known as format 80."""
    at, out = 0, bytearray()
    while (code := packed[at]) != 0x80:
        at += 1
        if 0x80 < code < 0xC0:
            out += packed[at : at + code - 0x80]
            at += code - 0x80
            continue
        if code < 0x80:
            count = (code >> 4) + 3
            start = len(out) - ((code & 15) << 8 | packed[at])
            at += 1
        else:
            count = (code & 0x3F) + 3
            if code >= 0xFE:
                (count,) = struct.unpack_from("<H", packed, at)
                at += 2
            if code == 0xFE:
                out += packed[at : at + 1] * count
                at += 1
                continue
            (start,) = struct.unpack_from("<H", packed, at)
            at += 2
        for i in range(start, start + count):  # may overlap what it writes
            out.append(out[i])
    return bytes(out)


def _load(files: dict[str, bytes], names: tuple[str, ...]) -> Loaded:
    """Return the sounds and scores that the game has after loading the files."""
    loaded = {}
    for name in names:
        for _, form in soundx.chunks(unpack(files[name])):
            title = soundx.read_name(dict(soundx.chunks(form, 4))[b"NAME"])
            loaded.setdefault((form[:4], title), form)
    return loaded


def _read_song(loaded: Loaded, name: str) -> soundx.Song:
    score = soundx.read_score(loaded[b"SMUS", f"{name}.smus"])
    instruments = []
    for instrument in score.instruments:
        parts = dict(soundx.chunks(loaded[b"INST", instrument], 4))
        sample = loaded[b"8SVX", soundx.read_name(parts[b"SAMP"])]
        sound = dict(soundx.chunks(sample, 4))
        scripts = (parts.get(b"PTCH", b""), parts.get(b"VLUM", b""))
        instruments.append(soundx.Instrument(*scripts, sound[b"VHDR"], sound[b"BODY"]))
    return soundx.Song(score.tempo, score.tracks, instruments)


def _read_replayer(game: Game, program: bytes) -> soundx.Replayer:
    image, pointers = load_executable(program, 0)
    if any(at in part for at in pointers for part in game.tick):
        raise GameError("replayer isn't where it should be")
    tick = b"".join(bytes(image[part.start : part.stop]) for part in game.tick)
    tables = (bytes(image[x.start : x.stop]) for x in (game.frequencies, game.lengths))
    return soundx.Replayer(tick, *tables, 16, ends_with_last_track=True)


def _is_release(files: dict[str, bytes], game: Game) -> bool:
    return hashlib.sha256(files.get(game.program, b"")).hexdigest() == game.sha256


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        files = {
            name: data for adf in read_disks(source) for name, data in adf_tree(adf)
        }
        game = next((game for game in GAMES if _is_release(files, game)), None)
        if not game:
            raise GameError("not an English release of Eye of the Beholder I or II")
        module = soundx.build_module(
            game.title,
            game.year,
            game.author,
            _read_replayer(game, files[game.program]),
            [_read_song(_load(files, song.files), song.name) for song in game.songs],
        )
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, KeyError, struct.error) as e:
        sys.exit(f"{source}: damaged game data ({e!r})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module)
    write_info(
        target,
        source,
        game.id,
        (song.scene for song in game.songs),
        program=game.program,
        code=game.tick,
        tick=game.tick[0].start,
        frequencies=game.frequencies,
        lengths=game.lengths,
    )
    print(f"{target}: {len(module)} bytes, {len(game.songs)} subsongs")
    for n, song in enumerate(game.songs, 1):
        print(f"{n:3}  {song.scene}")


if __name__ == "__main__":
    main()
