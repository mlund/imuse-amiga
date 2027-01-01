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
"""Copy the tracker modules that lie unpacked on the disks of Amiga games.

usage: mkdiskmods.py SOURCE OUT    (Python 3.10 or newer)

SOURCE is the SPS zip of a game in the README's list. OUT is a file, but a folder for a
game with more than one song.

The licence above covers this script, not the music.
"""

import sys
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path

from amigadisk import GameError, adf_tree, read_disks
from gameinfo import write_info


@dataclass(frozen=True)
class Module:
    """Where a module is, which may be inside the game's program."""

    file: str  # or "disk 0" and so on, for a disk without files
    start: int
    size: int
    crc: int


GAMES = {
    "advancedfruitmachinesimulator": {
        "fruitmach": Module("fruity", 327368, 28944, 0xF1FC27F7),
        "fruitdits": Module("fruity", 332728, 33976, 0x43CE93DD),
    },
    "amigaspielesammlungband1": {
        "jumbo.space.ende": Module("menu", 37636, 168436, 0x0A7765EA),
        "jumbo.mega-roll": Module("rc", 37546, 97224, 0x655FB534),
    },
    "billiardsiisimulator": {
        "BILLe": Module("contact.mod", 0, 31774, 0xFF782DB4),
    },
    "blitztennis": {
        "tennis1": Module("tape2", 0, 26218, 0xFA97A03F),
    },
    "capncarnage": {
        "weird": Module("tune1.cap", 0, 59182, 0xD212A5EA),
    },
    "cohortii": {
        "cohort_title": Module("tune2.dat", 0, 75496, 0xE03C6C87),
        "battle": Module("tune1.dat", 0, 78370, 0xF0E70EEB),
    },
    "computerthirdreich": {
        "m1": Module("m1", 0, 20496, 0xD9F53B94),
        "m2": Module("m2", 0, 15236, 0xB8869991),
        "m3": Module("m3", 0, 10382, 0x38E5A54D),
    },
    "dominium": {
        "PRINC4": Module("game.mod", 0, 59576, 0x1B793E30),
        "PRESENT": Module("presents.acm", 83843, 42132, 0x93B68865),
        "MACABRE": Module("presents.acm", 125975, 49794, 0xEB34D65B),
        "CEREMONIE": Module("presents.acm", 175769, 66228, 0x2172923F),
        "BATAILLE": Module("presents.acm", 241997, 49176, 0x35058ABC),
    },
    "dragonfighter": {
        "dragon's tavern": Module("tavern.m", 0, 56762, 0xA8CF1E44),
        "dragon's shop": Module("shop.m", 0, 60720, 0x0BC13C42),
    },
    "ecophantoms": {
        "ecomix2": Module("tune", 0, 112480, 0x3BAF2157),
    },
    "firehawk": {
        "firehawk": Module("firehawk", 0, 65118, 0x9CCDDEF2),
    },
    "flamingotours": {
        "tm_theme": Module("tm_theme.mod", 0, 73604, 0xE93E654B),
        "tm_title": Module("tm_title.mod", 0, 66106, 0xF1D804CE),
    },
    "futurespace": {
        "disk2": Module("disk 1", 1024, 82176, 0xF82A390C),
        "disk1": Module("disk 2", 1024, 84430, 0xF4C85AC4),
        "22-05-94": Module("disk 3", 1024, 80136, 0xC5D29DFD),
    },
    "germcrazy": {
        "tune": Module("tune.chp", 0, 202216, 0xEFD8523E),
    },
    "heartofthedragon": {
        "approach": Module("strack1", 0, 79750, 0x4ACBF2C2),
    },
    "highseastrader": {
        "hst": Module("mod.hst", 0, 65962, 0x2E26D78A),
        "intro": Module("mod.intro", 0, 79026, 0x48406B3F),
    },
    "hungaryforfun": {
        "imagine--(short)": Module("menu.exe", 88898, 25130, 0x16AF10F5),
    },
    "internationalsportschallenge": {
        "end": Module("end.mod", 0, 91442, 0xAA85FA4A),
    },
    "italiannight1999": {
        "maintheme": Module("intro", 253284, 105312, 0x7C6E05EF),
    },
    "khalaan": {
        "kaal": Module("music.pat", 0, 35968, 0xDB0F9B38),
    },
    "magicfly": {
        "magicfly2": Module("mf_music.dat", 0, 84640, 0xF9894B2F),
    },
    "megafortress": {
        "mega": Module("mega.mod", 0, 136412, 0xE8F572C8),
    },
    "mig29msuperfulcrum": {
        "mig29ii": Module("mig29_2.etd", 0, 151202, 0x38AB6E0E),
        "migwelldone": Module("migwell.etd", 0, 53784, 0x08E1F600),
    },
    "nighthawkf117astealthfighter20": {
        "play2": Module("play2", 37688, 86934, 0x99967D1A),
    },
    "playdays": {
        "playdays": Module("disk 1", 469336, 75814, 0xEE419008),
    },
    "derreeder": {
        "konti": Module("mod.konti", 0, 67036, 0xF4E7672B),
        "spielstand": Module("mod.spielstand", 0, 65982, 0xF86544CA),
        "title": Module("mod.title", 0, 58712, 0xDD3E317C),
        "zeitung": Module("mod.zeitung", 0, 66704, 0xACBFDA50),
        "taufe": Module("mod.taufe", 0, 55674, 0x305B7355),
        "kanal": Module("mod.kanal", 0, 53240, 0x0B41E464),
        "makler": Module("mod.makler", 0, 70476, 0xFF88528D),
        "streik": Module("mod.streik", 0, 55798, 0xCA27F94B),
        "loser": Module("mod.loser", 0, 58330, 0xF13A9FA2),
        "bad": Module("mod.bad", 0, 57474, 0x19649E4B),
        "good": Module("mod.good", 0, 65254, 0x0DB42963),
        "winner": Module("mod.winner", 0, 72678, 0x92083D52),
    },
    "samurai": {
        "oriental": Module("mod.or1", 0, 27024, 0x5898BE15),
        "oriental2": Module("mod.or2", 0, 40704, 0xF118930F),
        "oriental3": Module("mod.or3", 0, 21598, 0x98AD6A87),
    },
    "scifi": {
        "loader2": Module("mod.loader", 0, 51700, 0xC542851D),
    },
    "soccerteammanager": {
        "tunder of fire": Module("mac", 0, 105518, 0xE27FCE46),
    },
    "strikefleet": {
        "jason": Module("strikeiv.prg", 3816, 207550, 0x8ED3512E),
    },
    "supersportchallenge": {
        "ouvert": Module("ouvert.mod", 0, 47068, 0x96C22A22),
        "fin": Module("fin.mod", 0, 53172, 0x6F83448F),
        "course": Module("course.mod", 0, 39030, 0xCC9EB4BE),
        "perche2": Module("perche.mod", 0, 53184, 0xD92AE261),
        "saut2": Module("saut.mod", 0, 39806, 0x832DDF04),
        "lance": Module("lance.mod", 0, 45514, 0xD3B939BC),
        "nage": Module("nage.mod", 0, 54568, 0x297E8E34),
    },
    "supertennischamps": {
        "olinbp": Module("olinbp", 0, 92552, 0xD316ACAA),
    },
    "tabletennissimulation": {
        "flashing-light": Module("intro", 139392, 50428, 0x9D6AB5BF),
    },
    "time": {
        "poc2wind": Module("timemusic", 1766, 47568, 0x887F57CB),
    },
    "warmachine": {
        "players": Module("module.sng", 0, 70006, 0x568A26CD),
    },
    "wargameconstructionset": {
        "vigilante": Module("wcs.motif", 0, 195414, 0x8529944F),
    },
    "worldcupalltimegreats": {
        "wcup": Module("wcup", 67948, 92456, 0x9B60BE9C),
    },
}


def _files(source: Path) -> list[tuple[str, bytes]]:
    """Return all files. Disks of a game may have different ones by the same name."""
    files = []
    for number, disk in enumerate(read_disks(source)):
        try:
            files += [(n.rpartition("/")[2], data) for n, data in adf_tree(disk)]
        except GameError:
            files.append((f"disk {number}", disk))
    return files


def _find(module: Module, files: list[tuple[str, bytes]]) -> bytes | None:
    for name, data in files:
        song = data[module.start : module.start + module.size]
        song = song.ljust(module.size, b"\0")  # Khalaan's last sample is cut short
        if name == module.file and zlib.crc32(song) == module.crc:
            return song
    return None


def read_game(source: Path) -> tuple[str, dict[str, bytes]]:
    """Return which game it is, and its modules by name."""
    files = _files(source)
    for game, modules in GAMES.items():
        songs = {name: _find(module, files) for name, module in modules.items()}
        found = {name: song for name, song in songs.items() if song}
        if len(found) == len(modules):
            return game, found
    raise GameError("not a supported game")


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        game, songs = read_game(source)
    except (GameError, OSError, zipfile.BadZipFile, zlib.error) as e:
        sys.exit(f"{source}: {e}")
    except (IndexError, ValueError) as e:
        sys.exit(f"{source}: not a supported release ({e!r})")
    if len(songs) > 1:
        target.mkdir(parents=True, exist_ok=True)
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
    for name, song in songs.items():
        kind = song[:4].decode().lower() if song.startswith(b"MMD") else "mod"
        path = target / f"{name}.{kind}" if len(songs) > 1 else target
        path.write_bytes(song)
        print(f"{path}: {len(song)} bytes")
    write_info(target, source, game, songs)


if __name__ == "__main__":
    main()
