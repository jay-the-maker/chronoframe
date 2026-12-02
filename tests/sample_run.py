# SPDX-License-Identifier: GPL-3.0-or-later
"""Print the fixture manifests used in the pull request.

Run from the repository root, after setting nothing yourself:

    python3 tests/sample_run.py
"""

from __future__ import annotations

import os
import shutil
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from chronoframe.organize import organize  # noqa: E402
from tests.library import NOW, populate  # noqa: E402


def main() -> int:
    os.environ["TZ"] = "America/Los_Angeles"
    time.tzset()
    root = Path("/tmp/chronoframe-fixture")
    if root.exists():
        shutil.rmtree(root)
    source = root / "source"
    target = root / "target"
    dry_target = root / "dry-target"
    source.mkdir(parents=True)
    target.mkdir()
    dry_target.mkdir()
    populate(source)

    copied = organize(
        source,
        target,
        manifest_path=root / "manifest.csv",
        log_path=root / "organizer.log",
        now=NOW,
    )
    if any(outcome.status == "failed" for outcome in copied.outcomes):
        print("copy run had failures", file=sys.stderr)
        print((root / "manifest.csv").read_text(encoding="utf-8"))
        return 1
    print("## Copy run")
    print((root / "manifest.csv").read_text(encoding="utf-8"))

    dry = organize(
        source,
        dry_target,
        dry_run=True,
        manifest_path=root / "dry-run-manifest.csv",
        log_path=root / "dry-run.log",
        now=NOW,
    )
    if any(outcome.status == "failed" for outcome in dry.outcomes):
        print("dry-run had failures", file=sys.stderr)
        return 1
    if any(dry_target.iterdir()):
        print("dry-run wrote into the target", file=sys.stderr)
        return 1
    print("## Dry run")
    print((root / "dry-run-manifest.csv").read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
