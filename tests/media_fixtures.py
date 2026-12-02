# SPDX-License-Identifier: GPL-3.0-or-later
"""Tiny JPEG and QuickTime fixtures with a known capture date and nothing else."""

from __future__ import annotations

import re
import struct
from datetime import datetime, timezone

_EXIF_TEXT = re.compile(r"\d{4}:\d{2}:\d{2} \d{2}:\d{2}:\d{2}")
QT_EPOCH = datetime(1904, 1, 1, tzinfo=timezone.utc)


def build_tiff(
    datetime_original: str | None,
    *,
    byte_order: str = "II",
    file_datetime: str | None = None,
) -> bytes:
    """TIFF/EXIF block. ``file_datetime`` is tag 0x0132 and must not be used as capture time."""
    if byte_order not in {"II", "MM"}:
        raise ValueError(byte_order)
    if datetime_original is None and file_datetime is None:
        raise ValueError("TIFF fixture needs a tag")
    endian = "<" if byte_order == "II" else ">"

    def text(value: str) -> bytes:
        if not _EXIF_TEXT.fullmatch(value):
            raise ValueError(value)
        return (value + "\x00").encode("ascii")

    has_original = datetime_original is not None
    n0 = (1 if file_datetime else 0) + (1 if has_original else 0)
    ifd0_len = 2 + 12 * n0 + 4
    exif_len = (2 + 12 + 4) if has_original else 0
    base = 8 + ifd0_len + exif_len
    strings = bytearray()

    def add(value: str) -> int:
        offset = base + len(strings)
        strings.extend(text(value))
        return offset

    file_off = add(file_datetime) if file_datetime else None
    original_off = add(datetime_original) if datetime_original else None

    out = bytearray()
    out += b"II" if endian == "<" else b"MM"
    out += struct.pack(endian + "HI", 42, 8)
    out += struct.pack(endian + "H", n0)
    if file_off is not None:
        out += struct.pack(endian + "HHII", 0x0132, 2, 20, file_off)
    if has_original:
        out += struct.pack(endian + "HHII", 0x8769, 4, 1, 8 + ifd0_len)
    out += struct.pack(endian + "I", 0)
    if has_original:
        out += struct.pack(endian + "H", 1)
        out += struct.pack(endian + "HHII", 0x9003, 2, 20, original_off)
        out += struct.pack(endian + "I", 0)
    out += strings
    return bytes(out)


def jpeg_with_exif(
    datetime_original: str | None,
    *,
    byte_order: str = "II",
    file_datetime: str | None = None,
    comment: bytes = b"",
) -> bytes:
    tiff = build_tiff(datetime_original, byte_order=byte_order, file_datetime=file_datetime)
    payload = b"Exif\x00\x00" + tiff
    segment = b"\xff\xe1" + struct.pack(">H", len(payload) + 2) + payload
    comment_segment = b""
    if comment:
        comment_segment = b"\xff\xfe" + struct.pack(">H", len(comment) + 2) + comment
    return b"\xff\xd8" + comment_segment + segment + b"\xff\xd9"


def heic_with_exif(datetime_original: str) -> bytes:
    """Not a decodable HEIC. The EXIF block is embedded where the builtin reader looks."""
    tiff = build_tiff(datetime_original)
    ftyp = struct.pack(">I", 20) + b"ftyp" + b"heic" + struct.pack(">I", 0) + b"heic"
    return ftyp + b"Exif\x00\x00" + tiff


def build_quicktime(created_utc: datetime | None, brand: bytes = b"qt  ") -> bytes:
    """Minimal movie with an ``mvhd`` creation time. ``None`` writes the unset value 0."""
    if len(brand) != 4:
        raise ValueError(brand)
    if created_utc is None:
        seconds = 0
    else:
        if created_utc.tzinfo is None:
            raise ValueError("QuickTime fixture time must be timezone-aware")
        seconds = int((created_utc.astimezone(timezone.utc) - QT_EPOCH).total_seconds())
        if seconds < 0 or seconds > 0xFFFFFFFF:
            raise ValueError("outside version-0 QuickTime range")
    body = b"".join(
        [
            b"\x00\x00\x00\x00",
            struct.pack(">I", seconds),
            struct.pack(">I", seconds),
            struct.pack(">I", 1000),
            struct.pack(">I", 1000),
            struct.pack(">I", 0x00010000),
            struct.pack(">H", 0x0100),
            b"\x00" * 10,
            bytes.fromhex(
                "000100000000000000000000"
                "000000000001000000000000"
                "000000000000000040000000"
            ),
            struct.pack(">IIIIII", 0, 0, 0, 0, 0, 0),
            struct.pack(">I", 2),
        ]
    )
    if len(body) != 100:
        raise RuntimeError(f"mvhd body is {len(body)} bytes, expected 100")
    return _atom(b"ftyp", brand + struct.pack(">I", 0) + brand) + _atom(b"moov", _atom(b"mvhd", body)) + _atom(b"mdat", b"")


def _atom(tag: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", 8 + len(payload)) + tag + payload
