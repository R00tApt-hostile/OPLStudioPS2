# OPL Studio

A modern desktop toolkit for preparing PlayStation 2 game libraries for Open PS2 Loader on USB, MX4SIO SD cards, and SMB shares.

OPL Studio takes the pain out of prepping PS2 games. Drop a folder of ISOs or BIN/CUE rips, pick a drive, click Prepare, and walk away. Game IDs are extracted automatically from SYSTEM.CNF, artwork is fetched and resized to OPL-safe dimensions, per-game .cfg files are generated with sensible defaults, and Virtual Memory Cards are formatted and assigned. For FAT32 drives, games larger than 4 GB are split into 1 GiB chunks and registered in ul.cfg exactly the way OPL expects.

The UI is dark, quiet, and built with PySide6 — no electron, no browser engine, no bloat.

# Features

1-Click Auto-Sync

· Drag-and-drop a source folder (.iso, .bin/.cue, .zso)
· Auto-detected removable USB / SD drives with live free-space readout
· Filesystem-aware behaviour:
  · FAT32 → automatic 1 GiB splitting with ul.cfg registration
  · exFAT / NTFS → direct ISO copy into DVD/ or CD/
· Toggleable options: BIN/CUE → ISO conversion, artwork download, CFG generation, VMC auto-creation
· Live per-file progress bar with transfer speed
· Cancellable mid-transfer (checks at 4 MB boundaries)

Library & Drive Inspector

· Visual grid of every game on the target drive, with cover art, Game ID pill, CD/DVD badge, and file size
· Per-game status badges for ART, CFG, and VMC
· Slide-over drawer showing front/back/label previews
· Plain-English OPL compatibility toggles (Mode 1–6) with tooltips
· Create and assign Virtual Memory Cards from the drawer
· Refresh artwork in place without leaving the library view

Backend Engine (opl_core.py)

· ISO9660 parser — cooked 2048-byte sectors and raw 2352/2336 CD dumps, no mounting required
· SYSTEM.CNF extraction — parses BOOT2 and VMODE directly from the disc image
· Game ID normalisation — SLUS-20062 / SLUS_20062 / SLUS_200.62;1 → SLUS_200.62
· BIN/CUE converter — pure-Python Mode 1/Mode 2 → 2048-byte ISO, single-track and multi-track
· USBExtreme splitter — exact 1 GiB chunks named ul.<OPL_CRC32>.<GAME_ID>.XX, with 64-byte ul.cfg record packing
· VMC formatter — raw 8/16/32/64 MB PS2 memory-card images built directly from the format spec
· Per-game CFG writer — merges keys instead of clobbering user settings

Artwork & Metadata (opl_scraper.py)

· Concurrent artwork download from GitHub mirrors of the OPL Manager database (ThreadPoolExecutor, no aiohttp dependency)
· Exact OPL naming: _COV, _COV2, _LAB, _ICO, _BG, _LGO, _SCR, _SCR2
· Image validation via Pillow — capping to safe sizes so oversized art can't crash OPL on real hardware
· Per-game CFG with CfgVersion=8, Title, Genre, Release, Developer, Description, and optional $Compatibility bitmask
· Non-destructive merge — existing $VMC_0 / $VMC_1 entries and user-chosen compatibility modes are preserved

# Requirements

· Python 3.11+
· PySide6 ≥ 6.5
· Pillow ≥ 10.0 (for image resizing)
bash pip install PySide6 Pillow

# Project layout
opl-studio/
├── opl_core.py       # Disc inspection, BIN/CUE → ISO, splitting, VMC format
├── opl_scraper.py    # Artwork fetcher and CFG generator
├── main.py           # PySide6 GUI, workers, theming

# What gets written to the drive

OPL Studio initialises the standard OPL folder hierarchy on first run:

<drive>/
├── DVD/                  # ISO files > 700 MB
├── CD/                   # ISO files ≤ 700 MB
├── ART/                  # _COV.jpg, _COV2.jpg, _ICO.png, _BG.jpg, …
├── CFG/                  # <GAME_ID>.cfg
├── VMC/                  # <GAME_ID>_0.bin, <GAME_ID>_1.bin
├── CHT/                  # cheat files
├── THM/                  # theme files
├── APPS/                 # homebrew ELF apps
├── ul.cfg                # USBExtreme record table (FAT32 only)
└── ul.<CRC>.<ID>.XX      # 1 GiB chunks (FAT32 only)

# Status

· Core pipeline: stable
· GUI: stable on Windows, Linux, and macOS
· Hardware verification: needs more testing

# Disclaimer

OPL Studio does not provide games, BIOS files, or copyrighted artwork. It is a file-arrangement utility. You must supply your own legally-obtained disc images.