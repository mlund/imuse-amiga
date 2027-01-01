#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# ///
"""Unpack a game's disks into a folder.

usage: unpack.py ZIP FOLDER

Files get the number of their disk in front of their name. Whole disks are kept too, as
d0.adf and so on, for what isn't in a file.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from amigadisk import adf_tree, read_disks


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, folder = map(Path, sys.argv[1:])
    folder.mkdir(parents=True)  # a new one: the names come from the disk
    for number, disk in enumerate(read_disks(source)):
        (folder / f"d{number}.adf").write_bytes(disk)
        files = 0
        try:
            for name, data in adf_tree(disk):
                safe = name.replace("/", "+").replace("\0", "")
                (folder / f"{number}_{safe}").write_bytes(data)
                files += 1
        except Exception as e:  # damaged or not AmigaDOS: keep what was readable
            print(f"disk {number}: stopped at {e!r}")
        print(f"disk {number}: {files} files")


if __name__ == "__main__":
    main()
