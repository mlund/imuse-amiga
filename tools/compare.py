"""Compare what UADE sends to the sound chip with what it should be.

check_steps is for modules made with steps.py, and check_writes for those that run the
game's own code. Both play a song in UADE and return a line with the counts.

Needs numpy, as UADE's logs are large: uv run --with numpy python CHECK.py
"""

import difflib
import subprocess
import sys
import tempfile
from collections.abc import Iterable
from itertools import pairwise
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from steps import Start, Step

TIMER_CLOCK, LOG_CLOCK = 709379, 3546895  # PAL
CHANNELS = 4
VOLUME, PERIOD, LENGTH = 1, 2, 4  # kinds of event in the log
REGISTERS = {
    "volume": (0xA8, VOLUME),
    "period": (0xA6, PERIOD),
    "length": (0xA4, LENGTH),
}
LOOP_DELAY = 0.0012  # seconds at most from a note's own length to its loop's
LOG_HEADER = 16
LOG = np.dtype(
    [
        ("delay", ">u4"),
        ("channel", "u1"),
        ("kind", "u1"),
        ("value", ">u2"),
        ("unused", ">u4"),
    ]
)
WRITE = 1 << 31  # marks a register's change; the rest only count time

Changes = list[tuple[float, int]]  # seconds and value


def play(module: Path, subsong: int, seconds: float) -> tuple[dict, float]:
    """Return the values by channel and kind, and when the song ended."""
    with tempfile.TemporaryDirectory() as folder:
        log = Path(folder, "log")
        command = ["uade123", "-1", "-s", str(subsong), "-t", str(int(seconds) + 20)]
        command += ["-f", "/dev/null", f"--write-audio={log}", str(module)]
        subprocess.run(command, capture_output=True, check=True)
        size = (log.stat().st_size - LOG_HEADER) // LOG.itemsize
        rows = np.fromfile(log, LOG, count=size, offset=LOG_HEADER)
    times = np.cumsum(rows["delay"] & (WRITE - 1), dtype="u8") / LOG_CLOCK
    written = (rows["delay"] & WRITE) != 0
    events = {}
    for channel in range(CHANNELS):
        for kind in (VOLUME, PERIOD, LENGTH):
            rows_used = written & (rows["channel"] == channel) & (rows["kind"] == kind)
            values = rows["value"][rows_used].tolist()
            events[channel, kind] = list(
                zip(times[rows_used].tolist(), values, strict=True)
            )
    return events, float(times[-1])


def check_steps(module: Path, subsong: int, steps: Iterable[Step]) -> str:
    """Compare each note, each later change of pitch and volume, and the end."""
    now, timer, expected = 0.0, 0, [[] for _ in range(CHANNELS)]
    settings = {(c, kind): [] for c in range(CHANNELS) for kind in (VOLUME, PERIOD)}
    places = {
        register + 16 * channel: (channel, kind)
        for register, kind in (REGISTERS["volume"], REGISTERS["period"])
        for channel in range(CHANNELS)
    }
    for step in steps:
        now += step.wait * (timer + 1) / TIMER_CLOCK
        timer = step.timer or timer
        for channel, note in step.starts.items():
            expected[channel].append((now, note))
            settings[channel, VOLUME].append((now, note.volume))
            settings[channel, PERIOD].append((now, note.period))
        for register, value in step.writes:
            if register in places:
                settings[places[register]].append((now, value))
    events, end = play(module, subsong, now)
    wrong = notes = 0
    offsets = []
    for channel, wanted in enumerate(expected):
        lengths = events[channel, LENGTH]
        heard = [
            (a[0], a[1], b[1])
            for a, b in pairwise([*lengths, (float("inf"), 0)])
            if b[0] - a[0] < LOOP_DELAY
        ]
        if len(heard) == len(wanted) + 1:
            del heard[0]  # silence, before the song
        notes += len(wanted)
        wrong += abs(len(heard) - len(wanted))
        for (at, *both), (time, note) in zip(heard, wanted, strict=False):
            wrong += (*both, _latest(events[channel, PERIOD], at)) != _sizes(note)
            offsets.append(at - time)
    changes = wrong_changes = 0
    for place, values in settings.items():
        if wanted := _changes(values):
            changes += len(wanted)
            wrong_changes += _count_wrong(wanted, _changes(events[place]))
    return (
        f"subsong {subsong}: {notes} notes, {wrong} wrong; "
        f"{changes} changes of volume and pitch, {wrong_changes} wrong; "
        f"{_spread(offsets):.1f} ms off at most; "
        f"ends at {end:.2f} s, should be {now:.2f}"
    )


def _sizes(note: Start) -> tuple[int, int, int]:
    return note.length & 0xFFFF, note.loop_length & 0xFFFF, note.period


def _latest(changes: Changes, time: float) -> int | None:
    return next((v for at, v in reversed(changes) if at <= time + 0.0001), None)


def check_writes(
    module: Path,
    subsong: int,
    writes: Iterable[tuple[int, int, int]],
    rate: float,
    ticks: int,
) -> str:
    """Compare each change of volume, pitch and length with those from Machine.writes.

    rate is in ticks a second, and ticks is how long the song is.
    """
    writes = [write for write in writes if write[0] <= ticks]
    events, end = play(module, subsong, ticks / rate)
    total = wrong = 0
    offsets, unused = [], []
    for channel in range(CHANNELS):
        for name, (register, kind) in REGISTERS.items():
            at = register + 16 * channel
            wanted = _changes((t / rate, v) for t, r, v in writes if r == at)
            heard = _changes(events[channel, kind])
            if not wanted:
                unused.append(f"{channel} {name}")
                continue
            total += len(wanted)
            wrong += _count_wrong(wanted, heard)
            if name == "period":
                offsets += [b[0] - a[0] for a, b in zip(wanted, heard, strict=False)]
    note = f"; the game never sets {', '.join(unused)}" if unused else ""
    return (
        f"subsong {subsong}: {total} changes, {wrong} wrong, "
        f"{_spread(offsets):.1f} ms off at most; "
        f"ends at {end:.2f} s, should be {ticks / rate:.2f}{note}"
    )


def _count_wrong(wanted: Changes, heard: Changes) -> int:
    """Compare the values, and drop from heard what comes before and after the song."""
    while heard and heard[0][1] != wanted[0][1]:
        del heard[0]
    if len(heard) > len(wanted):
        del heard[-1]  # the silence at the end
    values = [[value for _, value in changes] for changes in (wanted, heard)]
    if values[0] == values[1]:
        return 0
    matcher = difflib.SequenceMatcher(None, *values, autojunk=False)
    return sum(
        max(b - a, d - c)
        for kind, a, b, c, d in matcher.get_opcodes()
        if kind != "equal"
    )


def _changes(values: Iterable[tuple[float, int]]) -> Changes:
    changes: Changes = []
    for at, value in values:
        if not changes or changes[-1][1] != value:
            changes.append((at, value))
    return changes


def _spread(offsets: list[float]) -> float:
    return 1000 * (max(offsets) - min(offsets)) if offsets else 0.0
