# ChronoFrame

Simple AppleScript for macOS that copies your files into date folders.

Organizes by: Year → Day → Type (example: 2025/20250818/Photo/IMG_1234.jpg)

## Use it in 3 steps

1) Open the script
- Download `mac applescript file organizer.scpt` from this repo and double‑click to open it in Script Editor.

2) Run
- Click the Run (▶) button.
- Choose folders when asked:
  - Source = where your files are now (camera dump, Downloads, external drive, etc.).
  - Target = where you want the organized copies to go (organized by year, then day).

3) Done
- Files are copied from Source to Target into dated folders. Originals stay where they are.

## What it makes

Folders by Year, then Day (YYYY/YYYYMMDD). Media types go inside the day folder.

Example layout:

```
Target/
└── 2025/
    └── 20250818/
        ├── Photo/
        │   └── IMG_1234.jpg
        ├── Video/
        │   └── Clip.mov
        └── Notes.txt   (Other → placed directly under the day)
```

## Notes

- Copies files (non‑destructive). Review before deleting originals.
- Works recursively (includes files in subfolders).
- Uses built‑in macOS tools (`stat`, `rsync`). No installs needed.

Tip: Import from your device with Image Capture into a “dump” folder, then run this script.

## Optional: Save as an app

Script Editor → File → Export… → File Format: Application → Save. Double‑click later to run.

## License

GPL‑3.0 — see `LICENSE`.
