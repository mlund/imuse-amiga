#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# ///
"""Build the rips again, to see what a change to shared code does to them.

usage: rebuild.py DISKS FOLDER [NAME...]    (names as in rips/; all if none is given)

DISKS has the SPS zips. Each rip is built twice into FOLDER, and compared with the
one in rips/, which stays as it is.
"""

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
RIPS = REPO / "rips"
WORKERS = 4


def find_info(rip: Path) -> Path:
    return rip / "info.json" if rip.is_dir() else Path(f"{rip}.json")


def read_all(rip: Path) -> dict[str, bytes]:
    if rip.is_file():
        return {rip.name: rip.read_bytes()}
    return {
        path.relative_to(rip).as_posix(): path.read_bytes()
        for path in rip.rglob("*")
        if path.is_file() and path.name != "info.json"
    }


def rebuild(rip: Path, disks: Path, folder: Path) -> str:
    made = json.loads(find_info(rip).read_text(encoding="utf-8"))["rip"]
    source, script = disks / made["source"], REPO / "src" / made["script"]
    second = made.get("player", {}).get("second_source")
    extra = [disks / second] if second else []
    builds = []
    for attempt in ("1", "2"):
        target = folder / attempt / rip.name
        target.parent.mkdir(parents=True, exist_ok=True)
        run = subprocess.run(
            [sys.executable, script, source, target, *extra],
            capture_output=True,
            text=True,
            check=False,
        )
        if run.returncode:
            return f"FAILED  {rip.name}: {run.stderr.strip()[-200:]}"
        builds.append(read_all(target))
    if builds[0] != builds[1]:
        return f"DIFFERS EACH TIME  {rip.name}"
    return f"{'same' if builds[0] == read_all(rip) else 'CHANGED'}  {rip.name}"


def main() -> None:
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    disks, folder = map(Path, sys.argv[1:3])
    names = sys.argv[3:] or sorted(p.name for p in RIPS.iterdir())
    rips = [RIPS / name for name in names if find_info(RIPS / name).exists()]
    with ThreadPoolExecutor(WORKERS) as pool:
        for line in pool.map(lambda rip: rebuild(rip, disks, folder), rips):
            print(line)


if __name__ == "__main__":
    main()
