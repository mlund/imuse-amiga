#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# ///
"""Put what an agent wrote about its games into the shared files.

usage: merge.py LISTS HANDOFF...

LISTS is the folder with the missing list. Back it up first. A handoff is a JSON file:

    games           entries for src/games.json, by key
    readme_rows     rows for the table in README.md
    readme_section  a section for each game or family
    missing         for each game: title (as listed), songs, composer, source, format
"""

import csv
import io
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
GAMES, README = REPO / "src" / "games.json", REPO / "README.md"
NEXT_SECTION = "### Sound Images: Aliex"  # new sections go before this one
STATUS, EVIDENCE, COMPOSER, SOURCE, FORMAT = 1, 4, 5, 6, 9  # columns of the long list


def add_games(text: str, games: dict[str, dict]) -> str:
    """Add to the end as text, so that the rest stays as it is."""
    if known := games.keys() & json.loads(text).keys():
        raise ValueError(f"already in games.json: {', '.join(known)}")
    body = text.rstrip().removesuffix("}").rstrip()
    for key, game in games.items():
        entry = json.dumps(game, indent=2, ensure_ascii=False).replace("\n", "\n  ")
        body += f",\n  {json.dumps(key)}: {entry}"
    json.loads(body + "}")
    return body + "\n}\n"


def add_to_readme(text: str, rows: list[str], section: str) -> str:
    if text.count(NEXT_SECTION) != 1:
        raise ValueError(f"no single section {NEXT_SECTION}")
    lines = text.split("\n")
    for row in rows:
        table = [i for i, x in enumerate(lines) if x.startswith("| ") and "`mk" in x]
        later = (i for i in table if _title(lines[i]) > _title(row))
        lines.insert(next(later, table[-1] + 1), row)
    text = "\n".join(lines)
    if not section:  # the game joins another's
        return text
    return text.replace(NEXT_SECTION, f"{section.strip()}\n\n{NEXT_SECTION}")


def _title(row: str) -> str:
    return row.split("|")[1].strip().lower()


def update_lists(texts: dict[str, str], game: dict) -> None:
    """Move a game from the missing ones to those done."""
    title = game["title"]
    for name in ("missing_candidates.csv", "missing_candidates.md"):
        lines, at = _find(texts[name], title, name)
        del lines[at]
        texts[name] = "".join(lines)
    lines, at = _find(texts["all_disk_titles.csv"], title, "all_disk_titles.csv")
    row = next(csv.reader([lines[at]]))
    row[STATUS], row[EVIDENCE] = "done by us", f"ripped; {game['songs']} songs"
    row[COMPOSER], row[SOURCE] = game["composer"], game["source"]
    row[FORMAT] = game["format"]
    ending = lines[at][len(lines[at].rstrip("\r\n")) :]
    line = io.StringIO()
    csv.writer(line, lineterminator=ending).writerow(row)
    lines[at] = line.getvalue()
    texts["all_disk_titles.csv"] = "".join(lines)


def _find(text: str, title: str, name: str) -> tuple[list[str], int]:
    lines = text.splitlines(keepends=True)
    if name.endswith(".md"):
        found = [i for i, x in enumerate(lines) if x.startswith(f"|{title}|")]
    else:
        found = [
            i for i, x in enumerate(lines) if next(csv.reader([x]), [""])[0] == title
        ]
    if len(found) != 1:
        raise ValueError(f"{title} is {len(found)} times in {name}")
    return lines, found[0]


def main() -> None:
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    lists = Path(sys.argv[1])
    names = ("missing_candidates.csv", "missing_candidates.md", "all_disk_titles.csv")
    texts = {n: (lists / n).read_bytes().decode("utf-8") for n in names}
    games, readme = (p.read_text(encoding="utf-8") for p in (GAMES, README))
    for handoff in sys.argv[2:]:
        new = json.loads(Path(handoff).read_text(encoding="utf-8"))
        games = add_games(games, new["games"])
        readme = add_to_readme(readme, new["readme_rows"], new["readme_section"])
        for game in new["missing"]:
            update_lists(texts, game)
    # Nothing is written unless all of it fits
    GAMES.write_text(games, encoding="utf-8")
    README.write_text(readme, encoding="utf-8")
    for name, text in texts.items():
        (lists / name).write_bytes(text.encode("utf-8"))


if __name__ == "__main__":
    main()
