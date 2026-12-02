# SPDX-License-Identifier: GPL-3.0-or-later
"""Deterministic source tree used by the tests and the sample manifest."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from tests.media_fixtures import build_quicktime, heic_with_exif, jpeg_with_exif

# Fixed clock so "future" does not depend on the day the suite runs.
# The process timezone must be America/Los_Angeles before populate() or organize().
NOW = datetime(2026, 12, 2, 12, 0, 0)
# Every source file is stamped with this mtime. A correct run never creates a 2024 folder.
MTIME = datetime(2024, 2, 17, 15, 30, 0)

PHOTO_EXIF = "2012:01:08 10:13:07"
PHOTO_PREFIX = "2012-01-08T101307"


def touch_tree(root: Path) -> None:
    stamp = MTIME.timestamp()
    for path in root.rglob("*"):
        if path.is_file() and not path.is_symlink():
            os.utime(path, (stamp, stamp))


def populate(source: Path) -> None:
    """Build the fixture library. Call only after TZ=America/Los_Angeles."""
    source.mkdir(parents=True, exist_ok=True)
    photo = jpeg_with_exif(PHOTO_EXIF, comment=b"original")
    (source / "photo.jpg").write_bytes(photo)
    (source / "zz_dup").mkdir()
    (source / "zz_dup" / "photo.jpg").write_bytes(photo)
    # Same bytes, different filename. This must not get its own copy.
    (source / "zz_alias").mkdir()
    (source / "zz_alias" / "vacation.jpg").write_bytes(photo)
    (source / "zz_coll").mkdir()
    (source / "zz_coll" / "photo.jpg").write_bytes(jpeg_with_exif(PHOTO_EXIF, comment=b"collision"))

    clip_utc = datetime(2012, 1, 15, 21, 4, 5, tzinfo=timezone.utc)
    (source / "clip.mov").write_bytes(build_quicktime(clip_utc))

    trip = source / "trip"
    trip.mkdir()
    birthday = trip / "Liz's Birthday_120107225013.jpg"
    birthday.write_bytes(b"\xff\xd8\xff\xd9")
    taken_local = datetime(2012, 1, 7, 22, 50, 13)
    (trip / f"{birthday.name}.json").write_text(
        json.dumps(
            {
                "title": birthday.name,
                "photoTakenTime": {
                    "timestamp": str(int(taken_local.timestamp())),
                    # Deliberately not the timestamp, so a formatted-string parser would mis-file it.
                    "formatted": "Jan 1, 1999, 12:00:00 AM UTC",
                },
            }
        ),
        encoding="utf-8",
    )

    (source / "mystery.bin").write_bytes(b"no capture metadata")
    (source / "notes.json").write_text('{"hello": "world"}\n', encoding="utf-8")

    album = source / "Album"
    album.mkdir()
    (album / "IMG_0001.HEIC").write_bytes(heic_with_exif("2012:03:04 15:30:00"))
    # A different QuickTime instant. The pair must keep the HEIC timestamp.
    (album / "IMG_0001.MOV").write_bytes(
        build_quicktime(datetime(2012, 8, 1, 12, 0, 0, tzinfo=timezone.utc))
    )

    ready = source / "ready"
    ready.mkdir()
    (ready / f"{PHOTO_PREFIX} already.jpg").write_bytes(jpeg_with_exif(PHOTO_EXIF, comment=b"prefixed"))

    (source / "epoch.jpg").write_bytes(jpeg_with_exif("1970:01:01 00:00:00"))
    (source / "future.jpg").write_bytes(jpeg_with_exif("2099:01:01 00:00:00"))
    (source / "misleading.jpg").write_bytes(jpeg_with_exif(None, file_datetime="2012:05:05 06:07:08"))
    (source / "night.jpg").write_bytes(jpeg_with_exif("2012:01:08 02:00:00"))

    both = source / "both.jpg"
    both.write_bytes(jpeg_with_exif(PHOTO_EXIF, comment=b"exif-wins"))
    older = datetime(2001, 5, 5, 6, 7, 8)
    (source / "both.jpg.json").write_text(
        json.dumps({"photoTakenTime": {"timestamp": str(int(older.timestamp()))}}),
        encoding="utf-8",
    )

    recovered = source / "recovered.jpg"
    recovered.write_bytes(jpeg_with_exif("1970:01:01 00:00:00", comment=b"fallthrough"))
    recovered_local = datetime(2012, 4, 4, 1, 2, 3)
    (source / "recovered.jpg.json").write_text(
        json.dumps({"photoTakenTime": {"timestamp": str(int(recovered_local.timestamp()))}}),
        encoding="utf-8",
    )
    touch_tree(source)
