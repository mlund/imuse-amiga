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
"""Build a DeliTracker/UADE custom module from a LucasArts iMUSE game for the Amiga.

usage: mkcust.py SOURCE OUTFILE    (Python 3.10 or newer, standard library only)

SOURCE is the SPS zip or a folder of its 11 .ipf disk images, or a folder of
the game's own files. Supported are

- Monkey Island 2: LeChuck's Revenge, English (SPS 0020)
- Indiana Jones and the Fate of Atlantis, English 1.06 (SPS 0851) and French
  (SPS 1639)

as the replayer's addresses differ in other releases.

The replayer is LucasArts' own iMUSE code, lifted from the game, so playback
matches it. The licence above covers this script, not the module it builds:
the music and replayer remain LucasArts'.
"""

import hashlib
import struct
import sys
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

# Say so here, before older versions trip over the type hints below.
if sys.version_info < (3, 10):
    sys.exit("mkcust.py needs Python 3.10 or newer")


class GameError(Exception):
    """The source is damaged, incomplete or not a supported release."""


def u32(data: bytes, offset: int) -> int:
    return struct.unpack_from(">I", data, offset)[0]


# --- Releases: all that differs between the supported games -------------------


@dataclass(frozen=True)
class EngineLayout:
    """Where the replayer sits, with the executable's hunks laid out from 0x10000."""

    start: int
    end: int
    # C functions with their arguments on the stack, except in_tick: a word that
    # is non-zero while a tick runs.
    init: int  # (config.l): -1 on failure
    shutdown: int  # ()
    start_sound: int  # (sound.w)
    stop_all: int  # ()
    is_playing: int  # (sound.w): 0 if not
    find_player: int  # (sound.w): 0 or its slot, player first
    jump: int  # (player.l, track.w, beat.w, tick.w)
    load_program: int  # (program.w)
    tick_sequencer: int  # ()
    tick_paula: int  # ()
    in_tick: int
    # Pointers to the functions that size and load an instrument.
    size_hook: int
    load_hook: int
    open_timer: int
    start_timer: int
    execbase_copy: int
    execbase_reads: tuple[int, int]
    instrument_buffer: int  # bytes


@dataclass(frozen=True)
class Release:
    files: str  # what the program and its data files are called
    exe_sha256: str
    title: str
    year: int
    # Credited as in the game; players show only this one field, so all go in it.
    author: str
    title_sound: int
    engine: EngineLayout


RELEASES = [
    Release(
        files="monkey2",
        exe_sha256="a931d5d238bd0fc93fd427d069911814e6e5d8475e05ad710aa9f269f720448e",
        title="Monkey Island 2: LeChuck's Revenge",
        year=1992,
        author="Michael Z. Land, Peter McConnell & Clint Bajakian; "
        "arr. J. Anthony White & Robin Goldstein. (C) 1991-92 LucasArts",
        title_sound=154,
        engine=EngineLayout(
            start=0x2C85A,
            end=0x36324,
            init=0x2D022,
            shutdown=0x2D0FA,
            start_sound=0x2DCB4,
            stop_all=0x2DD46,
            is_playing=0x2E0F6,
            find_player=0x2DC70,
            jump=0x2E3E2,
            load_program=0x31B16,
            tick_sequencer=0x2D3F6,
            tick_paula=0x311FE,
            in_tick=0x362A4,
            size_hook=0x34E84,
            load_hook=0x34E88,
            open_timer=0x31ED8,
            start_timer=0x31FB2,
            execbase_copy=0x3810C,
            execbase_reads=(0x32FD2, 0x32FEA),
            instrument_buffer=100000,
        ),
    ),
    Release(
        files="atlantis",
        exe_sha256="e028ed5007fe424228d38acce78f12ef4e3447a58d8ea593ce50cbc9f0176faf",
        title="Indiana Jones and the Fate of Atlantis",
        year=1992,
        author="Clint Bajakian, Peter McConnell & Michael Z. Land; "
        "Indiana Jones theme by John Williams; "
        "Amiga conversion by Robin Goldstein. (C) 1992 LucasArts",
        title_sound=21,
        engine=EngineLayout(
            start=0x2CCB6,
            end=0x36880,
            init=0x2D47E,
            shutdown=0x2D556,
            start_sound=0x2E110,
            stop_all=0x2E1A2,
            is_playing=0x2E552,
            find_player=0x2E0CC,
            jump=0x2E83E,
            load_program=0x31FF2,
            tick_sequencer=0x2D852,
            tick_paula=0x3165A,
            in_tick=0x36800,
            size_hook=0x353E0,
            load_hook=0x353E4,
            open_timer=0x32434,
            start_timer=0x3250E,
            execbase_copy=0x3878C,
            execbase_reads=(0x3352E, 0x33546),
            instrument_buffer=120000,
        ),
    ),
]

# --- Game files: hides zip, IPF, AmigaDOS sectors and the OFS filesystem ------

DISKS = range(1, 12)
SECTORS = 1760
IPF_SYNC, IPF_DATA = 1, 2
OFS_FILE = 0xFFFFFFFD
# Tables for bytes.translate, as merging bits one by one is slow for 11 disks.
# Reading a byte's binary digits in base 4 leaves a gap after every bit.
_SPREAD = [int(f"{b:b}", 4) for b in range(256)]
_SPREAD_HIGH = bytes(s >> 8 for s in _SPREAD)
_SPREAD_LOW = bytes(s & 0xFF for s in _SPREAD)


@dataclass(frozen=True)
class Game:
    release: Release
    program: bytes
    index: bytes
    disks: list[bytes]  # game data, disk 1 first
    banks: list[bytes]  # instruments, disk 1 first


def read_game(source: Path) -> Game:
    """Recognise and read a game, or raise GameError."""
    files = _read_files(source)
    releases = [release for release in RELEASES if release.files in files]
    if not releases:
        raise GameError("no supported game found")
    if len(releases) > 1:
        raise GameError("more than one game found")
    release = releases[0]
    if missing := [name for name in _file_names(release) if name not in files]:
        raise GameError(f"missing or damaged: {', '.join(missing)}")
    program, index, *rest = (files[name] for name in _file_names(release))
    if hashlib.sha256(program).hexdigest() != release.exe_sha256:
        raise GameError(f"not a supported release of {release.title}")
    return Game(release, program, index, rest[: len(DISKS)], rest[len(DISKS) :])


def _read_files(source: Path) -> dict[str, bytes]:
    """Return the games' files by lower-case name, unpacking any disk images."""
    if source.is_dir():
        files = {f.name.lower(): f.read_bytes() for f in source.iterdir() if _wanted(f)}
    elif zipfile.is_zipfile(source):
        try:
            with zipfile.ZipFile(source) as z:
                files = {n.lower(): z.read(n) for n in z.namelist() if _wanted(Path(n))}
        # RuntimeError covers encrypted files and unknown compression.
        except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError) as e:
            raise GameError(f"unreadable zip file: {e}") from e
    else:
        raise GameError("neither a folder nor a zip file")
    if not any(release.files in files for release in RELEASES):
        for name in [name for name in files if name.endswith(".ipf")]:
            try:
                for file, data in _adf_files(_ipf_to_adf(files[name])):
                    # Both games call their banks the same, so a mix would build.
                    if _wanted(Path(file)) and files.setdefault(file, data) != data:
                        raise GameError(f"{file} differs from another disk's")
            except (IndexError, KeyError, struct.error) as e:
                raise GameError(f"{name}: malformed disk image") from e
            except GameError as e:
                raise GameError(f"{name}: {e}") from e
    return files


def _file_names(release: Release) -> list[str]:
    """Return the program, index, data disks and instrument banks, in that order."""
    disks = [f"{release.files}.{i:03d}" for i in DISKS]
    banks = [f"amiga{i}.ims" for i in DISKS]
    return [release.files, f"{release.files}.000", *disks, *banks]


def _wanted(path: Path) -> bool:
    if path.name.startswith("._"):  # macOS metadata, named after the real file
        return False
    known = {name for release in RELEASES for name in _file_names(release)}
    return path.suffix.lower() == ".ipf" or path.name.lower() in known


def _ipf_records(ipf: bytes) -> Iterator[tuple[bytes, bytes, bytes]]:
    """Yield (tag, body, payload), or raise GameError on a bad CRC."""
    p = 0
    while p < len(ipf):
        tag, size, crc = struct.unpack_from(">4sII", ipf, p)
        record = ipf[p : p + size]
        if size < 12 or zlib.crc32(record[:8] + bytes(4) + record[12:]) != crc:
            raise GameError("damaged IPF record")
        p += size
        body, payload = record[12:], b""
        if tag == b"DATA":
            payload = ipf[p : p + u32(body, 0)]
            if zlib.crc32(payload) != u32(body, 8):
                raise GameError("damaged IPF data")
            p += len(payload)
        yield tag, body, payload


def _ipf_to_adf(ipf: bytes) -> bytes:
    """Decode a disk of standard AmigaDOS tracks."""
    tracks, payloads = [], {}
    for tag, body, payload in _ipf_records(ipf):
        if tag == b"IMGE":
            tracks.append((u32(body, 0) * 2 + u32(body, 4), u32(body, 40), body[52:56]))
        elif tag == b"DATA":
            payloads[body[12:16]] = payload
    sectors = {}
    for track, blocks, key in tracks:
        for block in range(blocks):
            raw = _ipf_block(payloads[key], block)
            if len(raw) < 540:
                continue
            mark, on_track, number, _ = _join_odd_even(raw[:4])
            sector = raw[28:540]
            if (
                (mark, on_track) == (0xFF, track)
                and number < 11
                and _checksum_ok(raw[20:24], raw[:20])
                and _checksum_ok(raw[24:28], sector)
            ):
                sectors[track * 11 + number] = _join_odd_even(sector)
    if len(sectors) != SECTORS:
        raise GameError(f"{SECTORS - len(sectors)} unreadable sectors")
    return b"".join(sectors[i] for i in range(SECTORS))


def _ipf_block(payload: bytes, block: int) -> bytes:
    """Return what follows a block's sync, as it was before MFM encoding."""
    p, out = u32(payload, block * 32 + 28), b""
    while kind := payload[p]:
        start = p + 1 + (kind >> 5)
        end = start + int.from_bytes(payload[p + 1 : start], "big")
        if kind & 31 == IPF_SYNC:
            out = b""  # headers and data count from the last sync
        elif kind & 31 == IPF_DATA:
            out += payload[start:end]
        p = end
    return out


def _join_odd_even(data: bytes) -> bytes:
    """Undo AmigaDOS's split of a block into its odd bits, then its even bits."""
    spread = bytearray(2 * len(data))
    spread[::2] = data.translate(_SPREAD_HIGH)
    spread[1::2] = data.translate(_SPREAD_LOW)
    odd, even = spread[: len(data)], spread[len(data) :]
    joined = int.from_bytes(odd, "big") << 1 | int.from_bytes(even, "big")
    return joined.to_bytes(len(data), "big")


def _checksum_ok(stored: bytes, data: bytes) -> bool:
    # Before MFM encoding the checksum is a 16-bit XOR, kept in its even half.
    xor = 0
    for (word,) in struct.iter_unpack(">H", data):
        xor ^= word
    return stored == struct.pack(">HH", 0, xor)


def _adf_files(adf: bytes) -> Iterator[tuple[str, bytes]]:
    """Yield (lower-case name, contents) of the files in an OFS root directory.

    Damaged files are left out: some disks carry a broken saved game.
    """

    def chain(n: int, link: int) -> Iterator[bytes]:
        # End early at a bad or circular link; the file's size then gives it away.
        seen = set()
        while 0 < n < SECTORS and n not in seen:
            seen.add(n)
            block = adf[n * 512 : n * 512 + 512]
            yield block
            n = u32(block, link)

    if adf[:4] != b"DOS\0":
        raise GameError("not an OFS disk")
    for slot in range(72):
        first = u32(adf, SECTORS // 2 * 512 + 24 + slot * 4)
        for header in chain(first, 496):
            if u32(header, 508) == OFS_FILE:
                parts = chain(u32(header, 16), 16)
                data = b"".join(part[24 : 24 + u32(part, 12)] for part in parts)
                if len(data) == u32(header, 324):
                    name = header[433 : 433 + header[432]].decode("latin1").lower()
                    yield name, data


# --- Soundtrack: hides SCUMM resources, iMUSE MIDI and the instrument banks ---

MIN_SONG_BYTES = 400  # smaller resources are sound effects
MIN_VARIATION_NOTES = 10  # some tracks are empty or a few stray notes
# Which of these a game uses says nothing about the music inside.
SONG_TAGS = (b"AMI ", b"ROL ")
PRELOAD_EVENTS = 100  # the replayer loads only the instruments these name
BANK_ALIAS, BANK_LINK = 0x40000000, 0x80000000
END_OF_TRACK = 0x2F
IMUSE_SYSEX = 0x7D
PART_SETUP, JUMP, PROGRAM_ON_HOOK = 0x00, 0x30, 0x34


@dataclass(frozen=True)
class Song:
    sound: int  # the game's own number
    room: str
    chunk: bytes  # the resource, as the replayer wants it
    late_programs: list[int]  # instruments the replayer would not preload


@dataclass(frozen=True)
class Subsong:
    song: int  # index into Soundtrack.songs
    track: int = 0  # above 0: a variation, entered at beat and tick
    beat: int = 0
    tick: int = 0


class Soundtrack:
    """The game's music, ready to play.

    songs: distinct songs in the order of the game's sound numbers
    subsongs: every song, then the variations only a game script would reach
    default: index of the title music in subsongs
    instruments: sample blocks by MIDI program
    """

    def __init__(self, game: Game) -> None:
        try:
            self._read(game)
        except (IndexError, KeyError, ValueError, struct.error) as e:
            raise GameError("damaged game data") from e

    def _read(self, game: Game) -> None:
        self.instruments = _read_instruments(game.banks)
        self.songs: list[Song] = []
        variations = []
        for i, (sound, room, chunk) in enumerate(_find_songs(game)):
            tracks = _read_tracks(chunk)
            used = {p for t in tracks for _, p in t.programs if p in self.instruments}
            size = sum(len(b) + 1 & ~1 for p in used for b in self.instruments[p])
            if size > game.release.engine.instrument_buffer:
                raise GameError(f"sound {sound} needs more instruments than fit")
            self.songs.append(Song(sound, room, chunk, _late_programs(tracks[0], used)))
            variations += [Subsong(i, *entry) for entry in _unreached(tracks)]
        self.subsongs = [Subsong(i) for i in range(len(self.songs))] + variations
        sounds = [song.sound for song in self.songs]
        self.default = sounds.index(game.release.title_sound)


def _find_songs(game: Game) -> list[tuple[int, str, bytes]]:
    """Return (sound, room, chunk) sorted by sound, without duplicates."""
    unxor = bytes(b ^ 0x69 for b in range(256))
    index = game.index.translate(unxor)
    rooms, sound_rooms, sound_offsets, p = {}, b"", (), 0
    while p < len(index):
        tag, size = index[p : p + 4], u32(index, p + 4)
        if size < 8 or p + size > len(index):
            raise GameError("damaged index")
        body = index[p + 8 : p + size]
        if tag == b"RNAM":
            for q in range(0, len(body) - 9, 10):
                name = bytes(c ^ 0xFF for c in body[q + 1 : q + 10])
                rooms[body[q]] = name.split(b"\0")[0].decode()
        elif tag == b"DSOU":
            (n,) = struct.unpack_from("<H", body)
            sound_rooms = body[2 : 2 + n]
            sound_offsets = struct.unpack_from(f"<{n}I", body, 2 + n)
        p += size

    chunks: dict[int, tuple[str, bytes]] = {}
    for data in game.disks:
        disk = data.translate(unxor)
        if u32(disk, 4) != len(disk):
            raise GameError("truncated game data")
        p = disk.index(b"LOFF")
        for i in range(disk[p + 8]):
            room, start = struct.unpack_from("<BI", disk, p + 9 + 5 * i)
            for sound, sound_room in enumerate(sound_rooms):
                o = start + sound_offsets[sound]
                if (
                    sound_room == room
                    and sound not in chunks
                    and disk[o : o + 4] == b"SOUN"
                    and disk[o + 16 : o + 20] in SONG_TAGS
                ):
                    chunk = disk[o + 16 : o + 24 + u32(disk, o + 20)]
                    chunks[sound] = rooms.get(room, str(room)), chunk

    songs, known = [], set()
    for sound, (room, chunk) in sorted(chunks.items()):
        if len(chunk) - 8 > MIN_SONG_BYTES and chunk not in known:
            known.add(chunk)
            songs.append((sound, room, chunk))
    return songs


@dataclass
class _Track:
    notes: int = 0
    programs: list[tuple[int, int]] = field(default_factory=list)  # event, program
    # hook (0: always taken), track, beat, tick
    jumps: list[tuple[int, int, int, int]] = field(default_factory=list)


def _read_tracks(chunk: bytes) -> list[_Track]:
    p, tracks = 8, []
    while p + 8 <= len(chunk):
        end = p + 8 + u32(chunk, p + 4)
        if chunk[p : p + 4] == b"MTrk":
            tracks.append(_read_track(chunk[p + 8 : end]))
        p = end
    return tracks


def _read_track(data: bytes) -> _Track:
    track = _Track()
    p = event = 0
    while p < len(data):
        _, p = _varlen(data, p)
        status, p = data[p], p + 1
        command = status & 0xF0
        if status == 0xFF:
            if data[p] == END_OF_TRACK:
                break
            size, p = _varlen(data, p + 1)
        elif status in (0xF0, 0xF7):
            size, p = _varlen(data, p)
            if data[p] == IMUSE_SYSEX:
                _read_imuse(track, event, data[p + 1], data[p + 3 : p + size])
        elif status >= 0x80:
            size = 1 if command in (0xC0, 0xD0) else 2
            if command == 0xC0:
                track.programs.append((event, data[p]))
            elif command == 0x90 and data[p + 1]:
                track.notes += 1
        else:
            raise GameError("unexpected MIDI running status")
        p += size
        event += 1
    return track


def _read_imuse(track: _Track, event: int, code: int, nibbles: bytes) -> None:
    pairs = range(0, len(nibbles) - 1, 2)
    x = bytes((nibbles[i] << 4 | nibbles[i + 1]) & 0xFF for i in pairs)
    if code == PART_SETUP:
        track.programs.append((event, x[7]))
    elif code == PROGRAM_ON_HOOK:
        track.programs.append((event, x[1]))
    elif code == JUMP:
        track.jumps.append(struct.unpack_from(">BHHH", x))


def _varlen(data: bytes, p: int) -> tuple[int, int]:
    """Return a MIDI variable-length number and the position after it."""
    value = 0
    while True:
        value = value << 7 | data[p] & 0x7F
        p += 1
        if data[p - 1] < 0x80:
            return value, p


def _late_programs(first: _Track, used: set[int]) -> list[int]:
    """Return what the replayer misses by scanning only the start of track 0."""
    early = {p for event, p in first.programs if event < PRELOAD_EVENTS}
    return sorted(used - early)


def _unreached(tracks: list[_Track]) -> list[tuple[int, int, int]]:
    """Return (track, beat, tick) entries that need a game script to reach."""
    reached, todo = set(), [0]
    while todo:
        t = todo.pop()
        # One song jumps to a track it lacks; the replayer ignores that too.
        if t not in reached and t < len(tracks):
            reached.add(t)
            todo += [target for hook, target, *_ in tracks[t].jumps if hook == 0]
    out = []
    for t, track in enumerate(tracks):
        if t not in reached and track.notes >= MIN_VARIATION_NOTES:
            sources = [s for s in tracks if any(j[1] == t for j in s.jumps)]
            entries = [j[2:] for s in sources for j in s.jumps if j[1] == t]
            # A track's own loop says nothing about where it is meant to start.
            start = min(entries) if sources and sources != [track] else (1, 0)
            out.append((t, *start))
    return out


def _read_instruments(banks: list[bytes]) -> dict[int, list[bytes]]:
    out = {}
    for program in range(128):
        number, seen = 1, set()
        # A bank may defer to another disk, to avoid disk swaps; 0 means none has it.
        while number:
            if number in seen:
                raise GameError("circular instrument bank")
            seen.add(number)
            bank = banks[number - 1]
            offset = u32(bank, 16 + program * 4)
            if offset & BANK_ALIAS:
                offset = u32(bank, 16 + (offset & 0x3FFFFFFF) * 4)
            if offset & BANK_LINK:
                number = offset & 0x7FFFFFFF
                continue
            if blocks := _instrument_blocks(bank, offset):
                out[program] = blocks
            break
    return out


def _instrument_blocks(bank: bytes, offset: int) -> list[bytes]:
    data = 592 + offset
    if data > len(bank):  # each bank ends with an entry for no instrument
        return []
    starts = struct.unpack_from(">8i", bank, 552 + offset)
    used = starts[: starts.index(-1)] if -1 in starts else starts
    blocks = []
    for start, end in zip(used, (*used[1:], u32(bank, 588 + offset)), strict=True):
        if end <= start:
            break
        blocks.append(bank[data + start : data + end])
        if len(blocks[-1]) != end - start:
            raise GameError("truncated instrument")
    return blocks


# --- Assembler and loader: hide linking and the Amiga executable format -------

HUNK_HEADER, HUNK_CODE, HUNK_DATA, HUNK_BSS = 0x3F3, 0x3E9, 0x3EA, 0x3EB
HUNK_RELOC32, HUNK_END = 0x3EC, 0x3F2


def _load_executable(exe: bytes, base: int) -> tuple[bytearray, dict[int, int]]:
    """Return the memory image at base, and its pointers by address."""
    longs = (value for (value,) in struct.iter_unpack(">I", exe))
    if (next(longs), next(longs)) != (HUNK_HEADER, 0):
        raise GameError("not an Amiga executable")
    count, _, _ = next(longs), next(longs), next(longs)
    sizes = [(next(longs) & 0x3FFFFFFF) * 4 for _ in range(count)]
    starts = [base + sum(sizes[:i]) for i in range(count)]
    image, relocs, hunk = bytearray(sum(sizes)), {}, 0
    for tag in longs:
        kind = tag & 0x3FFFFFFF
        if kind in (HUNK_CODE, HUNK_DATA):
            size = next(longs) & 0x3FFFFFFF
            data = struct.pack(f">{size}I", *(next(longs) for _ in range(size)))
            start = starts[hunk] - base
            image[start : start + len(data)] = data
        elif kind == HUNK_BSS:
            next(longs)
        elif kind == HUNK_RELOC32:
            while n := next(longs):
                target = starts[next(longs)]
                for _ in range(n):
                    relocs[starts[hunk] + next(longs)] = target
        elif kind == HUNK_END:
            hunk += 1
        else:
            raise GameError(f"unexpected hunk type {kind:#x}")
    pointers = {}
    for at, target in relocs.items():
        pointers[at] = u32(image, at - base) + target
        struct.pack_into(">I", image, at - base, pointers[at])
    return image, pointers


class Assembler:
    """Collects code and data that refer to each other by label."""

    def __init__(self) -> None:
        self._data = bytearray()
        self._labels: dict[str, int] = {}
        self._pointers: dict[int, str] = {}
        self._branches: dict[int, str] = {}

    def label(self, name: str) -> None:
        if name in self._labels:
            raise ValueError(f"duplicate label {name}")
        self._labels[name] = len(self._data)

    def words(self, *items: int | str) -> None:
        """Add 16-bit words; a string adds a 32-bit pointer to that label."""
        for item in items:
            if isinstance(item, str):
                self._pointers[len(self._data)] = item
                self._data += bytes(4)
            else:
                self._data += struct.pack(">H", item)

    def branch(self, opcode: int, label: str) -> None:
        """Add a short branch."""
        self._branches[len(self._data)] = label
        self.words(opcode)

    def blob(self, data: bytes) -> None:
        """Add bytes as they are; align(2) before any words that follow."""
        self._data += data

    def text(self, text: str) -> None:
        """Add a C string, padded so that words can follow."""
        self.blob(text.encode("latin1") + b"\0")
        self.align(2)

    def align(self, size: int, offset: int = 0) -> None:
        self._data += bytes((offset - len(self._data)) % size)

    def executable(self) -> bytes:
        """Link everything into one relocatable hunk."""
        self.align(4)
        for at, name in self._branches.items():
            distance = self._labels[name] - at - 2
            if not 0 < abs(distance) < 128:
                raise ValueError(f"branch to {name} out of range")
            self._data[at + 1] = distance & 0xFF
        for at, name in self._pointers.items():
            struct.pack_into(">I", self._data, at, self._labels[name])
        relocs = sorted(self._pointers)
        longs = len(self._data) // 4
        header = struct.pack(">8I", HUNK_HEADER, 0, 1, 0, 0, longs, HUNK_CODE, longs)
        table = struct.pack(f">{len(relocs)}I", *relocs)
        relocation = struct.pack(">3I", HUNK_RELOC32, len(relocs), 0) + table + bytes(4)
        return header + self._data + relocation + struct.pack(">I", HUNK_END)


# --- Engine: hides the replayer's addresses, relocation and patches -----------


class Engine:
    """LucasArts' iMUSE code and data, cut from the game executable."""

    BASE = 0x10000  # what EngineLayout assumes
    ENTRIES = (
        "init",
        "shutdown",
        "start_sound",
        "stop_all",
        "is_playing",
        "find_player",
        "jump",
        "load_program",
        "tick_sequencer",
        "tick_paula",
        "in_tick",
    )

    def __init__(self, program: bytes, layout: EngineLayout) -> None:
        self._layout = layout
        image, pointers = _load_executable(program, self.BASE)
        self._code = image[layout.start - self.BASE : layout.end - self.BASE]
        self._pointers = {
            at: target
            for at, target in pointers.items()
            if layout.start <= at < layout.end
        }
        # The music player owns the timer, so the engine must not claim the CIA.
        self._patch(layout.open_timer, 0x7000, 0x4E75)
        # With the CIA unclaimed, this only saves the audio filter's state and turns
        # it off, as in the game. Jump over a read of GfxBase, which we leave out.
        self._patch(layout.start_timer + 4, 0x6024)
        # The game cached ExecBase in memory we leave out; read address 4 instead.
        for at in layout.execbase_reads:
            if self._pointers.pop(at + 2) != layout.execbase_copy:
                raise GameError("unexpected replayer code")
            self._patch(at, 0x2C78, 0x0004, 0x4E71)

    def place(self, asm: Assembler) -> None:
        """Add the engine, labelling its ENTRIES engine.init and so on.

        It calls back to the labels instrument_size and instrument_load, since the
        game's own versions read from floppy.
        """
        start, end = self._layout.start, self._layout.end
        hooks = {
            self._layout.size_hook: "instrument_size",
            self._layout.load_hook: "instrument_load",
        }
        names = {getattr(self._layout, name): f"engine.{name}" for name in self.ENTRIES}
        for target in self._pointers.values():
            if start <= target < end:
                names.setdefault(target, f"engine+{target:x}")
        stops = sorted({end, *self._pointers, *names})
        asm.align(4, start)
        at = start
        for stop in stops:
            asm.blob(self._slice(at, stop))
            at = max(at, stop)
            if stop in names:
                asm.label(names[stop])
            if stop in self._pointers:
                target = self._pointers[stop]
                if stop in hooks:
                    asm.words(hooks[stop])
                elif target in names:
                    asm.words(names[target])
                else:  # only code that iMUSE never runs points outside
                    asm.words(0, 0)
                at = stop + 4

    def _slice(self, start: int, end: int) -> bytes:
        return bytes(self._code[start - self._layout.start : end - self._layout.start])

    def _patch(self, at: int, *code: int) -> None:
        # Placing the engine writes its pointers last, over any patch below them.
        if any(at - 4 < pointer < at + 2 * len(code) for pointer in self._pointers):
            raise ValueError(f"patch at {at:#x} overlaps a pointer")
        struct.pack_into(f">{len(code)}H", self._code, at - self._layout.start, *code)


# --- Module: the DeliTracker interface around the engine ----------------------

CIA_TICKS = round(709379 * 0.0055)  # PAL clock; song tempo assumes a 5500 us tick
MAX_SUBSONGS = 127  # the most moveq can return

# Opcodes are spelled out as there is no 68000 assembler in the standard library.
# Comments name the DeliTracker global or value that the hex hides.
JSR, PEA, RTS = 0x4EB9, 0x4879, 0x4E75
BRA, BNE, BEQ, BMI = 0x6000, 0x6600, 0x6700, 0x6B00
SAVE = (0x48E7, 0x3F3E)  # movem.l d2-d7/a2-a6,-(sp)
RESTORE = (0x4CDF, 0x7CFC)
CALL_A0 = 0x4E90
PUSH_D0 = 0x3F00  # move.w d0,-(sp)
POP_WORD = 0x548F  # addq.l #2,sp


def build_module(game: Game, soundtrack: Soundtrack) -> bytes:
    """Return a custom module that plays the soundtrack's subsongs from 1 up."""
    if len(soundtrack.subsongs) > MAX_SUBSONGS:
        raise ValueError("too many subsongs")
    asm = Assembler()
    _add_header(asm, game.release, soundtrack)
    _add_player_functions(asm)
    _add_interrupt(asm)
    _add_instrument_callbacks(asm)
    _add_variables(asm, game.release)
    Engine(game.program, game.release.engine).place(asm)
    _add_music(asm, soundtrack)
    return asm.executable()


def _add_header(asm: Assembler, release: Release, soundtrack: Soundtrack) -> None:
    asm.words(0x70FF, RTS)
    asm.blob(b"DELIRIUM")
    asm.words("tags")
    about = f"{release.title} (Amiga, {release.year}), iMUSE custom module 1.0"
    asm.text(f"$VER: {about}")

    asm.label("tags")
    tags = {
        5: "player_name",
        6: "author",
        10: "interrupt",
        14: "subsong_count",
        15: "init_player",
        16: "end_player",
        17: "init_sound",
        18: "end_sound",
        30: "subsong_range",  # only this can set a default, but old players lack it
        47: "title_pointer",
    }
    asm.words(0x8000, 0x4455, 0, 1)  # DTP_CustomPlayer
    for tag, name in tags.items():
        asm.words(0x8000, 0x4454 + tag, name)
    asm.words(0, 0)
    asm.label("title_pointer")
    asm.words("title")

    count = len(soundtrack.subsongs)
    asm.label("subsong_range")
    asm.words(soundtrack.default + 1, 1, count)
    asm.label("subsong_count")
    asm.words(0x7001, 0x7200 | count, RTS)


def _add_player_functions(asm: Assembler) -> None:
    """Add what DeliTracker calls with a5 pointing at its globals."""
    asm.label("init_player")
    asm.words(*SAVE)
    asm.words(0x206D, 76, CALL_A0, 0x4A80)  # dtg_AudioAlloc
    asm.branch(BNE, "init_failed")
    asm.words(0x3B7C, CIA_TICKS, 54)  # dtg_Timer
    asm.words(PEA, "config", JSR, "engine.init", 0x588F)
    asm.words(0x0C80, 0xFFFF, 0xFFFF)  # -1: no chip memory for instruments
    asm.branch(BEQ, "init_free")
    asm.words(0x7000)
    asm.branch(BRA, "init_done")
    asm.label("init_free")
    asm.words(0x206D, 80, CALL_A0)  # dtg_AudioFree
    asm.label("init_failed")
    asm.words(0x70FF)
    asm.label("init_done")
    asm.words(*RESTORE, RTS)

    asm.label("end_player")
    asm.words(*SAVE, JSR, "engine.shutdown")
    asm.words(0x206D, 80, CALL_A0, *RESTORE, RTS)  # dtg_AudioFree

    asm.label("init_sound")
    asm.words(*SAVE, JSR, "engine.stop_all")
    asm.words(0x4279, "ended")
    asm.words(0x302D, 44, 0x5340, 0xC0FC, 12)  # (dtg_SndNum - 1) * 12
    asm.words(0x45F9, "subsongs", 0xD4C0)  # a2: its entry
    asm.words(0x23EA, 2, "variation", 0x33EA, 6, "variation_tick")
    asm.words(0x3012, 0x33C0, "current")
    asm.words(PUSH_D0, JSR, "engine.start_sound", POP_WORD)
    asm.words(0x246A, 8)  # a2: late programs
    # Without these the replayer would play its default beep.
    asm.label("load_late")
    asm.words(0x301A)
    asm.branch(BMI, "loaded")
    asm.words(PUSH_D0, JSR, "engine.load_program", POP_WORD)
    asm.branch(BRA, "load_late")
    asm.label("loaded")
    asm.words(*RESTORE, RTS)

    asm.label("end_sound")
    asm.words(*SAVE, JSR, "engine.stop_all")
    asm.words(0x41F9, 0x00DF, 0xF000, 0x7000)
    for volume in (0xA8, 0xB8, 0xC8, 0xD8):
        asm.words(0x3140, volume)
    asm.words(0x317C, 0x000F, 0x0096)  # audio DMA off
    asm.words(*RESTORE, RTS)


def _add_interrupt(asm: Assembler) -> None:
    asm.label("interrupt")
    asm.words(*SAVE)
    # Loading instruments takes too long inside a tick; this flag prevents it.
    asm.words(0x33FC, 1, "engine.in_tick")
    asm.words(JSR, "engine.tick_sequencer", JSR, "engine.tick_paula")

    asm.words(0x4A79, "variation")
    asm.branch(BEQ, "no_jump")
    asm.words(0x3F39, "current", JSR, "engine.find_player", POP_WORD, 0x4A80)
    asm.branch(BEQ, "no_jump")
    asm.words(0x2040, 0x2450)  # a2: player
    asm.words(0x0C6A, 1, 14)  # jumping before beat 1 ends would skip the part setup
    asm.branch(BEQ, "no_jump")
    asm.words(0x3F39, "variation_tick", 0x2F39, "variation", 0x2F0A)
    asm.words(JSR, "engine.jump", 0x4FEF, 10)
    asm.words(0x4279, "variation")
    asm.label("no_jump")
    asm.words(0x4279, "engine.in_tick")

    asm.words(0x4A79, "ended")
    asm.branch(BNE, "tick_done")
    asm.words(0x3F39, "current", JSR, "engine.is_playing", POP_WORD, 0x4A40)
    asm.branch(BNE, "tick_done")
    asm.words(0x33FC, 1, "ended")
    asm.words(0x206D, 92, CALL_A0)  # dtg_SongEnd
    asm.label("tick_done")
    asm.words(*RESTORE, RTS)


def _add_instrument_callbacks(asm: Assembler) -> None:
    """Serve instruments from memory, where the game read them from disk."""
    asm.label("instrument_size")  # (program.w, block.w): bytes, 0 if none
    asm.words(0x302F, 4, 0xE548, 0x41F9, "programs", 0x2030, 0x0000)
    asm.branch(BEQ, "size_done")
    asm.words(0x2040, 0x302F, 6, 0xE748, 0x2030, 0x0000)
    asm.label("size_done")
    asm.words(RTS)

    asm.label("instrument_load")  # (program.w, block.w, target.l, bytes.l): 0
    asm.words(0x302F, 4, 0xE548, 0x41F9, "programs", 0x2070, 0x0000)
    asm.words(0x302F, 6, 0xE748, 0x2070, 0x0004)  # a0: block
    asm.words(0x226F, 8, 0x202F, 12)
    asm.label("copy")
    asm.words(0x12D8, 0x5380)
    asm.branch(BNE, "copy")
    asm.words(0x7000, RTS)


def _add_variables(asm: Assembler, release: Release) -> None:
    asm.label("ended")
    asm.words(0)
    asm.label("current")
    asm.words(0)
    asm.label("variation")  # track.w, beat.w; track 0: no jump pending
    asm.words(0, 0)
    asm.label("variation_tick")
    asm.words(0)
    asm.label("config")  # init fails on a null callback, though none is called
    asm.words(0, 0, "config", "songs", 0, 0, 0, 0)
    for name, text in (
        ("player_name", "iMUSE (LucasArts)"),
        ("title", release.title),
        ("author", release.author),
    ):
        asm.label(name)
        asm.text(text)


def _add_music(asm: Assembler, soundtrack: Soundtrack) -> None:
    songs, instruments = soundtrack.songs, soundtrack.instruments
    asm.label("songs")
    asm.words(0, 0)  # the engine reserves sound 0
    asm.words(*(f"song{i}" for i in range(len(songs))))
    asm.label("subsongs")
    for s in soundtrack.subsongs:
        asm.words(s.song + 1, s.track, s.beat, s.tick, f"late{s.song}")
    for i, song in enumerate(songs):
        asm.label(f"late{i}")
        asm.words(*song.late_programs, 0xFFFF)

    asm.label("programs")
    for program in range(128):
        asm.words(*([f"program{program}"] if program in instruments else [0, 0]))
    for program, blocks in instruments.items():
        asm.label(f"program{program}")
        for i, block in enumerate(blocks):
            asm.words(*divmod(len(block), 0x10000), f"block{program}.{i}")
        asm.words(*[0] * 4 * (8 - len(blocks)))
    for program, blocks in instruments.items():
        for i, block in enumerate(blocks):
            asm.align(2)
            asm.label(f"block{program}.{i}")
            asm.blob(block)
    for i, song in enumerate(songs):
        asm.align(2)
        asm.label(f"song{i}")
        asm.blob(song.chunk)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = map(Path, sys.argv[1:])
    try:
        game = read_game(source)
        soundtrack = Soundtrack(game)
        module = build_module(game, soundtrack)
    except (GameError, OSError) as e:
        sys.exit(f"{source}: {e}")
    target.write_bytes(module)
    print(f"{target}: {len(module)} bytes, {len(soundtrack.subsongs)} subsongs")
    for n, subsong in enumerate(soundtrack.subsongs, 1):
        song = soundtrack.songs[subsong.song]
        variation = f", variation {subsong.track}" if subsong.track else ""
        print(f"{n:3}  sound {song.sound:3}  {song.room}{variation}")


if __name__ == "__main__":
    main()
