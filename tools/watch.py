"""Play a disk in an emulator, and record what the game has the sound chip do.

usage: watch.py DISK KICKSTART OUT [--for SECONDS] [--aga] [INPUT@SECOND ...]

Helps when a disk has tracks of its own, or its music can't be found: the game loads
and unpacks it for us. DISK is an IPF or ADF, or a zip with them. An INPUT is fire,
click, a key such as space or f1, or disk2 to change the disk. OUT is a folder, which
gets:

    sound.csv            sound chip writes: time, register, value, code address
    chip.bin, slow.bin   the memory at the end, from address 0 and 0xC00000
    fast.bin             instead of slow.bin with --aga, from address 0x200000
    screen.png           the picture at the end

With --aga the machine is an A1200, which needs a Kickstart of version 3.

Needs Copperline, https://github.com/CopperlineHQ/Copperline, on the path or named by
the variable COPPERLINE. Every run is the same, so the memory can come from another.
"""

import argparse
import csv
import os
import re
import shutil
import subprocess
import sys
import zipfile
from collections import Counter
from pathlib import Path

MEMORY = {"chip.bin": (0, 0x80000), "slow.bin": (0xC00000, 0x80000)}
AGA_MEMORY = {"chip.bin": (0, 0x200000), "fast.bin": (0x200000, 0x400000)}
SOUND = "DFF0A0:64:write,DFF096:2:write"
WRITE = re.compile(
    r"DBG MMIO write \$DFF([0-9A-F]{3})\.(\w) = \$([0-9A-F]+) "
    r"\(pc \$([0-9A-F]+),.*t=([0-9.]+)"
)
NOTE_PERIODS = 8  # as many on one channel are a tune, or an engine; fewer a recording


def _inputs(wanted: list[str], disks: list[Path]) -> list[str]:
    flags = []
    for entry in wanted:
        what, _, second = entry.partition("@")
        if what == "fire":
            flags += ["--joy-after", second, "red", "200"]
        elif what == "click":
            flags += ["--click-after", second, "left", "200"]
        elif what.startswith("disk"):
            disk = disks[int(what[4:]) - 1]
            flags += ["--insert-disk-after", second, "df0", str(disk)]
        else:
            flags += ["--press-after", second, what]
    return flags


def _disks(source: Path, folder: Path) -> list[Path]:
    if source.suffix.lower() != ".zip":
        return [source]
    disks = []
    with zipfile.ZipFile(source) as z:
        names = [n for n in z.namelist() if n.lower().endswith((".ipf", ".adf"))]
        for number, name in enumerate(sorted(names)):
            disks.append(folder / f"disk{number}{Path(name).suffix.lower()}")
            disks[-1].write_bytes(z.read(name))
    return disks


def run(options: argparse.Namespace) -> list[tuple[float, int, int, int]]:
    """Return the writes to the sound chip: time, register, value and code address."""
    program = os.environ.get("COPPERLINE") or shutil.which("copperline")
    if not program:
        sys.exit("Copperline not found: set COPPERLINE")
    out, seconds = options.out.resolve(), str(options.seconds)
    model = ["A1200", "--fast", "4M"] if options.aga else ["A500"]
    command = [program, "--factory", "--model", *model, "--noaudio"]
    disks = _disks(options.disk.resolve(), out)
    command += [options.kickstart.resolve(), *disks, *_inputs(options.inputs, disks)]
    watches = [{"MMIO": SOUND, "MAXHITS": "10000000"}]
    for name, (start, size) in (AGA_MEMORY if options.aga else MEMORY).items():
        dump = f"{start:X}:{size:X}:{out / name}"
        watches.append({"RAMDUMP": dump, "AFTER": str(options.seconds - 0.1)})
    runs = []
    for number, watch in enumerate(watches):
        env = os.environ | {"RUST_LOG": "info"}
        env |= {f"COPPERLINE_DBG_{name}": value for name, value in watch.items()}
        picture = out / ("screen.png" if not number else f"unused{number}.png")
        with (out / f"log{number}.txt").open("wb") as log:
            runs.append(
                subprocess.Popen(
                    [*command, "--screenshot-after", seconds, picture],
                    env=env,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )
            )
    codes = [process.wait() for process in runs]
    if any(codes):
        sys.exit(f"Copperline failed, see {out / 'log0.txt'}")
    for number in range(1, len(runs)):
        (out / f"unused{number}.png").unlink(missing_ok=True)
    log = (out / "log0.txt").read_text(errors="replace")
    return [
        (float(time), int(register, 16), int(value, 16), int(pc, 16))
        for register, _, value, pc, time in WRITE.findall(log)
    ]


def describe(writes: list[tuple[float, int, int, int]]) -> None:
    if not writes:
        print("no sound")
        return
    print(f"{len(writes)} writes, from {writes[0][0]:.1f} s")
    for channel in range(4):
        mine = [w for w in writes if 0xA0 + 16 * channel <= w[1] < 0xB0 + 16 * channel]
        periods = Counter(value for _, r, value, _ in mine if r & 15 == 6)
        lengths = {value for _, r, value, _ in mine if r & 15 == 4}
        if periods:
            kind = "notes" if len(periods) >= NOTE_PERIODS else "few pitches"
            first = next(time for time, r, *_ in mine if r & 15 == 6)
            print(
                f"channel {channel}: {kind}, {len(periods)} pitches in "
                f"{periods.total()} writes from {first:.1f} s, {len(lengths)} lengths"
            )
    places = Counter(pc & ~0xFF for *_, pc in writes)
    print("code at", ", ".join(f"{at:#x} ({n})" for at, n in places.most_common(6)))


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("disk", type=Path)
    parser.add_argument("kickstart", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("inputs", nargs="*", metavar="INPUT@SECOND")
    parser.add_argument("--for", dest="seconds", type=float, default=60)
    parser.add_argument("--aga", action="store_true")
    options = parser.parse_intermixed_args()
    options.out.mkdir(parents=True, exist_ok=True)
    writes = run(options)
    with (options.out / "sound.csv").open("w", newline="") as f:
        table = csv.writer(f)
        table.writerow(["time", "register", "value", "code"])
        table.writerows((t, f"{r:#x}", v, f"{pc:#x}") for t, r, v, pc in writes)
    describe(writes)


if __name__ == "__main__":
    main()
