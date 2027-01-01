#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# ///
"""Show bytes in hex and as text.

usage: peek.py FILE OFFSET [LENGTH]    (numbers as in Python, e.g. 0x1a0)
"""

import sys
from pathlib import Path


def main() -> None:
    if len(sys.argv) not in (3, 4):
        sys.exit(__doc__)
    data = Path(sys.argv[1]).read_bytes()
    start = int(sys.argv[2], 0)
    stop = start + (int(sys.argv[3], 0) if len(sys.argv) == 4 else 128)
    for at in range(start, min(stop, len(data)), 32):
        row = data[at : min(at + 32, stop)]
        text = "".join(chr(c) if 32 <= c < 127 else "." for c in row)
        print(f"{at:6x}  {row.hex(' ', 2):80} {text}")


if __name__ == "__main__":
    main()
