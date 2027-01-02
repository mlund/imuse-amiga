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
    # If they lie apart: start and size, or the name of a file and size
    samples: tuple[tuple[int | str, int], ...] = ()


MED_TAG, OTHER_TAG = b"MMD0", b"RLSM"  # Vikings has a name of its own for it

GAMES = {
    "advancedfruitmachinesimulator": {
        "fruitmach": Module("fruity", 327368, 28944, 0xF1FC27F7),
        "fruitdits": Module("fruity", 332728, 33976, 0x43CE93DD),
    },
    "amigaspielesammlungband1": {
        "jumbo.space.ende": Module("menu", 37636, 168436, 0x0A7765EA),
        "jumbo.mega-roll": Module("rc", 37546, 97224, 0x655FB534),
    },
    "beambender": {
        "introduction": Module("music_y", 0, 58820, 0xA1F722AE),
        "midnightgroove": Module("music_a", 0, 35016, 0xBF7D0E36),
        "bunnys riddm": Module("music_b", 0, 36130, 0x6BC7D97E),
        "in a blue funk": Module("music_c", 0, 34798, 0x12D91B0A),
        "et cetera (new)": Module("music_d", 0, 32960, 0x7ECED0A4),
        "original sound": Module("music_e", 0, 32902, 0x3F7D1EC2),
        "creepy noise": Module("music_f", 0, 33196, 0x850786B2),
        "trump n dump": Module("music_g", 0, 34354, 0x8EA61F3B),
        "bunnys latest": Module("music_h", 0, 34584, 0x17168B65),
        "freaks": Module("music_i", 0, 26818, 0xC3AB922E),
        "the spirit of it": Module("music_j", 0, 29974, 0xD90FE7F7),
        "hiscore": Module("music_x", 0, 18608, 0x9FAB2935),
        "the end": Module("music_w", 0, 38456, 0x86AB79FE),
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
    "espionage": {
        "the game to play": Module(
            "the game to play",
            0,
            106240,
            0xEAFEE79C,
            (
                ("bassdrum2", 3000),
                ("popsnare2", 4000),
                ("hihat2", 2000),
                ("electom", 3000),
                ("claps1", 2300),
                ("funkbass", 5300),
                ("jetes", 9600),
                ("blast", 9900),
                ("panflute", 9900),
                ("heavysynth", 9800),
                ("licks", 6200),
                ("marimba", 8000),
                ("nice", 6600),
                ("metalkeys", 9400),
                ("organ", 6400),
            ),
        ),
    },
    "evilgarden": {
        "title": Module(
            "title",
            0,
            110946,
            0xAEDB187C,
            (
                ("hooman", 6500),
                ("hihat1", 1400),
                ("bassdrum4", 3500),
                ("deepbass", 8200),
                ("snare5", 4000),
                ("koto", 7100),
                ("leader", 3400),
                ("nightmare", 9900),
                ("electom", 3000),
                ("outlaw", 8400),
                ("mechanic1", 7500),
                ("demonpresent2", 8474),
                ("evilgarden1", 9042),
                ("evilgarden2", 8800),
                ("demonpresent1", 8842),
            ),
        ),
        "winner": Module(
            "winner",
            0,
            65636,
            0x6DA5275F,
            (
                ("bassdrum4", 3500),
                ("shaker", 2300),
                ("snare5", 4000),
                ("hihat1", 1400),
                ("monsterbass", 9000),
                ("nightmare", 9900),
                ("touch", 9200),
                ("electom", 3000),
                ("outlaw", 8400),
            ),
        ),
        "game": Module(
            "game",
            0,
            64612,
            0x474817D6,
            (
                ("bassdrum4", 3500),
                ("shaker", 2300),
                ("snare5", 4000),
                ("hihat1", 1400),
                ("monsterbass", 9000),
                ("nightmare", 9900),
                ("touch", 9200),
                ("electom", 3000),
                ("outlaw", 8400),
            ),
        ),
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
    "gravity": {
        "riemann": Module(
            "disk 0",
            0x16A00,
            82734,
            0x6B9565D3,
            (
                (0x1CA00, 8800),
                (0x1EE00, 9900),
                (0x21600, 9900),
                (0x23E00, 9400),
                (0x26400, 3500),
                (0x27200, 8402),
                (0x29400, 3400),
                (0x2A200, 2000),
                (0x2AA00, 3500),
                (0x1B600, 4900),
            ),
        ),
    },
    "heartofthedragon": {
        "approach": Module("strack1", 0, 79750, 0x4ACBF2C2),
    },
    "highseastrader": {
        "hst": Module("mod.hst", 0, 65962, 0x2E26D78A),
        "intro": Module("mod.intro", 0, 79026, 0x48406B3F),
    },
    "humansiii": {
        "high": Module("mod.high", 0, 197856, 0xE54636B2),
        "evo": Module("mod.evo", 0, 32796, 0x837228A6),
        "moon": Module("moonmusic.crm", 0, 41772, 0x0FF8CA1D),
        "egypt": Module("egyptmusic.crm", 0, 40198, 0xD5A928D3),
        "japan": Module("japanmusic.crm", 0, 30686, 0x86DCF3F2),
        "china": Module("chinamusic.crm", 0, 38110, 0x81F44391),
        "viking": Module("vikingmusic.crm", 0, 34340, 0x698220F5),
        "camelot": Module("camelotmusic.crm", 0, 59792, 0x6D81EDAF),
        "forest": Module("forestmusic.crm", 0, 33290, 0xEC073B44),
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
    "lordsofdoom": {
        "intro": Module("intro", 0x550A, 121672, 0xD8373A48),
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
    "sophelie": {
        "sophelie": Module("disk 0", 0x22000, 158426, 0x079C0A5B),
        "sophelie 2bis": Module("disk 0", 0x71200, 43732, 0xBD15F5C5),
        "vent": Module("disk 0", 0x57000, 73674, 0x46E7BB33),
        "essai": Module("disk 0", 0x8A800, 33880, 0x5F1C3137),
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
    "worldrugby": {"cricket": Module("disk 0", 0x96000, 99292, 0x3E476295)},
    "vikings": {
        "vm": Module("vm", 0, 102154, 0x5E8066F2),
    },
    "soldier2000": {
        "s2000": Module("disk 0", 751616, 96168, 0x697417A1),
    },
}


def _files(source: Path) -> list[tuple[str, bytes]]:
    """Return all files. Disks of a game may have different ones by the same name."""
    files = []
    for number, disk in enumerate(read_disks(source)):
        try:
            tree = [(n.rpartition("/")[2], data) for n, data in adf_tree(disk)]
        except GameError:
            tree = []
        files += tree or [(f"disk {number}", disk)]
    return files


def _find(module: Module, files: list[tuple[str, bytes]]) -> bytes | None:
    by_name = dict(files)
    for name, data in files:
        if name != module.file:
            continue
        end = module.start + module.size
        if module.samples:
            end -= sum(size for _, size in module.samples)
        song = data[module.start : end]
        for at, size in module.samples:
            source = data[at:] if isinstance(at, int) else by_name.get(at, b"")
            song += source[:size]
        song = song.ljust(module.size, b"\0")  # Khalaan's last sample is cut short
        if zlib.crc32(song) == module.crc:
            return MED_TAG + song[4:] if song.startswith(OTHER_TAG) else song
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


def _kind(game: str, song: bytes) -> str:
    """Return the ending that players expect in the name."""
    if song.startswith(b"MMD"):
        return song[:4].decode().lower()
    if song[8:12] == b"EMOD":
        return "emod"
    if song.startswith(b"OKTASONG"):
        return "okt"
    return "p60a" if game == "humansiii" else "mod"  # The Player 6.0A, for Humans III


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
        kind = _kind(game, song)
        path = target / f"{name}.{kind}" if len(songs) > 1 else target
        path.write_bytes(song)
        print(f"{path}: {len(song)} bytes")
    write_info(target, source, game, songs)


if __name__ == "__main__":
    main()
