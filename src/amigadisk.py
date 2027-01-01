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
"""Read files off Amiga disk images: hides IPF, AmigaDOS sectors and OFS."""

import struct
import sys
import zipfile
import zlib
from collections.abc import Iterator
from pathlib import Path

# Say so here, before older versions trip over the type hints below.
if sys.version_info < (3, 10):
    sys.exit("This script needs Python 3.10 or newer")


FOLDER = 2  # kind of header


class GameError(Exception):
    """The source is damaged, incomplete or not a supported release."""


def u32(data: bytes, offset: int) -> int:
    return struct.unpack_from(">I", data, offset)[0]


SECTORS = 1760
IPF_SYNC, IPF_DATA = 1, 2
OFS_ROOT = SECTORS // 2
OFS_FILE = 0xFFFFFFFD
# Tables for bytes.translate, as merging bits one by one is slow for 11 disks.
# Reading a byte's binary digits in base 4 leaves a gap after every bit.
_SPREAD = [int(f"{b:b}", 4) for b in range(256)]
_SPREAD_HIGH = bytes(s >> 8 for s in _SPREAD)
_SPREAD_LOW = bytes(s & 0xFF for s in _SPREAD)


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


def ipf_blocks(ipf: bytes) -> Iterator[tuple[int, bytes]]:
    """Yield the number of a track and what follows a sync on it, MFM decoded."""
    tracks, payloads = [], {}
    for tag, body, payload in _ipf_records(ipf):
        if tag == b"IMGE":
            tracks.append((u32(body, 0) * 2 + u32(body, 4), u32(body, 40), body[52:56]))
        elif tag == b"DATA":
            payloads[body[12:16]] = payload
    for track, blocks, key in tracks:
        for block in range(blocks):
            yield track, _ipf_block(payloads[key], block)


def ipf_to_adf(ipf: bytes, protected: bool = False) -> bytes:
    """Decode a disk of standard AmigaDOS tracks.

    Copy protection leaves tracks that aren't; a protected disk has them blank.
    """
    sectors = {}
    for track, raw in ipf_blocks(ipf):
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
    if len(sectors) != SECTORS and not protected:
        raise GameError(f"{SECTORS - len(sectors)} unreadable sectors")
    return b"".join(sectors.get(i, bytes(512)) for i in range(SECTORS))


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


def _adf_chain(adf: bytes, n: int, link: int) -> Iterator[bytes]:
    # End early at a bad or circular link; the file's size then gives it away.
    seen = set()
    while 0 < n < SECTORS and n not in seen:
        seen.add(n)
        block = adf[n * 512 : n * 512 + 512]
        yield block
        n = u32(block, link)


def adf_headers(adf: bytes, directory: int = OFS_ROOT) -> Iterator[tuple[str, bytes]]:
    """Yield (lower-case name, header block) of what a directory holds."""
    if adf[:3] != b"DOS" or adf[3] > 5:
        raise GameError("not an AmigaDOS disk")
    for slot in range(72):
        first = u32(adf, directory * 512 + 24 + slot * 4)
        for header in _adf_chain(adf, first, 496):
            yield header[433 : 433 + header[432]].decode("latin1").lower(), header


def adf_files(adf: bytes, directory: int = OFS_ROOT) -> Iterator[tuple[str, bytes]]:
    """Yield (lower-case name, contents) of the files in a directory.

    Damaged files are left out: some disks carry a broken saved game.
    """
    for name, header in adf_headers(adf, directory):
        if u32(header, 508) == OFS_FILE:
            size = u32(header, 324)
            if adf[3] & 1:
                data = _ffs_contents(adf, header)[:size]
            else:
                parts = _adf_chain(adf, u32(header, 16), 16)
                data = b"".join(part[24 : 24 + u32(part, 12)] for part in parts)
            if len(data) == size:
                yield name, data


def _ffs_contents(adf: bytes, header: bytes) -> bytes:
    """Join a file's blocks, which its headers list from the last place down."""
    blocks = []
    for listing in (header, *_adf_chain(adf, u32(header, 504), 504)):
        places = struct.unpack_from(">72I", listing, 24)[::-1]
        blocks += places[: u32(listing, 8)]
    return b"".join(adf[n * 512 : n * 512 + 512] for n in blocks)


def adf_folder(adf: bytes, folder: str) -> dict[str, bytes]:
    """Return the files in a folder of the root, by lower-case name."""
    for name, header in adf_headers(adf):
        if name == folder:
            return dict(adf_files(adf, u32(header, 4)))
    return {}


def adf_tree(adf: bytes, directory: int = OFS_ROOT) -> Iterator[tuple[str, bytes]]:
    """Yield the files in a directory and all below it, by lower-case name."""
    yield from adf_files(adf, directory)
    for _, header in adf_headers(adf, directory):
        if u32(header, 508) == FOLDER:
            yield from adf_tree(adf, u32(header, 4))


def read_reel(source: Path, protected: bool = False, reel: int = 1) -> bytes:
    """Return a disk of a game, from an SPS zip or its .ipf image."""
    if zipfile.is_zipfile(source):
        with zipfile.ZipFile(source) as z:
            names = f"reel{reel}", f"disk{reel}", f"disk{' ab'[reel]}"
            ends = tuple(f"{name}.ipf" for name in names)
            reels = [n for n in z.namelist() if n.lower().endswith(ends)]
            if len(reels) != 1:
                raise GameError(f"no disk {reel} in the zip file")
            ipf = z.read(reels[0])
    else:
        ipf = source.read_bytes()
    return ipf_to_adf(ipf, protected)


def read_images(source: Path) -> Iterator[bytes]:
    """Yield the .ipf image of every disk in an SPS zip."""
    if not zipfile.is_zipfile(source):
        raise GameError("needs the zip with all disks")
    with zipfile.ZipFile(source) as z:
        for name in z.namelist():
            if name.lower().endswith(".ipf"):
                yield z.read(name)


def read_disks(source: Path) -> Iterator[bytes]:
    """Yield every disk in an SPS zip."""
    for ipf in read_images(source):
        yield ipf_to_adf(ipf, protected=True)
