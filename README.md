# ChronoFrame

Copies photos, videos, and other files into folders named from the **capture date**, not the day the file was copied onto a disk.

A copied file gets a new filesystem birth time. The old organizer used that birth time (`stat` `%SB`), so a clip shot on 2012-01-08 could land in `2012/20120217/` after it was copied. This version reads the capture metadata instead.

```
Target/
└── 2012/
    ├── 2012-01-07/
    │   └── 2012-01-07T225013 Liz's Birthday_120107225013.jpg
    └── 2012-01-08/
        ├── 2012-01-08T101307 Fams_120108101307.3gp
        └── 2012-01-08T101307 photo.jpg
```

There are no Photo, Video, or Audio subfolders. A file with no trustworthy capture date goes to `_undated/`.

## Use it

Keep this repository folder intact. The AppleScript and the `chronoframe/` package have to stay next to each other.

1. Open `mac applescript file organizer.scpt` in Script Editor.
2. Run it.
3. Choose the source folder, then the target folder.
4. Choose **Copy**, or **Dry Run** to write the plan without copying.

Or from Terminal, in this folder:

```bash
python3 -m chronoframe --source /path/to/dump --target /path/to/archive
python3 -m chronoframe --source /path/to/dump --target /path/to/archive --dry-run \
  --manifest /tmp/chronoframe-dry.csv --log /tmp/chronoframe-dry.log
```

Originals stay where they are. The target only receives new copies. If the same sha256 is already anywhere in the target, under any filename, the file is skipped. The manifest status is `duplicate` and the destination column is the existing path.

Each real run writes a CSV manifest and a log under `Target/_admin/chronoframe/runs/<timestamp>-<pid>-<token>/`. That token keeps two runs that start in the same second from sharing a directory. Dry-run writes only under `_admin` (`dry-run.csv`, not `manifest.csv`) and does not create year folders. The media tree stays media: logs, manifests, and the content index are not date-folder files. Pass `--manifest` and `--log` to put a run's record somewhere else. Those paths must not already exist; the tool will not overwrite them.

## Where the date comes from

The first trustworthy value wins:

1. **EXIF DateTimeOriginal** (camera-local wall time, not converted).
2. **QuickTime CreateDate** (stored as UTC, then converted to this Mac's local time).
3. **Google Takeout sidecar** `photoTakenTime.timestamp` (UTC seconds, converted to local time). The sidecar is `filename.ext.supplemental-metadata.json` or `filename.ext.json`. It is an input, not a file that gets filed on its own.
4. If ExifTool is not available: a built-in reader for the same EXIF tag and QuickTime movie header, then macOS `mdls` / `sips` only when their date is clearly not the file's own time.

The manifest column `date_source` records which of those was used (`exif:DateTimeOriginal`, `quicktime:CreateDate`, `takeout:photoTakenTime`, `mdls:kMDItemContentCreationDate`, `sips:creation`). A Live Photo partner that borrowed the other file's date is `paired:` plus that source. `undated` means nothing trustworthy was found. `detail` names the reader (`exiftool`, `builtin`, `takeout`, `mdls`, `sips`) and any rejected values.

These are not capture dates:

- filesystem mtime or birth time
- EXIF `DateTime` (tag `0x0132`) and ExifTool `Composite` / `File` dates, which often repeat the file time
- years **1904**, **1969**, and **1970** (QuickTime epoch, and the Unix epoch including a timezone-shifted 1969-12-31)
- years before 1900
- anything more than 24 hours ahead of the computer's clock
- a timestamp typed into the file name, such as `120108101307`

A Live Photo pair is a `.heic` or `.heif` and a `.mov` with the same name in the same folder (or the same QuickTime/MakerNotes Content Identifier). Both copies use one timestamp so they stay together. The still image's date wins when both files have one.

If the file name already starts with `YYYY-MM-DDTHHMMSS `, that prefix is not added again.

## Copies, collisions, names

- Copy only. The tool never moves or deletes a source file, and it never overwrites a file that was already in the target.
- sha256 is computed on the source and again on the copy. They have to match.
- Dedup is by content across the whole target. The index is a hint: prior `manifest.csv` rows whose status is `copied` or `duplicate`, plus a cache at `Target/_admin/chronoframe/content-index.json` for files no manifest lists. Dry-run files are not evidence. Before a file is skipped, the candidate in the target is hashed again. If it is missing or the hash differs, the hint is dropped and the file is copied.
- The same name with different bytes, including names that differ only by case or by Unicode normalization (NFC/NFD), is stored as `name -2.ext`, then ` -3`, and so on. That happens only when the new bytes are not already in the target.
- The file name is kept within 255 bytes by shortening the original-name portion. The timestamp, the collision suffix, and the extension are kept.
- Symlinks are not followed. A symlink planted inside the target is not written through.
- A crashed copy can leave a `.chronoframe-partial-...` file. Those are this tool's temporary files. It does not delete anything else. On a filesystem without hard links the verified temp is renamed into place, so a crash does not leave a short file under the official name. You can remove a leftover partial by hand.

## Dependencies

The script does not install anything.

- **Python 3.9 or newer** (`python3` on `PATH`). macOS no longer ships Python, so install it from [python.org](https://www.python.org/downloads/macos/) or Homebrew if `python3` is missing.
- **ExifTool** is the preferred metadata reader. Install it with Homebrew if you want it:

  ```bash
  brew install exiftool
  ```

  The organizer looks on `PATH` and in `/opt/homebrew/bin` and `/usr/local/bin`. Without ExifTool it still reads JPEG EXIF DateTimeOriginal and QuickTime `mvhd` CreateDate itself, Takeout JSON, and (on a Mac) `mdls` and `sips` under the rule above. `mdls` `kMDItemContentCreationDate` is ignored when it matches the file's filesystem dates, because Spotlight often repeats the file time.

## Tests

```bash
python3 -m unittest discover -s tests -v
python3 tests/sample_run.py
```

The suite builds its own JPEG, HEIC, QuickTime, and Takeout fixtures. It covers a capture-date photo, a QuickTime CreateDate video, a Takeout JSON sidecar, an undated file, a Live Photo pair, a duplicate skip, a ` -2` collision, an already-prefixed name, and dry-run. `sample_run.py` prints the manifests.

## Why the AppleScript is a wrapper

The rules (which date wins, bogus years, hashing, collision suffixes, 255-byte names) need to be tested on every change. AppleScript cannot be run in this repository's tests. `mac applescript file organizer.scpt` asks for the folders and runs `python3 -m chronoframe`. Exporting that script as a standalone app will not include the Python package; run it from this folder, or use the Terminal command.

## License

GPL-3.0 — see `LICENSE`.
