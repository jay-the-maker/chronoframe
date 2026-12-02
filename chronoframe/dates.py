# SPDX-License-Identifier: GPL-3.0-or-later
"""Capture dates.

Priority is EXIF DateTimeOriginal, then QuickTime CreateDate, then a Google
Takeout sidecar ``photoTakenTime``. Filesystem mtime and birth time are never
a source. Spotlight ``kMDItemContentCreationDate`` and ``sips`` are consulted
only when the tools exist and the value is clearly not the file's own time.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import struct
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

logger = logging.getLogger("chronoframe")

# QuickTime movie-header times are seconds since 1904-01-01 UTC.
# A zero (or near-zero) value means the field was never set.
QT_EPOCH = datetime(1904, 1, 1, tzinfo=timezone.utc)
QT_UNSET_WINDOW = timedelta(hours=36)
FUTURE_GRACE = timedelta(hours=24)
EARLIEST_YEAR = 1900
# 1904 is the QuickTime epoch. 1969 and 1970 are the Unix epoch, including a zone shift.
EPOCH_YEARS = {1904, 1969, 1970}

IMAGE_EXTENSIONS = {
    ".jpg",
    ".jpeg",
    ".heic",
    ".heif",
    ".tif",
    ".tiff",
    ".dng",
    ".png",
    ".webp",
    ".cr2",
    ".nef",
    ".orf",
    ".sr2",
    ".arw",
    ".rw2",
}
VIDEO_EXTENSIONS = {".mov", ".mp4", ".m4v", ".m4a", ".3gp", ".3g2", ".qt"}

_EXIF_DT_RE = re.compile(r"^\d{4}:\d{2}:\d{2}[ T]\d{2}:\d{2}:\d{2}")
_OFFSET_COLON_RE = re.compile(r"([+-])(\d{2}):(\d{2})$")
_OFFSET_SPACE_RE = re.compile(r"\s([+-]\d{4})$")

# ExifTool's Composite and File groups can echo filesystem time. Never use them.
_DATE_ORIGINAL_GROUPS = {"EXIF", "XMP"}
_CREATE_DATE_GROUPS = {"QuickTime"}
_IGNORED_GROUPS = {"Composite", "File", "System"}

_MAX_ATOMS = 100_000
_TAKEOUT_MAX_BYTES = 2 * 1024 * 1024
_HEAD_BYTES = 8 * 1024 * 1024
_TAIL_BYTES = 2 * 1024 * 1024


@dataclass
class DateDecision:
    when: datetime | None
    source: str
    detail: str
    content_id: str | None = None
    rejected: list[str] = field(default_factory=list)


def find_tool(name: str) -> str | None:
    """Locate a helper without installing it. Homebrew paths are checked explicitly.

    ``do shell script`` uses a minimal PATH that does not include Homebrew.
    """
    found = shutil.which(name)
    if found:
        return found
    for prefix in ("/opt/homebrew/bin", "/usr/local/bin"):
        candidate = Path(prefix) / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def trustworthy(local_naive: datetime, now: datetime) -> bool:
    """False for epoch-reset years, impossible years, and dates in the future.

    1904, 1969, and 1970 are treated as epoch-reset values (QuickTime epoch,
    and the Unix epoch including a timezone shift to 1969-12-31). Years before
    1900 are not usable capture dates. A date more than 24 hours ahead of
    ``now`` is untrustworthy.
    """
    if local_naive.tzinfo is not None:
        raise ValueError("trustworthy() expects a naive local datetime")
    if local_naive.year < EARLIEST_YEAR or local_naive.year in EPOCH_YEARS:
        return False
    if local_naive > now + FUTURE_GRACE:
        return False
    return True


def to_local_naive(value: datetime) -> datetime:
    """Naive values are already local wall time. Aware values convert to local."""
    if value.tzinfo is None:
        return value.replace(microsecond=0)
    local = value.astimezone().replace(tzinfo=None, microsecond=0)
    return local


def parse_datetime(value: str) -> datetime | None:
    """Parse ExifTool, EXIF, Spotlight, and sips date strings."""
    if not value:
        return None
    text = value.strip()
    if not text or text in {"(null)", "(none)", "-"}:
        return None
    if text.startswith("0000"):
        return None
    text = text.replace("Z", "+0000").replace("z", "+0000")
    colon = _OFFSET_COLON_RE.search(text)
    if colon:
        text = text[: colon.start()] + colon.group(1) + colon.group(2) + colon.group(3)
    text = _OFFSET_SPACE_RE.sub(r"\1", text)
    aware = (
        "%Y:%m:%d %H:%M:%S%z",
        "%Y:%m:%d %H:%M:%S.%f%z",
        "%Y-%m-%d %H:%M:%S%z",
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%dT%H:%M:%S.%f%z",
    )
    naive = (
        "%Y:%m:%d %H:%M:%S",
        "%Y:%m:%d %H:%M:%S.%f",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%dT%H:%M:%S.%f",
    )
    for fmt in aware + naive:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def nearly_equal(left: datetime, right: datetime, tolerance: float = 2.0) -> bool:
    return abs(left.timestamp() - right.timestamp()) <= tolerance


def decide_date(
    path: Path,
    *,
    exif_record: dict | None,
    sidecars: list[Path],
    now: datetime,
) -> DateDecision:
    rejected: list[str] = []
    content_id = _content_identifier(exif_record) if exif_record else None

    if exif_record:
        raw = _grouped_text(exif_record, "DateTimeOriginal", _DATE_ORIGINAL_GROUPS)
        hit = _accept_text(raw, "exif:DateTimeOriginal", "exiftool", rejected, now, content_id)
        if hit:
            return hit

    builtin = _guard(path, _read_builtin_exif)
    hit = _accept_dt(builtin, "exif:DateTimeOriginal", "builtin", rejected, now, content_id)
    if hit:
        return hit

    if exif_record:
        raw = _grouped_text(exif_record, "CreateDate", _CREATE_DATE_GROUPS)
        hit = _accept_text(raw, "quicktime:CreateDate", "exiftool", rejected, now, content_id)
        if hit:
            return hit

    quicktime = _guard(path, _read_quicktime_create_date)
    hit = _accept_dt(quicktime, "quicktime:CreateDate", "builtin", rejected, now, content_id)
    if hit:
        return hit

    hit = _read_takeout(sidecars, rejected, now, content_id)
    if hit:
        return hit

    hit = _read_mdls(path, rejected, now, content_id)
    if hit:
        return hit

    hit = _read_sips(path, rejected, now, content_id)
    if hit:
        return hit

    detail = "reader=none"
    if rejected:
        detail += "; rejected=" + ",".join(rejected)
    return DateDecision(None, "undated", detail, content_id, rejected)


def exiftool_records(paths: list[Path]) -> dict[str, dict]:
    """Best-effort ExifTool metadata keyed by normalized absolute path."""
    tool = find_tool("exiftool")
    if not tool or not paths:
        return {}
    found: dict[str, dict] = {}
    for start in range(0, len(paths), 40):
        batch = paths[start : start + 40]
        found.update(_exiftool_batch(tool, batch))
    return found


def looks_like_takeout(path: Path) -> bool:
    data = _load_takeout_json(path)
    return isinstance(data, dict) and isinstance(data.get("photoTakenTime"), dict)


def interpret_mdls(text: str, *, now: datetime) -> DateDecision:
    """Trust Spotlight only when the content date differs from both filesystem dates."""
    rejected: list[str] = []
    fields = _parse_mdls(text)
    content = parse_datetime(fields.get("kMDItemContentCreationDate", ""))
    fs_create = parse_datetime(fields.get("kMDItemFSCreationDate", ""))
    fs_change = parse_datetime(fields.get("kMDItemFSContentChangeDate", ""))
    if content is None:
        return DateDecision(None, "undated", "reader=none", None, rejected)
    if (
        fs_create is None
        or fs_change is None
        or nearly_equal(content, fs_create)
        or nearly_equal(content, fs_change)
    ):
        rejected.append("mdls:kMDItemContentCreationDate:not-metadata")
        return DateDecision(None, "undated", "reader=none; rejected=" + ",".join(rejected), None, rejected)
    hit = _accept_dt(content, "mdls:kMDItemContentCreationDate", "mdls", rejected, now, None)
    if hit:
        return hit
    detail = "reader=none"
    if rejected:
        detail += "; rejected=" + ",".join(rejected)
    return DateDecision(None, "undated", detail, None, rejected)


def interpret_sips(creation_text: str, stat_result: os.stat_result, *, now: datetime) -> DateDecision:
    """Trust ``sips -g creation`` only when it differs from file times.

    ``st_birthtime`` is read solely so a value that echoes the file's birth time
    is rejected. It is never itself used as the capture date. Without a birth
    time (non-macOS), sips cannot be shown to be metadata, so it is ignored.
    """
    rejected: list[str] = []
    parsed = parse_datetime(creation_text)
    if parsed is None:
        return DateDecision(None, "undated", "reader=none", None, rejected)
    birth = getattr(stat_result, "st_birthtime", None)
    if not birth:
        rejected.append("sips:creation:not-metadata")
        return DateDecision(None, "undated", "reader=none; rejected=" + ",".join(rejected), None, rejected)
    local = to_local_naive(parsed)
    stamps = [datetime.fromtimestamp(stat_result.st_mtime), datetime.fromtimestamp(stat_result.st_ctime)]
    stamps.append(datetime.fromtimestamp(birth))
    if any(nearly_equal(local, stamp) for stamp in stamps):
        rejected.append("sips:creation:not-metadata")
        return DateDecision(None, "undated", "reader=none; rejected=" + ",".join(rejected), None, rejected)
    hit = _accept_dt(parsed, "sips:creation", "sips", rejected, now, None)
    if hit:
        return hit
    detail = "reader=none"
    if rejected:
        detail += "; rejected=" + ",".join(rejected)
    return DateDecision(None, "undated", detail, None, rejected)


def read_regions_datetime_original(data: bytes, *, jpeg: bool) -> str | None:
    """Test hook and builtin reader: EXIF DateTimeOriginal ASCII, or None."""
    return _datetime_original_from_bytes(data, jpeg=jpeg)


def quicktime_datetime_from_seconds(seconds: int) -> datetime | None:
    if seconds <= 0 or seconds > 2**40:
        return None
    try:
        moment = QT_EPOCH + timedelta(seconds=seconds)
    except OverflowError:
        return None
    if abs(moment - QT_EPOCH) <= QT_UNSET_WINDOW:
        return None
    return moment


# --- acceptance -------------------------------------------------------------


def _note_rejection(rejected: list[str], item: str) -> None:
    if item not in rejected:
        rejected.append(item)


def _accept_text(
    text: str | None,
    source: str,
    reader: str,
    rejected: list[str],
    now: datetime,
    content_id: str | None,
) -> DateDecision | None:
    if not text:
        return None
    parsed = parse_datetime(text)
    if parsed is None:
        _note_rejection(rejected, f"{source}:unparseable")
        return None
    return _accept_dt(parsed, source, reader, rejected, now, content_id)


def _accept_dt(
    value: datetime | None,
    source: str,
    reader: str,
    rejected: list[str],
    now: datetime,
    content_id: str | None,
) -> DateDecision | None:
    if value is None:
        return None
    local = to_local_naive(value)
    if not trustworthy(local, now):
        _note_rejection(rejected, f"{source}:{local.strftime('%Y-%m-%dT%H%M%S')}")
        return None
    detail = f"reader={reader}"
    if rejected:
        detail += "; rejected=" + ",".join(rejected)
    return DateDecision(local, source, detail, content_id, list(rejected))


def _guard(path: Path, reader) -> datetime | None:
    try:
        return reader(path)
    except Exception as exc:
        logger.warning("date reader failed for %s: %s", path, exc)
        return None


# --- exiftool ---------------------------------------------------------------


def _exiftool_batch(tool: str, batch: list[Path]) -> dict[str, dict]:
    parsed = _run_exiftool(tool, batch)
    if len(parsed) < len(batch):
        missing = [path for path in batch if _norm(path) not in parsed]
        for path in missing:
            parsed.update(_run_exiftool(tool, [path]))
    return parsed


def _run_exiftool(tool: str, batch: list[Path]) -> dict[str, dict]:
    command = [
        tool,
        "-json",
        "-G",
        "-api",
        "QuickTimeUTC=1",
        "-DateTimeOriginal",
        "-CreateDate",
        "-ContentIdentifier",
        "--",
        *[str(path.absolute()) for path in batch],
    ]
    try:
        proc = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warning("exiftool failed: %s", exc)
        return {}
    return _parse_exiftool_stdout(proc.stdout, batch)


def _parse_exiftool_stdout(stdout: str, batch: list[Path]) -> dict[str, dict]:
    text = stdout.strip()
    if not text:
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return {}
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        return {}
    found: dict[str, dict] = {}
    for record in data:
        if not isinstance(record, dict):
            continue
        source = record.get("SourceFile")
        if isinstance(source, str):
            found[os.path.normpath(source)] = record
    if len(data) == len(batch):
        for path, record in zip(batch, data):
            if isinstance(record, dict):
                found.setdefault(_norm(path), record)
    return found


def _norm(path: Path) -> str:
    return os.path.normpath(str(path.absolute()))


def _as_text(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, list):
        for item in value:
            text = _as_text(item)
            if text:
                return text
    return None


def _grouped_text(record: dict, tag: str, groups: set[str]) -> str | None:
    for key, value in record.items():
        if not isinstance(key, str) or ":" not in key:
            continue
        group, name = key.split(":", 1)
        if name != tag or group not in groups or group in _IGNORED_GROUPS:
            continue
        text = _as_text(value)
        if text:
            return text
    return None


def _content_identifier(record: dict) -> str | None:
    for key, value in record.items():
        if not isinstance(key, str) or ":" not in key:
            continue
        group, name = key.split(":", 1)
        if name != "ContentIdentifier" or group in _IGNORED_GROUPS:
            continue
        text = _as_text(value)
        if text:
            return text
    return None


# --- builtin EXIF -----------------------------------------------------------


def _read_builtin_exif(path: Path) -> datetime | None:
    if path.suffix.lower() not in IMAGE_EXTENSIONS:
        return None
    jpeg = path.suffix.lower() in {".jpg", ".jpeg"}
    for chunk in _read_regions(path):
        text = _datetime_original_from_bytes(chunk, jpeg=jpeg)
        parsed = parse_datetime(text) if text else None
        if parsed is not None:
            return parsed
    return None


def _read_regions(path: Path) -> list[bytes]:
    size = path.stat().st_size
    with path.open("rb") as handle:
        if size <= _HEAD_BYTES + _TAIL_BYTES:
            return [handle.read()]
        head = handle.read(_HEAD_BYTES)
        handle.seek(size - _TAIL_BYTES)
        tail = handle.read(_TAIL_BYTES)
    return [head, tail]


def _datetime_original_from_bytes(data: bytes, *, jpeg: bool) -> str | None:
    if jpeg:
        return _exif_ascii_from_jpeg(data)
    if data.startswith(b"II*\x00") or data.startswith(b"MM\x00*"):
        return _ascii_tag_from_tiff(data)
    marker = b"Exif\x00\x00"
    start = 0
    for _ in range(8):
        index = data.find(marker, start)
        if index < 0:
            return None
        text = _ascii_tag_from_tiff(data[index + 6 : index + 6 + 65536])
        if text:
            return text
        start = index + 1
    return None


def _exif_ascii_from_jpeg(data: bytes) -> str | None:
    if len(data) < 4 or data[0:2] != b"\xff\xd8":
        return None
    pos = 2
    limit = len(data)
    while pos + 4 <= limit:
        if data[pos] != 0xFF:
            return None
        pos += 1
        while pos < limit and data[pos] == 0xFF:
            pos += 1
        if pos >= limit:
            return None
        marker = data[pos]
        pos += 1
        if marker == 0xD9:
            return None
        if marker == 0xDA:
            return None
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            continue
        if pos + 2 > limit:
            return None
        segment_length = int.from_bytes(data[pos : pos + 2], "big")
        if segment_length < 2 or pos + segment_length > limit:
            return None
        if marker == 0xE1:
            payload = data[pos + 2 : pos + segment_length]
            if payload.startswith(b"Exif\x00\x00"):
                text = _ascii_tag_from_tiff(payload[6:])
                if text:
                    return text
        pos += segment_length
    return None


def _ascii_tag_from_tiff(tiff: bytes) -> str | None:
    if len(tiff) < 8:
        return None
    if tiff.startswith(b"II"):
        endian = "<"
    elif tiff.startswith(b"MM"):
        endian = ">"
    else:
        return None
    try:
        magic = struct.unpack_from(endian + "H", tiff, 2)[0]
        offset = struct.unpack_from(endian + "I", tiff, 4)[0]
    except struct.error:
        return None
    if magic != 42:
        return None
    exif_offset = _tag_long(tiff, offset, endian, 0x8769)
    if exif_offset is None:
        return None
    return _ascii_tag(tiff, exif_offset, endian, 0x9003)


def _ifd_entries(tiff: bytes, offset: int, endian: str) -> list[tuple[int, int, int, int]]:
    if offset < 0 or offset + 2 > len(tiff):
        return []
    try:
        count = struct.unpack_from(endian + "H", tiff, offset)[0]
    except struct.error:
        return []
    if count > 512:
        return []
    entries: list[tuple[int, int, int, int]] = []
    pos = offset + 2
    for _ in range(count):
        if pos + 12 > len(tiff):
            break
        try:
            tag, typ, cnt, val = struct.unpack_from(endian + "HHII", tiff, pos)
        except struct.error:
            break
        entries.append((tag, typ, cnt, val))
        pos += 12
    return entries


def _tag_long(tiff: bytes, ifd_offset: int, endian: str, wanted: int) -> int | None:
    for tag, typ, count, value in _ifd_entries(tiff, ifd_offset, endian):
        if tag == wanted and typ in {3, 4} and count == 1:
            return value
    return None


def _ascii_tag(tiff: bytes, ifd_offset: int, endian: str, wanted: int) -> str | None:
    for tag, typ, count, value in _ifd_entries(tiff, ifd_offset, endian):
        if tag != wanted or typ != 2:
            continue
        if not 19 <= count <= 32:
            return None
        if count <= 4:
            raw = struct.pack(endian + "I", value)[:count]
        else:
            if value < 0 or value + count > len(tiff):
                return None
            raw = tiff[value : value + count]
        text = raw.split(b"\x00", 1)[0]
        try:
            decoded = text.decode("ascii")
        except UnicodeError:
            return None
        if _EXIF_DT_RE.match(decoded):
            return decoded
        return None
    return None


# --- builtin QuickTime ------------------------------------------------------


def _read_quicktime_create_date(path: Path) -> datetime | None:
    if path.suffix.lower() not in VIDEO_EXTENSIONS:
        return None
    with path.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        end = handle.tell()
        if end < 8:
            return None
        seconds = _scan_atoms(handle, 0, end, depth=0, seen=[0])
    if seconds is None:
        return None
    return quicktime_datetime_from_seconds(seconds)


def _scan_atoms(handle, start: int, end: int, depth: int, seen: list[int]) -> int | None:
    if depth > 4:
        return None
    pos = start
    while pos + 8 <= end:
        seen[0] += 1
        if seen[0] > _MAX_ATOMS:
            return None
        handle.seek(pos)
        header = handle.read(16)
        if len(header) < 8:
            return None
        size = int.from_bytes(header[0:4], "big")
        kind = header[4:8]
        header_len = 8
        if size == 1:
            if len(header) < 16:
                return None
            size = int.from_bytes(header[8:16], "big")
            header_len = 16
        elif size == 0:
            size = end - pos
        if size < header_len or size > end - pos:
            return None
        body_start = pos + header_len
        body_end = pos + size
        if kind == b"mvhd":
            return _mvhd_seconds(handle, body_start, body_end)
        if kind == b"moov":
            found = _scan_atoms(handle, body_start, body_end, depth + 1, seen)
            if found is not None:
                return found
        pos = body_end
    return None


def _mvhd_seconds(handle, start: int, end: int) -> int | None:
    handle.seek(start)
    data = handle.read(min(32, max(0, end - start)))
    if len(data) < 8:
        return None
    version = data[0]
    if version == 0:
        return int.from_bytes(data[4:8], "big")
    if version == 1 and len(data) >= 12:
        return int.from_bytes(data[4:12], "big")
    return None


# --- Takeout ----------------------------------------------------------------


def _read_takeout(
    sidecars: list[Path],
    rejected: list[str],
    now: datetime,
    content_id: str | None,
) -> DateDecision | None:
    for sidecar in sidecars:
        seconds = _takeout_timestamp(sidecar)
        if seconds is None:
            continue
        try:
            local = datetime.fromtimestamp(seconds).replace(microsecond=0)
        except (OverflowError, OSError, ValueError):
            rejected.append("takeout:photoTakenTime:unparseable")
            continue
        hit = _accept_dt(local, "takeout:photoTakenTime", "takeout", rejected, now, content_id)
        if hit:
            return hit
    return None


def _load_takeout_json(path: Path) -> dict | None:
    try:
        info = path.stat()
    except OSError:
        return None
    if info.st_size <= 0 or info.st_size > _TAKEOUT_MAX_BYTES:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    if isinstance(data, dict):
        return data
    return None


def _takeout_timestamp(path: Path) -> int | None:
    data = _load_takeout_json(path)
    if not data:
        return None
    taken = data.get("photoTakenTime")
    if not isinstance(taken, dict):
        return None
    raw = taken.get("timestamp")
    if isinstance(raw, bool) or raw is None:
        return None
    try:
        seconds = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    if seconds > 10**11:
        seconds //= 1000
    if seconds < 0:
        return None
    return seconds


# --- mdls / sips ------------------------------------------------------------


def _read_mdls(path: Path, rejected: list[str], now: datetime, content_id: str | None) -> DateDecision | None:
    tool = find_tool("mdls")
    if not tool:
        return None
    try:
        proc = subprocess.run(
            [
                tool,
                "-name",
                "kMDItemContentCreationDate",
                "-name",
                "kMDItemFSCreationDate",
                "-name",
                "kMDItemFSContentChangeDate",
                str(path.absolute()),
            ],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warning("mdls failed for %s: %s", path, exc)
        return None
    decision = interpret_mdls(proc.stdout, now=now)
    rejected.extend(decision.rejected)
    if decision.when is None:
        return None
    decision.content_id = content_id
    return decision


def _parse_mdls(text: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for line in text.splitlines():
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        fields[key.strip()] = value.strip()
    return fields


def _read_sips(path: Path, rejected: list[str], now: datetime, content_id: str | None) -> DateDecision | None:
    if path.suffix.lower() not in IMAGE_EXTENSIONS:
        return None
    tool = find_tool("sips")
    if not tool:
        return None
    try:
        info = path.stat()
        proc = subprocess.run(
            [tool, "-g", "creation", str(path.absolute())],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warning("sips failed for %s: %s", path, exc)
        return None
    creation = _parse_sips_creation(proc.stdout)
    if not creation:
        return None
    decision = interpret_sips(creation, info, now=now)
    rejected.extend(decision.rejected)
    if decision.when is None:
        return None
    decision.content_id = content_id
    return decision


def _parse_sips_creation(text: str) -> str | None:
    for line in text.splitlines():
        index = line.lower().find("creation:")
        if index >= 0:
            return line[index + len("creation:") :].strip()
    return None
