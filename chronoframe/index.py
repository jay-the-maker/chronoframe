# SPDX-License-Identifier: GPL-3.0-or-later
"""sha256 index of a target tree.

Known copies come from earlier ``_chronoframe-logs`` manifests. Files that no
manifest mentions are hashed. The result is cached so a later run stats files
instead of reading them again.
"""

from __future__ import annotations

import csv
import json
import os
from pathlib import Path

from chronoframe.copying import hash_file

LOG_DIR_NAME = "_chronoframe-logs"
CACHE_NAME = "content-index.json"
_VERSION = 1


class ContentIndex:
    """Map of sha256 hex digest to the first existing path that has those bytes."""

    def __init__(
        self,
        target: Path,
        by_hash: dict[str, Path],
        file_records: dict[str, dict],
        manifest_sig: dict[str, dict],
        files_hashed: int,
    ) -> None:
        self.target = target
        self.by_hash = by_hash
        self.file_records = file_records
        self.manifest_sig = manifest_sig
        self.files_hashed = files_hashed

    def find(self, digest: str) -> Path | None:
        return self.by_hash.get(digest.lower())

    def remember(self, digest: str, path: Path) -> None:
        """Record a copy from this run. The first path for a hash is kept."""
        digest = digest.lower()
        self.by_hash.setdefault(digest, path)
        if path.is_symlink() or not path.is_file() or not _within(path, self.target):
            return
        info = path.stat()
        self.file_records[str(path.absolute())] = {
            "sha256": digest,
            "size": info.st_size,
            "mtime_ns": _mtime_ns(info),
            "from_manifest": False,
        }

    def save(self) -> None:
        """Write the cache. Manifest rows are re-statted so the next run can reuse them."""
        if (self.target / LOG_DIR_NAME).is_symlink():
            return
        manifests = _manifest_files(self.target)
        self.manifest_sig = _manifest_signature(manifests)
        if not self.file_records and not self.manifest_sig:
            return
        _write_cache(
            self.target / LOG_DIR_NAME / CACHE_NAME,
            self.target,
            {"version": _VERSION, "manifests": self.manifest_sig, "files": self.file_records},
        )


def load_content_index(target: Path, *, hasher=hash_file) -> ContentIndex:
    """Build the target's content index, reusing the on-disk cache when it still matches."""
    cache = _read_cache(target / LOG_DIR_NAME / CACHE_NAME)
    manifests = _manifest_files(target)
    signature = _manifest_signature(manifests)
    cached_files = cache.get("files", {}) if cache else {}
    manifests_unchanged = bool(cache) and cache.get("manifests") == signature

    covered: dict[str, str] = {}
    if manifests_unchanged:
        for path_str, info in cached_files.items():
            if not isinstance(info, dict) or not info.get("from_manifest"):
                continue
            digest = str(info.get("sha256", "")).lower()
            path = Path(path_str)
            if _valid_sha(digest) and _within(path, target) and _regular_file(path):
                covered[str(path.absolute())] = digest
    else:
        covered = _hashes_from_manifests(manifests, target)

    by_hash: dict[str, Path] = {}
    file_records: dict[str, dict] = {}
    for path_str in sorted(covered):
        path = Path(path_str)
        digest = covered[path_str]
        try:
            info = path.stat()
        except OSError:
            continue
        by_hash.setdefault(digest, path)
        file_records[path_str] = {
            "sha256": digest,
            "size": info.st_size,
            "mtime_ns": _mtime_ns(info),
            "from_manifest": True,
        }

    hashed = 0
    for path in _iter_media_files(target):
        key = str(path.absolute())
        if key in covered:
            continue
        info = path.stat()
        size = info.st_size
        mtime_ns = _mtime_ns(info)
        previous = cached_files.get(key)
        digest = ""
        if (
            isinstance(previous, dict)
            and previous.get("size") == size
            and previous.get("mtime_ns") == mtime_ns
            and _valid_sha(str(previous.get("sha256", "")).lower())
        ):
            digest = str(previous["sha256"]).lower()
        else:
            digest = hasher(path).lower()
            hashed += 1
        by_hash.setdefault(digest, path)
        file_records[key] = {
            "sha256": digest,
            "size": size,
            "mtime_ns": mtime_ns,
            "from_manifest": False,
        }

    return ContentIndex(target, by_hash, file_records, signature, hashed)


def _iter_media_files(target: Path):
    for dirpath, dirnames, filenames in os.walk(target, followlinks=False):
        current = Path(dirpath)
        kept = []
        for name in list(dirnames):
            if name == LOG_DIR_NAME:
                continue
            child = current / name
            if child.is_symlink():
                continue
            kept.append(name)
        dirnames[:] = kept
        for name in filenames:
            if name.startswith(".chronoframe-partial-"):
                continue
            path = current / name
            if _regular_file(path):
                yield path


def _manifest_files(target: Path) -> list[Path]:
    log_dir = target / LOG_DIR_NAME
    if not log_dir.is_dir() or log_dir.is_symlink():
        return []
    found = []
    for dirpath, dirnames, filenames in os.walk(log_dir, followlinks=False):
        current = Path(dirpath)
        dirnames[:] = [name for name in dirnames if not (current / name).is_symlink()]
        for name in filenames:
            if name != "manifest.csv":
                continue
            path = current / name
            if _regular_file(path):
                found.append(path)
    return sorted(found, key=lambda path: str(path))


def _hashes_from_manifests(manifests: list[Path], target: Path) -> dict[str, str]:
    """Path to sha256 for destination files that still exist. Later manifests win per path."""
    found: dict[str, str] = {}
    for manifest in manifests:
        try:
            with manifest.open(newline="", encoding="utf-8") as handle:
                for row in csv.DictReader(handle):
                    if not isinstance(row, dict):
                        continue
                    digest = str(row.get("sha256") or "").strip().lower()
                    dest = str(row.get("destination_path") or "").strip()
                    if not _valid_sha(digest) or not dest:
                        continue
                    path = Path(dest)
                    if not path.is_absolute() or not _within(path, target) or not _regular_file(path):
                        continue
                    found[str(path.absolute())] = digest
        except OSError:
            continue
    return found


def _manifest_signature(manifests: list[Path]) -> dict[str, dict]:
    signature = {}
    for path in manifests:
        try:
            info = path.stat()
        except OSError:
            continue
        signature[str(path.absolute())] = {"size": info.st_size, "mtime_ns": _mtime_ns(info)}
    return signature


def _read_cache(path: Path) -> dict | None:
    if not _regular_file(path):
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or data.get("version") != _VERSION:
        return None
    if not isinstance(data.get("files"), dict) or not isinstance(data.get("manifests"), dict):
        return None
    return data


def _write_cache(path: Path, target: Path, payload: dict) -> None:
    log_dir = target / LOG_DIR_NAME
    if log_dir.is_symlink():
        return
    if log_dir.exists() and not log_dir.is_dir():
        return
    log_dir.mkdir(mode=0o755, exist_ok=True)
    temporary = log_dir / f".chronoframe-partial-index-{os.getpid()}"
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    try:
        view = memoryview(encoded)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError("short write")
            view = view[written:]
        os.fsync(fd)
    except Exception:
        os.close(fd)
        if temporary.name.startswith(".chronoframe-partial-") and _regular_file(temporary):
            os.unlink(temporary)
        raise
    os.close(fd)
    os.replace(temporary, path)


def _regular_file(path: Path) -> bool:
    try:
        if path.is_symlink() or not path.is_file():
            return False
    except OSError:
        return False
    return True


def _within(child: Path, parent: Path) -> bool:
    try:
        child.absolute().relative_to(parent.absolute())
    except ValueError:
        return False
    return True


def _mtime_ns(info: os.stat_result) -> int:
    return int(getattr(info, "st_mtime_ns", int(info.st_mtime * 1_000_000_000)))


def _valid_sha(value: str) -> bool:
    return len(value) == 64 and all(character in "0123456789abcdef" for character in value)
