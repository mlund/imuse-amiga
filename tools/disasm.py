#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["capstone"]
# ///
"""Disassemble parts of a program.

usage: uv run tools/disasm.py FILE START-STOP...    (hex, e.g. 1a0-2f0)

A program is laid out from address 0 first, as load_executable does for the scripts.
Send long parts to a file: data comes out as nonsense, and there is a lot of it.
"""

import struct
import sys
from pathlib import Path

from capstone import CS_ARCH_M68K, CS_MODE_BIG_ENDIAN, CS_MODE_M68K_000, Cs

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from amigahunk import load_executable

HUNK_HEADER = b"\0\0\x03\xf3"
PER_LINE = 4


def disassemble(data: bytes, start: int, stop: int) -> list[str]:
    decoder = Cs(CS_ARCH_M68K, CS_MODE_BIG_ENDIAN | CS_MODE_M68K_000)
    lines, at = [], start
    while at < stop:
        for i in decoder.disasm(data[at:stop], at):
            lines.append(f"{i.address:x} {i.mnemonic} {i.op_str}")
            at = i.address + i.size
        if at < stop - 1:  # not an instruction
            lines.append(f"{at:x} ?{struct.unpack_from('>H', data, at)[0]:04x}")
        at += 2
    return lines


def main() -> None:
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    data = Path(sys.argv[1]).read_bytes()
    if data.startswith(HUNK_HEADER):
        data = bytes(load_executable(data, 0)[0])
    for part in sys.argv[2:]:
        lines = disassemble(data, *(int(x, 16) for x in part.split("-")))
        for i in range(0, len(lines), PER_LINE):
            print(" | ".join(lines[i : i + PER_LINE]))
        print()


if __name__ == "__main__":
    main()
