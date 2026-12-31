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
"""Describe a finished rip in a JSON file, as the music formats have no room for it."""

import json
import sys
from collections.abc import Iterable
from pathlib import Path

GAMES = Path(__file__).with_name("games.json")


def write_info(
    target: Path, source: Path, game: str, songs: Iterable[str], **player: object
) -> None:
    """Write what is known about a game next to its music, in a file or folder.

    The rest says where the player is in the game's program. It comes from the script
    itself, so that it holds for the release at hand.
    """
    info = json.loads(GAMES.read_text(encoding="utf-8"))[game]
    info["songs"] = list(songs)
    rip = info.pop("rip")
    info["rip"] = {"script": Path(sys.argv[0]).name, "source": source.name, **rip}
    if player:
        info["rip"]["player"] = {name: _in_hex(at) for name, at in player.items()}
    path = target / "info.json" if target.is_dir() else Path(f"{target}.json")
    path.write_text(
        json.dumps(info, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def _in_hex(place: object) -> object:
    """Write addresses as people do; a range includes its last byte."""
    if isinstance(place, int):
        return f"{place:#x}"
    if isinstance(place, range):
        return f"{place.start:#x}-{place.stop - 1:#x}"
    if isinstance(place, (list, tuple)):
        return [_in_hex(part) for part in place]
    return place
