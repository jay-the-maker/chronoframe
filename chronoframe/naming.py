# SPDX-License-Identifier: GPL-3.0-or-later
"""Destination paths. The capture timestamp is a prefix, not a filesystem time."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

MAX_NAME_BYTES = 255
# A name produced by an earlier run already begins with this prefix.
_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{6} ")


def clean_filename(name: str) -> str:
    """Single path component. Control characters and separators become underscores."""
    cleaned: list[str] = []
    for char in name:
        code = ord(char)
        if char in "/\\" or code < 32 or code == 127:
            cleaned.append("_")
        else:
            cleaned.append(char)
    name = "".join(cleaned).strip()
    if name in {"", ".", ".."}:
        return "file"
    return name


def split_ext(name: str) -> tuple[str, str]:
    """Split on the last dot. A leading-dot name such as ``.gitignore`` has no extension."""
    if name.startswith(".") and name.count(".") == 1:
        return name, ""
    stem, dot, ext = name.rpartition(".")
    if not stem or not dot:
        return name, ""
    return stem, "." + ext


def has_timestamp_prefix(name: str) -> bool:
    return _PREFIX_RE.match(name) is not None


def trim_to_bytes(text: str, max_bytes: int) -> str:
    if max_bytes <= 0:
        return ""
    used = 0
    kept: list[str] = []
    for char in text:
        size = len(char.encode("utf-8"))
        if used + size > max_bytes:
            break
        kept.append(char)
        used += size
    return "".join(kept)


def compose_filename(original: str, when: datetime | None, collision: int | None) -> str:
    """``YYYY-MM-DDTHHMMSS <original>``, optional `` -N`` before the extension.

    The full component is at most 255 bytes. Only the original-name stem is
    truncated; the timestamp prefix, collision suffix, and extension stay.
    A name that already starts with ``YYYY-MM-DDTHHMMSS `` is not prefixed again.
    """
    if collision is not None and collision < 2:
        raise ValueError("collision suffixes start at 2")
    original = clean_filename(original)
    prefix = ""
    if when is not None and not has_timestamp_prefix(original):
        prefix = when.strftime("%Y-%m-%dT%H%M%S") + " "
    stem, ext = split_ext(original)
    suffix = "" if collision is None else f" -{collision}"
    budget = MAX_NAME_BYTES - len(prefix.encode("utf-8")) - len(suffix.encode("utf-8")) - len(ext.encode("utf-8"))
    if budget < 1:
        # The extension itself is enormous. Keep the suffix and trim the tail.
        ext = trim_to_bytes(ext, max(0, MAX_NAME_BYTES - len(prefix.encode("utf-8")) - len(suffix.encode("utf-8")) - 1))
        budget = MAX_NAME_BYTES - len(prefix.encode("utf-8")) - len(suffix.encode("utf-8")) - len(ext.encode("utf-8"))
    trimmed = trim_to_bytes(stem, max(0, budget))
    if not trimmed:
        trimmed = trim_to_bytes("file", max(0, budget)) or "f"
    name = prefix + trimmed + suffix + ext
    raw = name.encode("utf-8")
    if len(raw) > MAX_NAME_BYTES:
        name = trim_to_bytes(name, MAX_NAME_BYTES)
    if len(name.encode("utf-8")) > MAX_NAME_BYTES or "/" in name or name in {".", ".."}:
        raise RuntimeError("composed an unsafe file name")
    return name


def destination_directory(target: Path, when: datetime | None) -> Path:
    if when is None:
        return target / "_undated"
    return target / f"{when:%Y}" / f"{when:%Y-%m-%d}"
