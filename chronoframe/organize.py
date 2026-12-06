# SPDX-License-Identifier: GPL-3.0-or-later
"""Plan and copy a tree into YYYY/YYYY-MM-DD/YYYY-MM-DDTHHMMSS name."""

from __future__ import annotations

import csv
import logging
import os
import re
import secrets
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from chronoframe.copying import hash_file, safe_copy
from chronoframe.dates import DateDecision, decide_date, exiftool_records, looks_like_takeout
from chronoframe.index import load_content_index
from chronoframe.naming import compose_filename, destination_directory, split_ext

logger = logging.getLogger("chronoframe")

MANIFEST_COLUMNS = [
    "source_path",
    "destination_path",
    "sha256",
    "date_source",
    "status",
    "detail",
]


@dataclass
class Outcome:
    source_path: str
    destination_path: str
    sha256: str
    date_source: str
    status: str
    detail: str


@dataclass
class RunResult:
    outcomes: list[Outcome]
    manifest_path: Path
    log_path: Path
    dry_run: bool


@dataclass
class _Item:
    source: Path
    when: datetime | None
    date_source: str
    detail: str
    content_id: str | None = None
    sidecars: list[Path] = field(default_factory=list)
    paired: bool = False


class _Manifest:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        self._handle = os.fdopen(fd, "w", encoding="utf-8", newline="")
        self._writer = csv.writer(self._handle, lineterminator="\n")
        self._writer.writerow(MANIFEST_COLUMNS)
        self._handle.flush()

    def add(self, outcome: Outcome) -> None:
        self._writer.writerow(
            [
                _csv_cell(outcome.source_path),
                _csv_cell(outcome.destination_path),
                _csv_cell(outcome.sha256),
                _csv_cell(outcome.date_source),
                _csv_cell(outcome.status),
                _csv_cell(outcome.detail),
            ]
        )
        self._handle.flush()

    def close(self) -> None:
        self._handle.close()


def organize(
    source: Path | str,
    target: Path | str,
    *,
    dry_run: bool = False,
    manifest_path: Path | str | None = None,
    log_path: Path | str | None = None,
    now: datetime | None = None,
    copier=None,
) -> RunResult:
    """Copy ``source`` into ``target`` by capture date.

    A file that fails is logged and skipped. The run continues. ``copier`` is
    the verified copy function; tests pass a stand-in to simulate a write error.
    """
    source_path = Path(source)
    target_path = Path(target)
    _validate_roots(source_path, target_path)
    clock = _local_now(now)
    manifest, log_file = _open_outputs(target_path, manifest_path, log_path, dry_run)
    copy = copier or safe_copy
    index = None
    outcomes: list[Outcome] = []

    def record(outcome: Outcome) -> None:
        outcomes.append(outcome)
        manifest.add(outcome)
        logger.info(
            "%s %s -> %s [%s] %s",
            outcome.status,
            outcome.source_path,
            outcome.destination_path,
            outcome.date_source,
            outcome.detail,
        )

    try:
        index = load_content_index(target_path)
        files, symlinks, walk_errors = _collect(source_path, target_path)
        for path, message in walk_errors:
            record(_failed(path, message))
        for link in symlinks:
            record(Outcome(str(link.absolute()), "", "", "", "skipped_symlink", "symlink not followed"))
        primaries, sidecars = _associate_sidecars(files)
        records = exiftool_records(primaries)
        items = [_make_item(path, records, sidecars.get(path, []), clock) for path in primaries]
        _apply_live_pairs(items)
        items.sort(key=lambda item: str(item.source.absolute()))
        planned: dict[Path, dict[str, str]] = defaultdict(dict)
        for item in items:
            try:
                rows = _sidecar_rows(item)
                rows.append(_process_item(item, target_path, planned, dry_run, copy, index))
            except Exception as exc:
                logger.error("failed %s: %s", item.source, exc)
                rows = [_failed(item.source, f"{type(exc).__name__}: {exc}", item.date_source, item.detail)]
            for outcome in rows:
                record(outcome)
    finally:
        manifest.close()
        if index is not None:
            try:
                index.save()
            except OSError as exc:
                logger.warning("could not save content index: %s", exc)
        for attached in list(logger.handlers):
            attached.close()
            logger.removeHandler(attached)
    return RunResult(outcomes, manifest_path=manifest.path, log_path=log_file, dry_run=dry_run)


def format_summary(result: RunResult) -> str:
    counts = Counter(outcome.status for outcome in result.outcomes)
    undated = sum(
        1
        for outcome in result.outcomes
        if outcome.date_source == "undated" and outcome.status in {"copied", "dry_run", "duplicate"}
    )
    failed = counts.get("failed", 0)
    if result.dry_run:
        lines = ["ChronoFrame dry-run finished. No files were copied."]
    elif failed:
        lines = [f"ChronoFrame finished with {failed} failed file(s)."]
    else:
        lines = ["ChronoFrame finished."]
    lines.extend(
        [
            f"Copied: {counts.get('copied', 0)}",
            f"Duplicates: {counts.get('duplicate', 0)}",
            f"Dry-run planned: {counts.get('dry_run', 0)}",
            f"Undated: {undated}",
            f"Failed: {failed}",
        ]
    )
    if counts.get("skipped_sidecar"):
        lines.append(f"Skipped sidecars: {counts['skipped_sidecar']}")
    if counts.get("skipped_symlink"):
        lines.append(f"Skipped symlinks: {counts['skipped_symlink']}")
    lines.append(f"Manifest: {result.manifest_path}")
    lines.append(f"Log: {result.log_path}")
    return "\n".join(lines) + "\n"


def _validate_roots(source: Path, target: Path) -> None:
    if not source.is_dir():
        raise ValueError(f"source is not a directory: {source}")
    if not target.is_dir():
        raise ValueError(f"target is not a directory: {target}")
    try:
        same = os.path.samefile(source, target)
    except OSError:
        same = False
    if same or _real(source) == _real(target):
        raise ValueError("source and target must be different directories")


def _local_now(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now().replace(microsecond=0)
    if now.tzinfo is not None:
        return now.astimezone().replace(tzinfo=None, microsecond=0)
    return now.replace(microsecond=0)


def _open_outputs(target: Path, manifest_path: Path | str | None, log_path: Path | str | None, dry_run: bool):
    if manifest_path is None or log_path is None:
        run_dir = _unique_run_dir(target)
        # Dry-run output is named so the content index never reads it as evidence.
        manifest_name = "dry-run.csv" if dry_run else "manifest.csv"
        if manifest_path is None:
            manifest_path = run_dir / manifest_name
        if log_path is None:
            log_path = run_dir / "organizer.log"
        if dry_run:
            marker = run_dir / "dry-run"
            if not marker.exists():
                marker.write_bytes(b"")
    manifest_file = Path(manifest_path)
    log_file = Path(log_path)
    if manifest_file.exists() or manifest_file.is_symlink():
        raise FileExistsError(f"refusing to overwrite manifest: {manifest_file}")
    if log_file.exists() or log_file.is_symlink():
        raise FileExistsError(f"refusing to overwrite log: {log_file}")
    manifest_file.parent.mkdir(parents=True, exist_ok=True)
    log_file.parent.mkdir(parents=True, exist_ok=True)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for existing in list(logger.handlers):
        existing.close()
        logger.removeHandler(existing)
    handler = logging.FileHandler(log_file, mode="x", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    # Warnings and errors only. Per-file progress stays in the log file so an
    # AppleScript dialog is not flooded with one line per photo.
    stream = logging.StreamHandler()
    stream.setLevel(logging.WARNING)
    stream.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    logger.addHandler(stream)
    manifest = _Manifest(manifest_file)
    return manifest, log_file


def _collect(source: Path, target: Path) -> tuple[list[Path], list[Path], list[tuple[Path, str]]]:
    target_inside_source = _is_within(target, source) and source.absolute() != target.absolute()
    files: list[Path] = []
    symlinks: list[Path] = []
    errors: list[tuple[Path, str]] = []
    for dirpath, dirnames, filenames in os.walk(source, followlinks=False):
        current = Path(dirpath)
        kept: list[str] = []
        for name in dirnames:
            child = current / name
            if name in {"_admin", "_chronoframe-logs"}:
                continue
            try:
                if child.is_symlink():
                    symlinks.append(child)
                    continue
            except OSError as exc:
                errors.append((child, str(exc)))
                continue
            if target_inside_source and _is_within(child, target):
                continue
            kept.append(name)
        dirnames[:] = kept
        for name in filenames:
            path = current / name
            if target_inside_source and _is_within(path, target):
                continue
            try:
                if path.is_symlink():
                    symlinks.append(path)
                    continue
                if path.is_file():
                    files.append(path)
            except OSError as exc:
                errors.append((path, str(exc)))
    return files, symlinks, errors


def _associate_sidecars(files: list[Path]) -> tuple[list[Path], dict[Path, list[Path]]]:
    by_key = {(path.parent, path.name): path for path in files}
    claimed: dict[Path, list[Path]] = {}
    sidecar_ids: set[Path] = set()
    for media in files:
        found: list[Path] = []
        for suffix in (".supplemental-metadata.json", ".json"):
            candidate = by_key.get((media.parent, media.name + suffix))
            if candidate is not None and looks_like_takeout(candidate):
                found.append(candidate)
        if found:
            claimed[media] = found
            sidecar_ids.update(found)
    # A sidecar is not itself a media file, even if something points at it.
    primaries = [path for path in files if path not in sidecar_ids]
    owned = {path: sidecars for path, sidecars in claimed.items() if path not in sidecar_ids}
    return primaries, owned


def _make_item(path: Path, records: dict[str, dict], sidecars: list[Path], now: datetime) -> _Item:
    record = records.get(os.path.normpath(str(path.absolute())))
    decision: DateDecision = decide_date(path, exif_record=record, sidecars=sidecars, now=now)
    return _Item(
        source=path,
        when=decision.when,
        date_source=decision.source,
        detail=decision.detail,
        content_id=decision.content_id,
        sidecars=list(sidecars),
    )


def _apply_live_pairs(items: list[_Item]) -> None:
    """HEIC/HEIF + MOV in the same folder share one timestamp. The still wins."""
    groups: dict[tuple[Path, str], list[_Item]] = defaultdict(list)
    for item in items:
        ext = item.source.suffix.lower()
        if ext in {".heic", ".heif", ".mov"}:
            groups[(item.source.parent, item.source.stem.casefold())].append(item)
    for group in groups.values():
        stills = [item for item in group if item.source.suffix.lower() in {".heic", ".heif"}]
        movs = [item for item in group if item.source.suffix.lower() == ".mov"]
        if len(stills) == 1 and len(movs) == 1:
            _unify_pair(stills[0], movs[0])

    by_content: dict[tuple[Path, str], list[_Item]] = defaultdict(list)
    for item in items:
        if item.paired or not item.content_id:
            continue
        ext = item.source.suffix.lower()
        if ext in {".heic", ".heif", ".mov"}:
            by_content[(item.source.parent, item.content_id)].append(item)
    for group in by_content.values():
        stills = [item for item in group if item.source.suffix.lower() in {".heic", ".heif"} and not item.paired]
        movs = [item for item in group if item.source.suffix.lower() == ".mov" and not item.paired]
        if len(stills) == 1 and len(movs) == 1:
            _unify_pair(stills[0], movs[0])


def _unify_pair(still: _Item, mov: _Item) -> None:
    still.paired = True
    mov.paired = True
    if still.when is not None:
        donor, other = still, mov
    elif mov.when is not None:
        donor, other = mov, still
    else:
        return
    if other.when == donor.when:
        return
    other.when = donor.when
    other.date_source = "paired:" + donor.date_source
    note = f"live_pair_with={donor.source.name}"
    other.detail = f"{other.detail}; {note}" if other.detail else note


def _process_item(item: _Item, target: Path, planned: dict[Path, dict[str, str]], dry_run: bool, copier, index) -> Outcome:
    source = item.source
    try:
        digest = hash_file(source)
    except OSError as exc:
        return _failed(source, f"{type(exc).__name__}: {exc}", item.date_source, item.detail)
    existing = index.confirm(digest)
    if existing is not None:
        return _duplicate_outcome(source, existing, digest, item, dry_run)
    directory = destination_directory(target, item.when)
    try:
        destination, kind = _allocate(directory, source.name, item.when, digest, planned)
        _assert_within(target, destination)
    except (OSError, RuntimeError, ValueError) as exc:
        return _failed(source, f"{type(exc).__name__}: {exc}", item.date_source, item.detail, digest)
    if kind == "duplicate":
        return _duplicate_outcome(source, destination, digest, item, dry_run)
    bucket = planned[directory.absolute()]
    bucket[destination.name] = digest
    detail = item.detail
    if dry_run:
        index.reserve(digest, destination)
        return Outcome(
            str(source.absolute()),
            str(destination.absolute()),
            digest,
            item.date_source,
            "dry_run",
            f"{detail}; not copied" if detail else "not copied",
        )
    try:
        ensure_dir_within(target, directory)
        _assert_within(target, destination)
        copier(source, destination, digest)
    except Exception as exc:
        if not destination.exists() or destination.is_symlink():
            bucket.pop(destination.name, None)
        logger.error("copy failed for %s: %s", source, exc)
        return _failed(source, f"{type(exc).__name__}: {exc}", item.date_source, detail, digest, destination)
    index.reserve(digest, destination)
    index.remember(digest, destination)
    return Outcome(
        str(source.absolute()),
        str(destination.absolute()),
        digest,
        item.date_source,
        "copied",
        f"{detail}; verified" if detail else "verified",
    )


def _duplicate_outcome(source: Path, destination: Path, digest: str, item: _Item, dry_run: bool) -> Outcome:
    if destination.is_file() and not destination.is_symlink():
        note = "identical content already in target"
    else:
        note = "identical content already planned in this run"
    if dry_run:
        note += "; not copied"
    return Outcome(
        str(source.absolute()),
        str(destination.absolute()),
        digest,
        item.date_source,
        "duplicate",
        note,
    )


def _allocate(
    directory: Path,
    original_name: str,
    when: datetime | None,
    src_hash: str,
    planned: dict[Path, dict[str, str]],
) -> tuple[Path, str]:
    existing: dict[str, Path] = {}
    if directory.is_dir() and not directory.is_symlink():
        for entry in directory.iterdir():
            if entry.is_symlink() or not entry.is_file():
                continue
            if entry.name.startswith(".chronoframe-partial-"):
                continue
            existing[entry.name] = entry
    reserved = planned.get(directory.absolute(), {})
    _, ext = split_ext(original_name)
    existing_by_key: dict[str, Path] = {}
    for item, item_path in existing.items():
        existing_by_key.setdefault(_name_key(item), item_path)
    reserved_by_key = {_name_key(item): (item, item_hash) for item, item_hash in reserved.items()}
    names = list(existing) + list(reserved)
    highest = _highest_collision(names, ext)
    numbers: list[int | None] = [None, *range(2, max(highest, 2) + 1)]
    first_free: Path | None = None
    for collision in numbers:
        path, relation = _consider(
            directory, original_name, when, collision, src_hash, existing_by_key, reserved_by_key
        )
        if relation == "duplicate":
            return path, "duplicate"
        if relation == "free" and first_free is None:
            first_free = path
    if first_free is not None:
        return first_free, "new"
    collision = max(highest + 1, 2)
    while collision <= 5000:
        path, relation = _consider(
            directory, original_name, when, collision, src_hash, existing_by_key, reserved_by_key
        )
        if relation == "duplicate":
            return path, "duplicate"
        if relation == "free":
            return path, "new"
        collision += 1
    raise RuntimeError("too many name collisions")


def _consider(
    directory: Path,
    original_name: str,
    when: datetime | None,
    collision: int | None,
    src_hash: str,
    existing_by_key: dict[str, Path],
    reserved_by_key: dict[str, tuple[str, str]],
) -> tuple[Path, str]:
    name = compose_filename(original_name, when, collision)
    if Path(name).name != name or name in {".", ".."}:
        raise RuntimeError(f"unsafe file name {name!r}")
    path = directory / name
    key = _name_key(name)
    reserved_hit = reserved_by_key.get(key)
    if reserved_hit is not None:
        reserved_name, reserved_hash = reserved_hit
        if reserved_hash == src_hash:
            return directory / reserved_name, "duplicate"
        return path, "taken"
    current = existing_by_key.get(key)
    if current is not None:
        try:
            digest = hash_file(current)
        except OSError as exc:
            raise RuntimeError(f"could not read {current.name}: {exc}") from exc
        if digest == src_hash:
            return current, "duplicate"
        return path, "taken"
    return path, "free"


def _highest_collision(names: list[str], ext: str) -> int:
    pattern = re.compile(r" -([1-9][0-9]*)" + re.escape(ext) + r"$", re.IGNORECASE)
    highest = 1
    for name in names:
        match = pattern.search(name)
        if match:
            highest = max(highest, int(match.group(1)))
    return highest


def ensure_dir_within(target: Path, directory: Path) -> None:
    """Create ``directory`` under ``target`` without following a planted symlink."""
    target_abs = target.absolute()
    directory_abs = directory.absolute()
    relative = directory_abs.relative_to(target_abs)
    current = target_abs
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise RuntimeError(f"refusing to follow symlink: {current}")
        if current.exists():
            if not current.is_dir():
                raise NotADirectoryError(current)
        else:
            current.mkdir(mode=0o755)


def _assert_within(target: Path, path: Path) -> None:
    _real(path).relative_to(_real(target))


def _real(path: Path) -> Path:
    return Path(os.path.realpath(path))


def _is_within(child: Path, parent: Path) -> bool:
    try:
        _real(child).relative_to(_real(parent))
    except ValueError:
        return False
    return True


def _name_key(name: str) -> str:
    """Identity of a directory entry on a case-insensitive, NFD-normalizing volume."""
    return unicodedata.normalize("NFC", name).casefold()


def _unique_run_dir(target: Path) -> Path:
    """``Target/_admin/chronoframe/runs/<stamp>-<pid>-<token>``.

    The token keeps two runs in the same process and the same UTC second apart.
    """
    base = target / "_admin" / "chronoframe" / "runs"
    for _ in range(8):
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        run_dir = base / f"{stamp}-{os.getpid()}-{secrets.token_hex(4)}"
        if run_dir.exists() or run_dir.is_symlink():
            continue
        try:
            ensure_dir_within(target, run_dir)
        except FileExistsError:
            continue
        return run_dir
    raise FileExistsError("could not allocate a unique run directory")


def _sidecar_rows(item: _Item) -> list[Outcome]:
    rows: list[Outcome] = []
    for sidecar in item.sidecars:
        rows.append(
            Outcome(
                str(sidecar.absolute()),
                "",
                "",
                "",
                "skipped_sidecar",
                f"takeout sidecar for {item.source.name}",
            )
        )
    return rows


def _failed(
    path: Path,
    message: str,
    date_source: str = "",
    detail: str = "",
    digest: str = "",
    destination: Path | None = None,
) -> Outcome:
    combined = message if not detail else f"{detail}; {message}"
    return Outcome(
        str(path.absolute()),
        "" if destination is None else str(destination.absolute()),
        digest,
        date_source,
        "failed",
        combined,
    )


def _csv_cell(value: str) -> str:
    if value and value[0] in "=@+-":
        return "'" + value
    if value and value[0] in "\t\r":
        return "'" + value
    return value
