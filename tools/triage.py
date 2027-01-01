#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# ///
"""Look for music in unpacked games: words, Paula's registers and tables of pitches.

usage: triage.py FOLDER...    (as unpack.py makes them)
"""

import re
import struct
import sys
from pathlib import Path

WORDS = re.compile(
    rb"music|song|tune|melod|theme|\.smus|\.ins|sonix|audio\.device|compos|8SVX|FORM....SMUS",
    re.I | re.S,
)
TEXT = re.compile(rb"[\x20-\x7e]{5,}")
AUDIO = re.compile(rb"\x00\xdf\xf0[\xa0-\xdf]")
SEMITONE = (1.045, 1.075)
TRACKER = {1080: (b"M.K.", b"M!K!", b"FLT4", b"4CHN"), 0: (b"MMD", b"P4", b"AmBk")}


def find_pitches(data: bytes) -> str:
    """Return the longest run of numbers that fall or rise by semitones."""
    words = struct.unpack(f">{len(data) // 2}H", data[: len(data) // 2 * 2])
    best, run = (0, 0), 0
    for i in range(1, len(words)):
        low, high = sorted(words[i - 1 : i + 1])
        run = run + 1 if low > 90 and SEMITONE[0] < high / low < SEMITONE[1] else 0
        best = max(best, (run, i))
    length, last = best
    return f"{length + 1} pitches at {2 * (last - length):#x}" if length >= 10 else ""


def describe(data: bytes) -> list[str]:
    found = [
        f"tracker? {mark.decode()}"
        for at, marks in TRACKER.items()
        for mark in marks
        if data[at : at + len(mark)] == mark
    ]
    if writes := len(AUDIO.findall(data)):
        found.append(f"{writes} sound registers")
    found += filter(None, [find_pitches(data)])
    words = dict.fromkeys(
        m.group().decode()[:45] for m in TEXT.finditer(data) if WORDS.search(m.group())
    )
    return found + (["|".join(words)[:300]] if words else [])


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    for folder in map(Path, sys.argv[1:]):
        print("==", folder.name)
        for path in sorted(folder.iterdir()):
            if path.suffix != ".adf" and (found := describe(path.read_bytes())):
                print(f"  {path.name} ({path.stat().st_size}):", "; ".join(found))


if __name__ == "__main__":
    main()
