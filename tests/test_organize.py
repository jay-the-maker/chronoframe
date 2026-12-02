# SPDX-License-Identifier: GPL-3.0-or-later
"""Capture-date organizer tests. Timezone is America/Los_Angeles (PST in January)."""

from __future__ import annotations

import csv
import errno
import os
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from chronoframe.copying import discard_partial, hash_file, safe_copy
from chronoframe.index import load_content_index
from chronoframe.dates import (
    _read_quicktime_create_date,
    find_tool,
    interpret_mdls,
    interpret_sips,
    read_regions_datetime_original,
    to_local_naive,
    trustworthy,
)
from chronoframe.naming import compose_filename
from chronoframe.organize import _csv_cell, organize
from tests.library import MTIME, NOW, PHOTO_PREFIX, populate
from tests.media_fixtures import build_quicktime, jpeg_with_exif

REPO = Path(__file__).resolve().parents[1]


def _rows(result, source: Path) -> dict[str, object]:
    found = {}
    for outcome in result.outcomes:
        found[str(Path(outcome.source_path).relative_to(source))] = outcome
    return found


def _dest(outcome, target: Path) -> str:
    if not outcome.destination_path:
        return ""
    return str(Path(outcome.destination_path).relative_to(target))


def _media_files(root: Path) -> list[str]:
    found = []
    for path in root.rglob("*"):
        if path.is_file() and "_admin" not in path.parts and "_chronoframe-logs" not in path.parts:
            found.append(str(path.relative_to(root)))
    return sorted(found)


class ChronoCase(unittest.TestCase):
    def setUp(self) -> None:
        self._old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "America/Los_Angeles"
        time.tzset()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(self._restore_tz)
        self.root = Path(self._tmp.name)

    def _restore_tz(self) -> None:
        if self._old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self._old_tz
        time.tzset()

    def _library(self) -> tuple[Path, Path]:
        source = self.root / "source"
        target = self.root / "target"
        target.mkdir()
        populate(source)
        return source, target

    def test_required_fixture_run(self) -> None:
        source, target = self._library()
        before = {path: path.stat().st_mtime for path in source.rglob("*") if path.is_file()}
        result = organize(
            source,
            target,
            manifest_path=self.root / "manifest.csv",
            log_path=self.root / "organizer.log",
            now=NOW,
        )
        rows = _rows(result, source)

        self.assertEqual(_dest(rows["photo.jpg"], target), f"2012/2012-01-08/{PHOTO_PREFIX} photo.jpg")
        self.assertEqual(rows["photo.jpg"].status, "copied")
        self.assertEqual(rows["photo.jpg"].date_source, "exif:DateTimeOriginal")
        self.assertEqual(rows["photo.jpg"].sha256, hash_file(source / "photo.jpg"))
        copied = target / _dest(rows["photo.jpg"], target)
        self.assertEqual(copied.read_bytes(), (source / "photo.jpg").read_bytes())
        self.assertEqual(hash_file(copied), rows["photo.jpg"].sha256)

        # QuickTime CreateDate is UTC. 21:04:05Z is 13:04:05 in Pacific Standard Time.
        self.assertEqual(_dest(rows["clip.mov"], target), "2012/2012-01-15/2012-01-15T130405 clip.mov")
        self.assertEqual(rows["clip.mov"].date_source, "quicktime:CreateDate")
        self.assertEqual(rows["clip.mov"].status, "copied")

        birthday = "trip/Liz's Birthday_120107225013.jpg"
        self.assertEqual(
            _dest(rows[birthday], target),
            "2012/2012-01-07/2012-01-07T225013 Liz's Birthday_120107225013.jpg",
        )
        self.assertEqual(rows[birthday].date_source, "takeout:photoTakenTime")
        self.assertEqual(rows["trip/Liz's Birthday_120107225013.jpg.json"].status, "skipped_sidecar")
        self.assertFalse(any(path.endswith(".json") and "Birthday" in path for path in _media_files(target)))

        self.assertEqual(_dest(rows["mystery.bin"], target), "_undated/mystery.bin")
        self.assertEqual(rows["mystery.bin"].date_source, "undated")
        self.assertEqual(rows["notes.json"].date_source, "undated")
        self.assertEqual(_dest(rows["notes.json"], target), "_undated/notes.json")

        self.assertEqual(
            _dest(rows["Album/IMG_0001.HEIC"], target),
            "2012/2012-03-04/2012-03-04T153000 IMG_0001.HEIC",
        )
        self.assertEqual(
            _dest(rows["Album/IMG_0001.MOV"], target),
            "2012/2012-03-04/2012-03-04T153000 IMG_0001.MOV",
        )
        self.assertEqual(rows["Album/IMG_0001.HEIC"].date_source, "exif:DateTimeOriginal")
        self.assertEqual(rows["Album/IMG_0001.MOV"].date_source, "paired:exif:DateTimeOriginal")

        self.assertEqual(rows["zz_dup/photo.jpg"].status, "duplicate")
        self.assertEqual(_dest(rows["zz_dup/photo.jpg"], target), _dest(rows["photo.jpg"], target))
        self.assertEqual(rows["zz_alias/vacation.jpg"].status, "duplicate")
        self.assertEqual(_dest(rows["zz_alias/vacation.jpg"], target), _dest(rows["photo.jpg"], target))
        self.assertFalse(any(path.endswith("vacation.jpg") for path in _media_files(target)))
        self.assertEqual(
            _dest(rows["zz_coll/photo.jpg"], target),
            f"2012/2012-01-08/{PHOTO_PREFIX} photo -2.jpg",
        )
        self.assertEqual(
            (target / _dest(rows["zz_coll/photo.jpg"], target)).read_bytes(),
            (source / "zz_coll" / "photo.jpg").read_bytes(),
        )
        self.assertNotEqual(
            (target / _dest(rows["zz_coll/photo.jpg"], target)).read_bytes(),
            (source / "photo.jpg").read_bytes(),
        )

        already = rows["ready/2012-01-08T101307 already.jpg"]
        self.assertEqual(Path(already.destination_path).name, "2012-01-08T101307 already.jpg")
        self.assertEqual(Path(already.destination_path).name.count(PHOTO_PREFIX), 1)

        # 02:00 local must stay on January 8. Treating EXIF as UTC would move it to January 7.
        self.assertEqual(_dest(rows["night.jpg"], target), "2012/2012-01-08/2012-01-08T020000 night.jpg")

        self.assertEqual(rows["epoch.jpg"].date_source, "undated")
        self.assertEqual(rows["future.jpg"].date_source, "undated")
        self.assertIn("rejected=exif:DateTimeOriginal", rows["epoch.jpg"].detail)
        self.assertEqual(rows["misleading.jpg"].date_source, "undated")
        self.assertEqual(_dest(rows["both.jpg"], target), f"2012/2012-01-08/{PHOTO_PREFIX} both.jpg")
        self.assertEqual(
            _dest(rows["recovered.jpg"], target),
            "2012/2012-04-04/2012-04-04T010203 recovered.jpg",
        )
        self.assertEqual(rows["recovered.jpg"].date_source, "takeout:photoTakenTime")

        self.assertFalse((target / "2024").exists())
        self.assertFalse((target / "1970").exists())
        self.assertFalse((target / "1969").exists())
        self.assertFalse((target / "2099").exists())
        self.assertFalse((target / "2001").exists())
        self.assertFalse((target / "Photo").exists())
        for year in (target / "2012").iterdir():
            self.assertFalse((year / "Photo").exists())
            self.assertFalse((year / "Video").exists())
            self.assertFalse((year / "Audio").exists())

        for path, mtime in before.items():
            self.assertTrue(path.exists(), path)
            self.assertEqual(path.stat().st_mtime, mtime)

        with (self.root / "manifest.csv").open(newline="") as handle:
            header = next(csv.reader(handle))
        self.assertEqual(
            header,
            ["source_path", "destination_path", "sha256", "date_source", "status", "detail"],
        )

    def test_dry_run_writes_plan_without_copying(self) -> None:
        source, target = self._library()
        result = organize(
            source,
            target,
            dry_run=True,
            manifest_path=self.root / "dry.csv",
            log_path=self.root / "dry.log",
            now=NOW,
        )
        rows = _rows(result, source)
        self.assertEqual(rows["photo.jpg"].status, "dry_run")
        self.assertEqual(rows["zz_dup/photo.jpg"].status, "duplicate")
        self.assertEqual(rows["zz_alias/vacation.jpg"].status, "duplicate")
        self.assertEqual(_dest(rows["zz_alias/vacation.jpg"], target), _dest(rows["photo.jpg"], target))
        self.assertEqual(rows["clip.mov"].date_source, "quicktime:CreateDate")
        self.assertTrue(rows["photo.jpg"].sha256)
        self.assertEqual(_dest(rows["mystery.bin"], target), "_undated/mystery.bin")
        self.assertEqual(_dest(rows["zz_coll/photo.jpg"], target), f"2012/2012-01-08/{PHOTO_PREFIX} photo -2.jpg")
        self.assertEqual([path.name for path in target.iterdir()], [])
        text = (self.root / "dry.csv").read_text(encoding="utf-8")
        self.assertIn("dry_run", text)
        self.assertIn("quicktime:CreateDate", text)
        self.assertIn("takeout:photoTakenTime", text)
        self.assertIn(",duplicate,", text)

    def test_second_run_skips_without_touching_destination(self) -> None:
        source, target = self._library()
        first = organize(source, target, manifest_path=self.root / "a.csv", log_path=self.root / "a.log", now=NOW)
        photo = Path(_rows(first, source)["photo.jpg"].destination_path)
        inode = photo.stat().st_ino
        mtime = photo.stat().st_mtime
        body = photo.read_bytes()
        second = organize(source, target, manifest_path=self.root / "b.csv", log_path=self.root / "b.log", now=NOW)
        self.assertEqual(photo.stat().st_ino, inode)
        self.assertEqual(photo.stat().st_mtime, mtime)
        self.assertEqual(photo.read_bytes(), body)
        self.assertNotIn("copied", {outcome.status for outcome in second.outcomes})
        self.assertIn("duplicate", {outcome.status for outcome in second.outcomes})

    def test_refile_of_copies_still_uses_capture_date(self) -> None:
        source, target = self._library()
        organize(source, target, manifest_path=self.root / "a.csv", log_path=self.root / "a.log", now=NOW)
        again = self.root / "again"
        again.mkdir()
        organize(target, again, manifest_path=self.root / "b.csv", log_path=self.root / "b.log", now=NOW)
        self.assertTrue((again / "2012" / "2012-01-08" / f"{PHOTO_PREFIX} photo.jpg").is_file())
        self.assertFalse((again / "2024").exists())
        self.assertFalse((again / "2026").exists())
        self.assertTrue((target / "2012" / "2012-01-08" / f"{PHOTO_PREFIX} photo.jpg").is_file())

    def test_failure_continues(self) -> None:
        source, target = self._library()

        def flaky(src: Path, dst: Path, digest: str) -> None:
            if src.name == "mystery.bin":
                raise OSError("simulated disk failure")
            safe_copy(src, dst, digest)

        result = organize(
            source,
            target,
            manifest_path=self.root / "manifest.csv",
            log_path=self.root / "organizer.log",
            now=NOW,
            copier=flaky,
        )
        rows = _rows(result, source)
        self.assertEqual(rows["mystery.bin"].status, "failed")
        self.assertIn("simulated disk failure", rows["mystery.bin"].detail)
        self.assertEqual(rows["photo.jpg"].status, "copied")
        self.assertTrue((target / "2012" / "2012-01-08" / f"{PHOTO_PREFIX} photo.jpg").is_file())
        self.assertTrue((source / "mystery.bin").is_file())
        log = (self.root / "organizer.log").read_text(encoding="utf-8")
        self.assertIn("mystery.bin", log)
        self.assertIn("photo.jpg", log)

    def test_does_not_follow_symlink_or_planted_directory(self) -> None:
        source, target = self._library()
        secret = self.root / "secret"
        secret.write_bytes(b"TOP-SECRET-BYTES")
        (source / "link.jpg").symlink_to(secret)
        outside = self.root / "outside"
        outside.mkdir()
        (target / "2012").symlink_to(outside, target_is_directory=True)
        result = organize(
            source,
            target,
            manifest_path=self.root / "manifest.csv",
            log_path=self.root / "organizer.log",
            now=NOW,
        )
        rows = _rows(result, source)
        self.assertEqual(rows["link.jpg"].status, "skipped_symlink")
        self.assertEqual(rows["link.jpg"].sha256, "")
        self.assertEqual(rows["photo.jpg"].status, "failed")
        self.assertTrue(
            "symlink" in rows["photo.jpg"].detail or "not in the subpath" in rows["photo.jpg"].detail
        )
        self.assertEqual(list(outside.iterdir()), [])
        for path in target.rglob("*"):
            if path.is_file() and not path.is_symlink():
                self.assertNotIn(b"TOP-SECRET-BYTES", path.read_bytes())

    def test_safe_copy_verifies_and_does_not_overwrite(self) -> None:
        src = self.root / "src.bin"
        other = self.root / "other.bin"
        dst = self.root / "dst.bin"
        src.write_bytes(b"abc")
        other.write_bytes(b"xyz")
        safe_copy(src, dst, hash_file(src))
        self.assertEqual(dst.read_bytes(), b"abc")
        self.assertEqual(list(self.root.glob(".chronoframe-partial-*")), [])
        inode = dst.stat().st_ino
        with self.assertRaises(FileExistsError):
            safe_copy(other, dst, hash_file(other))
        self.assertEqual(dst.stat().st_ino, inode)
        self.assertEqual(dst.read_bytes(), b"abc")
        with self.assertRaises(RuntimeError):
            discard_partial(dst)

    def test_long_utf8_name_is_at_most_255_bytes(self) -> None:
        when = datetime(2012, 1, 8, 10, 13, 7)
        original = ("い" * 120) + ".jpg"
        composed = compose_filename(original, when, None)
        collided = compose_filename(original, when, 2)
        self.assertLessEqual(len(composed.encode("utf-8")), 255)
        self.assertLessEqual(len(collided.encode("utf-8")), 255)
        self.assertTrue(composed.startswith(f"{PHOTO_PREFIX} "))
        self.assertTrue(composed.endswith(".jpg"))
        self.assertTrue(collided.endswith(" -2.jpg"))
        self.assertFalse(composed.startswith(f"{PHOTO_PREFIX} {PHOTO_PREFIX}"))

        # 80 characters fit in a source name; the timestamp prefix pushes it past 255 bytes.
        stored = ("い" * 80) + ".jpg"
        self.assertLessEqual(len(stored.encode("utf-8")), 255)
        self.assertGreater(len((f"{PHOTO_PREFIX} " + stored).encode("utf-8")), 255)
        source = self.root / "source"
        target = self.root / "target"
        source.mkdir()
        target.mkdir()
        (source / stored).write_bytes(jpeg_with_exif("2012:01:08 10:13:07"))
        result = organize(
            source,
            target,
            manifest_path=self.root / "manifest.csv",
            log_path=self.root / "log.txt",
            now=NOW,
        )
        name = Path(result.outcomes[0].destination_path).name
        self.assertLessEqual(len(name.encode("utf-8")), 255)
        self.assertTrue((target / "2012" / "2012-01-08" / name).is_file())

    def test_existing_prefix_is_not_stacked(self) -> None:
        when = datetime(2012, 1, 8, 10, 13, 7)
        self.assertEqual(compose_filename(f"{PHOTO_PREFIX} already.jpg", when, None), f"{PHOTO_PREFIX} already.jpg")
        self.assertEqual(compose_filename("2099-01-01T000000 old.jpg", when, None), "2099-01-01T000000 old.jpg")
        self.assertEqual(compose_filename("photo.jpg", when, 3), f"{PHOTO_PREFIX} photo -3.jpg")

    def test_quicktime_and_tiff_parsers(self) -> None:
        utc = datetime(2012, 1, 15, 21, 4, 5, tzinfo=timezone.utc)
        clip = self.root / "clip.3gp"
        clip.write_bytes(build_quicktime(utc, brand=b"3gp4"))
        found = _read_quicktime_create_date(clip)
        self.assertIsNotNone(found)
        assert found is not None
        self.assertEqual(to_local_naive(found), datetime(2012, 1, 15, 13, 4, 5))
        unset = self.root / "unset.mov"
        unset.write_bytes(build_quicktime(None))
        self.assertIsNone(_read_quicktime_create_date(unset))

        for order in ("II", "MM"):
            raw = jpeg_with_exif("2012:01:08 10:13:07", byte_order=order, file_datetime="1970:01:01 00:00:00")
            self.assertEqual(read_regions_datetime_original(raw, jpeg=True), "2012:01:08 10:13:07")
        misleading = jpeg_with_exif(None, file_datetime="2012:05:05 06:07:08")
        self.assertIsNone(read_regions_datetime_original(misleading, jpeg=True))

    def test_trustworthy_calendar_rules(self) -> None:
        self.assertFalse(trustworthy(datetime(1904, 6, 15), NOW))
        self.assertFalse(trustworthy(datetime(1970, 1, 1), NOW))
        self.assertFalse(trustworthy(datetime(1969, 12, 31, 16, 0, 0), NOW))
        self.assertTrue(trustworthy(datetime(1971, 1, 1), NOW))
        self.assertTrue(trustworthy(datetime(1955, 6, 1), NOW))
        self.assertFalse(trustworthy(datetime(1899, 12, 31), NOW))
        self.assertFalse(trustworthy(NOW + timedelta(hours=25), NOW))
        self.assertTrue(trustworthy(NOW + timedelta(hours=23), NOW))

    def test_mdls_and_sips_trust_file_time_only_as_a_negative_check(self) -> None:
        metadata = "\n".join(
            [
                "kMDItemContentCreationDate = 2012-01-08 18:13:07 +0000",
                "kMDItemFSCreationDate      = 2024-02-17 15:30:00 +0000",
                "kMDItemFSContentChangeDate = 2024-02-17 15:30:00 +0000",
            ]
        )
        decision = interpret_mdls(metadata, now=NOW)
        self.assertEqual(decision.when, datetime(2012, 1, 8, 10, 13, 7))
        self.assertEqual(decision.source, "mdls:kMDItemContentCreationDate")

        echo = "\n".join(
            [
                "kMDItemContentCreationDate = 2024-02-17 23:30:00 +0000",
                "kMDItemFSCreationDate      = 2024-02-17 23:30:00 +0000",
                "kMDItemFSContentChangeDate = 2024-02-17 23:30:00 +0000",
            ]
        )
        echoed = interpret_mdls(echo, now=NOW)
        self.assertIsNone(echoed.when)
        self.assertIn("not-metadata", echoed.detail)

        epoch = "\n".join(
            [
                "kMDItemContentCreationDate = 1970-01-01 00:00:00 +0000",
                "kMDItemFSCreationDate      = 2024-02-17 15:30:00 +0000",
                "kMDItemFSContentChangeDate = 2024-02-17 15:30:00 +0000",
            ]
        )
        self.assertIsNone(interpret_mdls(epoch, now=NOW).when)

        birth = MTIME.timestamp()

        class Times:
            st_mtime = birth
            st_ctime = birth
            st_birthtime = birth

        trusted = interpret_sips("2012:01:08 10:13:07", Times(), now=NOW)  # type: ignore[arg-type]
        self.assertEqual(trusted.when, datetime(2012, 1, 8, 10, 13, 7))
        echoed_sips = interpret_sips("2024:02:17 15:30:00", Times(), now=NOW)  # type: ignore[arg-type]
        self.assertIsNone(echoed_sips.when)

        class NoBirth:
            st_mtime = birth
            st_ctime = birth

        self.assertIsNone(interpret_sips("2012:01:08 10:13:07", NoBirth(), now=NOW).when)  # type: ignore[arg-type]

    @unittest.skipUnless(find_tool("exiftool"), "exiftool not installed")
    def test_exiftool_is_preferred_when_present(self) -> None:
        source, target = self._library()
        result = organize(
            source,
            target,
            manifest_path=self.root / "manifest.csv",
            log_path=self.root / "organizer.log",
            now=NOW,
        )
        rows = _rows(result, source)
        self.assertEqual(_dest(rows["photo.jpg"], target), f"2012/2012-01-08/{PHOTO_PREFIX} photo.jpg")
        self.assertIn("reader=exiftool", rows["photo.jpg"].detail)
        self.assertEqual(_dest(rows["clip.mov"], target), "2012/2012-01-15/2012-01-15T130405 clip.mov")
        self.assertIn("reader=exiftool", rows["clip.mov"].detail)
        self.assertEqual(rows["clip.mov"].date_source, "quicktime:CreateDate")
        # The synthetic HEIC is not a real HEIC container. ExifTool skips it and the builtin reader supplies the date.
        self.assertIn("reader=builtin", rows["Album/IMG_0001.HEIC"].detail)
        self.assertEqual(rows["Album/IMG_0001.MOV"].date_source, "paired:exif:DateTimeOriginal")

    def test_same_bytes_under_a_different_name_anywhere_in_the_target(self) -> None:
        source = self.root / "source"
        target = self.root / "target"
        source.mkdir()
        target.mkdir()
        photo = jpeg_with_exif("2012:01:08 10:13:07", comment=b"shared")
        (source / "photo.jpg").write_bytes(photo)
        (source / "album").mkdir()
        (source / "album" / "vacation.jpg").write_bytes(photo)
        handmade = target / "loose" / "handmade.jpg"
        handmade.parent.mkdir(parents=True)
        handmade.write_bytes(photo)

        result = organize(
            source,
            target,
            manifest_path=self.root / "manifest.csv",
            log_path=self.root / "organizer.log",
            now=NOW,
        )
        rows = _rows(result, source)
        handmade_path = str(handmade.absolute())
        self.assertEqual(rows["photo.jpg"].status, "duplicate")
        self.assertEqual(rows["photo.jpg"].destination_path, handmade_path)
        self.assertEqual(rows["album/vacation.jpg"].status, "duplicate")
        self.assertEqual(rows["album/vacation.jpg"].destination_path, handmade_path)
        self.assertFalse((target / "2012").exists())
        self.assertTrue((target / "_admin" / "chronoframe" / "content-index.json").is_file())

        warmed = load_content_index(target)
        self.assertEqual(warmed.files_hashed, 0)
        self.assertEqual(warmed.find(hash_file(handmade)), handmade.absolute())

        # A prior manifest supplies the hash, so deleting the cache must not cause a rehash.
        (target / "_admin" / "chronoframe" / "content-index.json").unlink()
        seed = target / "_admin" / "chronoframe" / "seed"
        seed.mkdir()
        (seed / "manifest.csv").write_text(
            "source_path,destination_path,sha256,date_source,status,detail\n"
            f"seed,{handmade_path},{hash_file(handmade)},exif:DateTimeOriginal,copied,seed\n",
            encoding="utf-8",
        )
        calls: list[Path] = []

        def counting(path: Path) -> str:
            calls.append(path)
            return hash_file(path)

        indexed = load_content_index(target, hasher=counting)
        self.assertEqual(calls, [])
        self.assertEqual(indexed.find(hash_file(handmade)), handmade.absolute())

    def test_stale_manifest_hash_is_rehashed_before_skip(self) -> None:
        source, target = self._one_photo()
        original = (source / "photo.jpg").read_bytes()
        first = organize(source, target, now=NOW)
        dest = Path(_rows(first, source)["photo.jpg"].destination_path)
        self.assertEqual(dest.read_bytes(), original)
        dest.write_bytes(b"replaced-with-different-bytes")
        second = organize(source, target, now=NOW)
        row = _rows(second, source)["photo.jpg"]
        self.assertEqual(row.status, "copied")
        self.assertNotEqual(dest.read_bytes(), original)
        self.assertTrue(self._target_has_bytes(target, original))

    def test_failed_and_dry_run_manifests_are_not_evidence(self) -> None:
        source, target = self._one_photo()
        photo = (source / "photo.jpg").read_bytes()
        decoy = target / "loose" / "mystery.bin"
        decoy.parent.mkdir(parents=True)
        decoy.write_bytes(b"not-the-photo")
        manifest_dir = target / "_admin" / "chronoframe" / "runs" / "seed"
        manifest_dir.mkdir(parents=True)
        (manifest_dir / "manifest.csv").write_text(
            "source_path,destination_path,sha256,date_source,status,detail\n"
            f"seed,{decoy.resolve()},{hash_file(source / 'photo.jpg')},exif:DateTimeOriginal,failed,planted\n"
            f"seed2,{decoy.resolve()},{hash_file(source / 'photo.jpg')},exif:DateTimeOriginal,dry_run,planted\n",
            encoding="utf-8",
        )
        result = organize(
            source,
            target,
            manifest_path=self.root / "manifest.csv",
            log_path=self.root / "organizer.log",
            now=NOW,
        )
        row = _rows(result, source)["photo.jpg"]
        self.assertEqual(row.status, "copied")
        self.assertNotEqual(row.destination_path, str(decoy.resolve()))
        self.assertEqual(Path(row.destination_path).read_bytes(), photo)

        # A real dry-run writes dry-run.csv. Planting bytes at its planned path must not block ingest.
        fresh_source, fresh_target = self._one_photo(prefix="fresh")
        fresh_bytes = (fresh_source / "photo.jpg").read_bytes()
        dry = organize(fresh_source, fresh_target, dry_run=True, now=NOW)
        planned = Path(_rows(dry, fresh_source)["photo.jpg"].destination_path)
        planned.parent.mkdir(parents=True, exist_ok=True)
        planned.write_bytes(b"planted-over-a-dry-run-plan")
        real = organize(fresh_source, fresh_target, now=NOW)
        copied = _rows(real, fresh_source)["photo.jpg"]
        self.assertEqual(copied.status, "copied")
        self.assertEqual(planned.read_bytes(), b"planted-over-a-dry-run-plan")
        self.assertTrue(self._target_has_bytes(fresh_target, fresh_bytes))
        self.assertTrue(dry.manifest_path.name == "dry-run.csv")
        self.assertTrue((dry.manifest_path.parent / "dry-run").is_file())

    def test_same_size_preserved_mtime_cache_is_rehashed(self) -> None:
        source = self.root / "source"
        target = self.root / "target"
        source.mkdir()
        target.mkdir()
        old = b"A" * 64
        new = b"B" * 64
        self.assertEqual(len(old), len(new))
        cached = target / "loose" / "x.bin"
        cached.parent.mkdir()
        cached.write_bytes(old)
        stamped = cached.stat().st_mtime_ns
        load_content_index(target).save()
        cached.write_bytes(new)
        os.utime(cached, ns=(stamped, stamped))
        self.assertEqual(cached.stat().st_mtime_ns, stamped)
        (source / "old.bin").write_bytes(old)
        result = organize(
            source,
            target,
            manifest_path=self.root / "manifest.csv",
            log_path=self.root / "organizer.log",
            now=NOW,
        )
        row = _rows(result, source)["old.bin"]
        self.assertEqual(row.status, "copied")
        self.assertEqual(Path(row.destination_path).read_bytes(), old)
        self.assertEqual(cached.read_bytes(), new)

    def test_case_and_normalization_collisions_get_a_suffix(self) -> None:
        source = self.root / "source"
        target = self.root / "target"
        source.mkdir()
        target.mkdir()
        (source / "photo.jpg").write_bytes(jpeg_with_exif("2012:01:08 10:13:07", comment=b"lower"))
        (source / "Photo.JPG").write_bytes(jpeg_with_exif("2012:01:08 10:13:07", comment=b"upper"))
        nfc = "caf\u00e9.jpg"
        nfd = unicodedata.normalize("NFD", nfc)
        (source / nfc).write_bytes(jpeg_with_exif("2012:04:04 01:02:03", comment=b"nfc"))
        (source / nfd).write_bytes(jpeg_with_exif("2012:04:04 01:02:03", comment=b"nfd"))
        result = organize(
            source,
            target,
            manifest_path=self.root / "manifest.csv",
            log_path=self.root / "organizer.log",
            now=NOW,
        )
        names = _media_files(target)
        self.assertTrue(any(" -2" in name for name in names))
        self.assertEqual(len(names), 4)
        self.assertNotIn("failed", {outcome.status for outcome in result.outcomes})

    def test_symlink_target_inside_source_is_not_reingested(self) -> None:
        source = self.root / "source"
        keep = source / "keep"
        output = source / "output"
        keep.mkdir(parents=True)
        output.mkdir()
        (keep / "photo.jpg").write_bytes(jpeg_with_exif("2012:01:08 10:13:07"))
        (output / "old.bin").write_bytes(b"already-there")
        alias = self.root / "alias"
        alias.symlink_to(output, target_is_directory=True)
        organize(
            source,
            alias,
            manifest_path=self.root / "manifest.csv",
            log_path=self.root / "organizer.log",
            now=NOW,
        )
        self.assertEqual((output / "old.bin").read_bytes(), b"already-there")
        self.assertFalse((output / "_undated" / "old.bin").exists())
        self.assertTrue(any("photo.jpg" in path.name for path in output.rglob("*") if path.is_file()))

    def test_two_runs_in_the_same_second_get_distinct_directories(self) -> None:
        source, target = self._one_photo()
        first = organize(source, target, now=NOW)
        second = organize(source, target, now=NOW)
        self.assertNotEqual(first.manifest_path, second.manifest_path)
        self.assertTrue(first.manifest_path.is_file())
        self.assertTrue(second.manifest_path.is_file())
        self.assertEqual(first.manifest_path.parent.parent, target / "_admin" / "chronoframe" / "runs")

    def test_index_temp_name_is_not_the_pid(self) -> None:
        target = self.root / "target"
        target.mkdir()
        admin = target / "_admin" / "chronoframe"
        admin.mkdir(parents=True)
        leftover = admin / f".chronoframe-partial-index-{os.getpid()}"
        leftover.write_bytes(b"stale")
        (target / "x.bin").write_bytes(b"abc")
        load_content_index(target).save()
        self.assertTrue((admin / "content-index.json").is_file())
        self.assertTrue(leftover.is_file())

    def test_filesystem_without_hard_links_renames_a_verified_temp(self) -> None:
        src = self.root / "src.bin"
        dst = self.root / "dst.bin"
        src.write_bytes(b"verified-bytes")
        real_link = os.link

        def no_links(*_args, **_kwargs):
            raise OSError(errno.EOPNOTSUPP, "no links")

        os.link = no_links
        try:
            safe_copy(src, dst, hash_file(src))
        finally:
            os.link = real_link
        self.assertEqual(dst.read_bytes(), b"verified-bytes")
        self.assertEqual(list(self.root.glob(".chronoframe-partial-*")), [])

    def _one_photo(self, prefix: str = "shot") -> tuple[Path, Path]:
        source = self.root / f"{prefix}-source"
        target = self.root / f"{prefix}-target"
        source.mkdir()
        target.mkdir()
        (source / "photo.jpg").write_bytes(jpeg_with_exif("2012:01:08 10:13:07", comment=prefix.encode()))
        return source, target

    def _target_has_bytes(self, target: Path, payload: bytes) -> bool:
        for path in target.rglob("*"):
            if not path.is_file() or path.is_symlink():
                continue
            if "_admin" in path.parts or "_chronoframe-logs" in path.parts:
                continue
            if path.read_bytes() == payload:
                return True
        return False

    def test_cli_dry_run_and_refuses_same_directory(self) -> None:
        source, target = self._library()
        manifest = self.root / "manifest.csv"
        log = self.root / "organizer.log"
        env = os.environ.copy()
        env["TZ"] = "America/Los_Angeles"
        dry = subprocess.run(
            [
                sys.executable,
                "-m",
                "chronoframe",
                "--source",
                str(source),
                "--target",
                str(target),
                "--dry-run",
                "--manifest",
                str(manifest),
                "--log",
                str(log),
            ],
            cwd=REPO,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("No files were copied", dry.stdout)
        self.assertEqual(list(target.iterdir()), [])

        same = subprocess.run(
            [sys.executable, "-m", "chronoframe", "--source", str(source), "--target", str(source)],
            cwd=REPO,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(same.returncode, 2)
        self.assertIn("different directories", same.stderr)

    def test_package_does_not_use_birth_time_format(self) -> None:
        package = "\n".join(path.read_text(encoding="utf-8") for path in (REPO / "chronoframe").glob("*.py"))
        script = (REPO / "mac applescript file organizer.scpt").read_text(encoding="utf-8")
        self.assertNotIn("%SB", package)
        self.assertNotIn("%SB", script)
        self.assertNotIn("rsync", script)
        self.assertIn("python3 -m chronoframe", script)
        self.assertEqual(_csv_cell("=cmd"), "'=cmd")
        self.assertEqual(_csv_cell("/tmp/photo.jpg"), "/tmp/photo.jpg")

    def test_partial_file_mode_is_regular(self) -> None:
        src = self.root / "src.bin"
        dst = self.root / "nested" / "dst.bin"
        src.write_bytes(b"hello")
        dst.parent.mkdir()
        safe_copy(src, dst, hash_file(src))
        self.assertTrue(stat.S_ISREG(dst.stat().st_mode))
        self.assertFalse(dst.is_symlink())


if __name__ == "__main__":
    unittest.main()
