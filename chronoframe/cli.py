# SPDX-License-Identifier: GPL-3.0-or-later
"""Command line for the capture-date organizer."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from chronoframe import __version__
from chronoframe.organize import format_summary, organize


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="chronoframe",
        description=(
            "Copy media into YYYY/YYYY-MM-DD/YYYY-MM-DDTHHMMSS <name> using "
            "capture metadata. Never moves, deletes, or overwrites files, and "
            "never dates a file from its mtime or birth time."
        ),
    )
    parser.add_argument("--source", required=True, type=Path, help="Folder to read")
    parser.add_argument("--target", required=True, type=Path, help="Folder to copy into")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Write the plan and manifest without copying files",
    )
    parser.add_argument("--manifest", type=Path, help="CSV manifest path (must not already exist)")
    parser.add_argument("--log", type=Path, help="Log path (must not already exist)")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = organize(
            args.source,
            args.target,
            dry_run=args.dry_run,
            manifest_path=args.manifest,
            log_path=args.log,
        )
    except (OSError, ValueError, FileExistsError) as exc:
        print(f"ChronoFrame: {exc}", file=sys.stderr)
        return 2
    sys.stdout.write(format_summary(result))
    return 0
