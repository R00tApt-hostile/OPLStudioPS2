# opl_core.py
from __future__ import annotations

import ctypes
import io
import json
import os
import re
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Callable, Iterable, Iterator, Optional, Sequence

# ---------------------------------------------------------------------------
# Constants / types
# ---------------------------------------------------------------------------

SECTOR_2048 = 2048
SECTOR_2352 = 2352
SECTOR_2336 = 2336

MODE1_2352_DATA_OFFSET = 16
MODE2_2352_DATA_OFFSET = 24
MODE2_2336_DATA_OFFSET = 8

CD_MEDIA_BYTE = 0x12
DVD_MEDIA_BYTE = 0x14

CD_SIZE_LIMIT = 700 * 1024 * 1024
FAT32_MAX_FILE = 4 * 1024 * 1024 * 1024 - 1
UL_CHUNK_SIZE = 1024 * 1024 * 1024

OPL_FOLDERS = ("DVD", "CD", "ART", "CFG", "VMC", "CHT", "THM", "APPS")

ProgressCallback = Callable[[str, int, int], None]


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

class OplError(Exception):
    """Base error for OPL Studio backend operations."""


class IsoError(OplError):
    """Raised when an ISO9660 image cannot be parsed."""


class CueError(OplError):
    """Raised when a CUE sheet cannot be parsed or converted."""


class VmcError(OplError):
    """Raised when a Virtual Memory Card cannot be created or validated."""


class SplitError(OplError):
    """Raised when an ISO cannot be split into USBExtreme chunks."""


class Fat32DetectionError(OplError):
    """Raised when FAT32 detection cannot be performed."""


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _emit(cb: Optional[ProgressCallback], message: str, current: int = 0, total: int = 0) -> None:
    if cb is not None:
        try:
            cb(message, current, total)
        except Exception:
            # Progress callbacks must never break the operation.
            pass


def _ceil_div(a: int, b: int) -> int:
    return (a + b - 1) // b


def _read_exact(f, offset: int, size: int) -> bytes:
    f.seek(offset)
    data = f.read(size)
    if len(data) != size:
        raise OplError(f"Unexpected end of file at offset 0x{offset:X}: wanted {size} bytes, got {len(data)}")
    return data


def _sanitize_filename_component(text: str) -> str:
    # FAT32 / Windows illegal characters and control chars.
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1F]', "_", text)
    cleaned = cleaned.strip(" .")
    if not cleaned:
        cleaned = "UNKNOWN"
    return cleaned


def _opl_title_filename(game_id: str, title: Optional[str]) -> str:
    game_part = _sanitize_filename_component(game_id)
    if title:
        title_part = _sanitize_filename_component(title)
        # Keep total filename <= 255 characters including ".iso".
        max_title = max(1, 255 - len(game_part) - 2 - 4)
        title_part = title_part[:max_title]
        return f"{game_part}.{title_part}.iso"
    return f"{game_part}.iso"


# ---------------------------------------------------------------------------
# Game ID parsing / normalisation
# ---------------------------------------------------------------------------

_GAME_ID_RE = re.compile(
    r"^([A-Z]{4})[_\-\s]?(\d{3})\.?(\d{2})$"
)
_GAME_ID_COMPACT_RE = re.compile(r"^([A-Z]{4})(\d{5})$")


def normalize_game_id(raw: str) -> str:
    """
    Convert common PS2 serial spellings to OPL’s underscore/dot form.

    Examples:
        SLUS-20062      -> SLUS_200.62
        SLUS_200.62     -> SLUS_200.62
        SLUS_200.62;1   -> SLUS_200.62
        SLUS20062       -> SLUS_200.62
    """
    s = raw.strip().upper().replace(";1", "")
    s = s.replace("\\", "").replace("/", "")
    m = _GAME_ID_RE.match(s)
    if m:
        return f"{m.group(1)}_{m.group(2)}.{m.group(3)}"
    m = _GAME_ID_COMPACT_RE.match(s)
    if m:
        digits = m.group(2)
        return f"{m.group(1)}_{digits[:3]}.{digits[3:]}"
    raise OplError(f"Cannot normalise game ID: {raw!r}")


def game_id_variants(game_id: str) -> set[str]:
    """Return plausible lookup keys for a normalised or raw game ID."""
    try:
        norm = normalize_game_id(game_id)
    except OplError:
        norm = game_id.upper()
    variants = {game_id.upper(), norm}
    variants.add(norm.replace("_", "-"))
    variants.add(norm.replace("_", "").replace(".", ""))
    variants.add(norm.replace(".", ""))
    return variants


# ---------------------------------------------------------------------------
# Title database (local JSON / SQLite with a small built-in sample)
# ---------------------------------------------------------------------------

BUILTIN_TITLES: dict[str, str] = {
    "SLUS_200.62": "Sly Cooper and the Thievius Raccoonus",
    "SLUS_201.51": "Klonoa 2: Lunatea's Veil",
    "SLUS_202.65": "Kingdom Hearts",
    "SLUS_203.12": "Final Fantasy X",
    "SLUS_205.33": "Jak and Daxter: The Precursor Legacy",
    "SLUS_207.29": "Ratchet & Clank",
    "SLUS_209.13": "Inuyasha: The Secret of the Cursed Mask",
    "SLUS_210.41": "Gran Turismo 4",
    "SLUS_211.76": "Shadow of the Colossus",
    "SLUS_212.41": "God of War",
    "SLES_503.70": "Tekken Tag Tournament",
    "SLES_508.92": "Gran Turismo 3: A-Spec",
    "SLES_544.39": "Okami",
    "SLPM_650.05": "Onimusha: Warlords",
    "SLPM_660.56": "Mushihimesama",
    "SCUS_971.07": "Gran Turismo 3: A-Spec (USA)",
}


class TitleDatabase:
    """
    Local game-title lookup.

    The database is intentionally simple: a normalised Game ID maps to a
    clean display title.  You can layer JSON and/or SQLite data on top of
    the built-in sample.
    """

    def __init__(
        self,
        json_path: Optional[str | os.PathLike[str]] = None,
        sqlite_path: Optional[str | os.PathLike[str]] = None,
    ) -> None:
        self._titles: dict[str, str] = {}
        self._load_mapping(BUILTIN_TITLES)
        if json_path:
            self._load_json(Path(json_path))
        if sqlite_path:
            self._load_sqlite(Path(sqlite_path))

    def _load_mapping(self, mapping: dict[str, str]) -> None:
        for raw_id, title in mapping.items():
            try:
                norm = normalize_game_id(raw_id)
            except OplError:
                norm = raw_id.strip().upper()
            self._titles[norm] = str(title)

    def _load_json(self, path: Path) -> None:
        if not path.is_file():
            raise OplError(f"Title JSON database not found: {path}")
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            self._load_mapping({str(k): str(v) for k, v in data.items()})
        elif isinstance(data, list):
            for entry in data:
                if isinstance(entry, dict):
                    raw_id = entry.get("id") or entry.get("serial") or entry.get("game_id")
                    title = entry.get("title") or entry.get("name")
                    if raw_id and title:
                        self._load_mapping({str(raw_id): str(title)})
        else:
            raise OplError("Title JSON must be an object or a list of objects")

    def _load_sqlite(self, path: Path) -> None:
        if not path.is_file():
            raise OplError(f"Title SQLite database not found: {path}")
        conn = sqlite3.connect(str(path))
        try:
            cur = conn.cursor()
            # Common table names and column names are tried in order.
            candidates = [
                ("SELECT id, title FROM titles", None),
                ("SELECT game_id, title FROM titles", None),
                ("SELECT serial, title FROM games", None),
                ("SELECT id, name FROM games", None),
            ]
            last_error: Optional[Exception] = None
            for sql, _ in candidates:
                try:
                    cur.execute(sql)
                    rows = cur.fetchall()
                    self._load_mapping({str(r[0]): str(r[1]) for r in rows})
                    return
                except sqlite3.Error as exc:
                    last_error = exc
            raise OplError(f"Could not find a title table in {path}: {last_error}")
        finally:
            conn.close()

    def lookup(self, game_id: str) -> Optional[str]:
        for key in game_id_variants(game_id):
            if key in self._titles:
                return self._titles[key]
        return None

    def add(self, game_id: str, title: str) -> None:
        self._load_mapping({game_id: title})


# ---------------------------------------------------------------------------
# ISO9660 reader (raw sector parsing, no external tools)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class IsoLayout:
    name: str
    sector_size: int
    data_offset: int
    data_size: int


ISO_2048 = IsoLayout("cooked-2048", 2048, 0, 2048)
ISO_2352_MODE1 = IsoLayout("raw-2352-mode1", 2352, MODE1_2352_DATA_OFFSET, 2048)
ISO_2352_MODE2 = IsoLayout("raw-2352-mode2", 2352, MODE2_2352_DATA_OFFSET, 2048)
ISO_2336_MODE2 = IsoLayout("raw-2336-mode2", 2336, MODE2_2336_DATA_OFFSET, 2048)


@dataclass(frozen=True)
class IsoDirEntry:
    path: str
    name: str
    lba: int
    length: int
    is_dir: bool
    identifier: bytes


class Iso9660Reader:
    """
    Minimal read-only ISO9660 parser that understands cooked 2048-byte
    sectors and raw CD dumps (2352-byte Mode 1 / Mode 2 Form 1, or 2336-byte).
    """

    def __init__(
        self,
        path: str | os.PathLike[str],
        layout: Optional[IsoLayout] = None,
        sector_count: Optional[int] = None,
    ) -> None:
        self.path = Path(path)
        self._fh = self.path.open("rb")
        self._layout = layout or self._detect_layout()
        self._sector_count = sector_count or self._compute_sector_count()
        self._root_entry: Optional[IsoDirEntry] = None
        self._validate_pvd()

    # -- lifecycle ---------------------------------------------------------

    def close(self) -> None:
        try:
            self._fh.close()
        except Exception:
            pass

    def __enter__(self) -> "Iso9660Reader":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    # -- layout detection --------------------------------------------------

    def _compute_sector_count(self) -> int:
        size = self._fh.seek(0, os.SEEK_END)
        return size // self._layout.sector_size

    def _read_user_sector(self, lba: int, layout: IsoLayout) -> bytes:
        offset = lba * layout.sector_size + layout.data_offset
        self._fh.seek(offset)
        data = self._fh.read(layout.data_size)
        if len(data) != layout.data_size:
            raise IsoError(
                f"{self.path}: cannot read sector {lba} at offset 0x{offset:X} "
                f"({len(data)} of {layout.data_size} bytes)"
            )
        return data

    @staticmethod
    def _looks_like_pvd(data: bytes) -> bool:
        return len(data) >= 8 and data[1:6] == b"CD001" and data[0] == 1

    def _detect_layout(self) -> IsoLayout:
        file_size = self._fh.seek(0, os.SEEK_END)
        candidates: list[tuple[IsoLayout, int]] = [
            (ISO_2048, 16 * 2048),
            (ISO_2352_MODE1, 16 * 2352 + MODE1_2352_DATA_OFFSET),
            (ISO_2352_MODE2, 16 * 2352 + MODE2_2352_DATA_OFFSET),
            (ISO_2336_MODE2, 16 * 2336 + MODE2_2336_DATA_OFFSET),
        ]
        for layout, offset in candidates:
            if offset + 2048 > file_size:
                continue
            self._fh.seek(offset)
            probe = self._fh.read(2048)
            if self._looks_like_pvd(probe):
                return layout
        raise IsoError(f"{self.path}: no ISO9660 primary volume descriptor found")

    # -- PVD / directory parsing ------------------------------------------

    def _pvd(self) -> bytes:
        return self._read_user_sector(16, self._layout)

    def _validate_pvd(self) -> None:
        pvd = self._pvd()
        if not self._looks_like_pvd(pvd):
            raise IsoError(f"{self.path}: sector 16 is not an ISO9660 PVD")
        if pvd[6] != 1:  # volume descriptor version
            raise IsoError(f"{self.path}: unsupported ISO9660 version {pvd[6]}")

    def _root_dir_record(self) -> IsoDirEntry:
        if self._root_entry is not None:
            return self._root_entry
        pvd = self._pvd()
        rec = pvd[156:156 + 34]
        if len(rec) < 34 or rec[0] < 34:
            raise IsoError(f"{self.path}: invalid root directory record in PVD")
        lba = struct.unpack_from("<I", rec, 2)[0]
        length = struct.unpack_from("<I", rec, 10)[0]
        flags = rec[25]
        identifier = rec[33:33 + rec[32]]
        entry = IsoDirEntry(
            path="/",
            name="/",
            lba=lba,
            length=length,
            is_dir=bool(flags & 0x02),
            identifier=identifier,
        )
        self._root_entry = entry
        return entry

    def _read_directory_records(self, directory: IsoDirEntry) -> Iterator[IsoDirEntry]:
        if not directory.is_dir:
            return
        remaining = directory.length
        sector = 0
        while remaining > 0:
            lba = directory.lba + sector
            raw = self._read_user_sector(lba, self._layout)
            offset = 0
            while offset < len(raw):
                rec_len = raw[offset]
                if rec_len == 0:
                    break
                if offset + rec_len > len(raw) or rec_len < 34:
                    raise IsoError(f"{self.path}: malformed directory record")
                rec = raw[offset:offset + rec_len]
                name_len = rec[32]
                identifier = rec[33:33 + name_len]
                lba_val = struct.unpack_from("<I", rec, 2)[0]
                length_val = struct.unpack_from("<I", rec, 10)[0]
                flags = rec[25]
                if identifier == b"\x00":
                    name = "."
                elif identifier == b"\x01":
                    name = ".."
                else:
                    name = identifier.decode("latin-1", errors="replace").split(";")[0]
                yield IsoDirEntry(
                    path="" if name in (".", "..") else f"{directory.path.rstrip('/')}/{name}",
                    name=name,
                    lba=lba_val,
                    length=length_val,
                    is_dir=bool(flags & 0x02),
                    identifier=identifier,
                )
                offset += rec_len
            remaining -= len(raw)
            sector += 1

    def find(self, name: str, directory: Optional[IsoDirEntry] = None) -> Optional[IsoDirEntry]:
        wanted = name.upper().split(";")[0]
        base = directory or self._root_dir_record()
        for entry in self._read_directory_records(base):
            if entry.name.upper() == wanted:
                return entry
        return None

    def read_file(self, entry: IsoDirEntry) -> bytes:
        if entry.is_dir:
            raise IsoError(f"{self.path}: {entry.path} is a directory")
        result = bytearray()
        remaining = entry.length
        sector = 0
        while remaining > 0:
            data = self._read_user_sector(entry.lba + sector, self._layout)
            take = min(remaining, len(data))
            result.extend(data[:take])
            remaining -= take
            sector += 1
        return bytes(result)

    def extract_system_cnf(self) -> bytes:
        entry = self.find("SYSTEM.CNF")
        if entry is None:
            raise IsoError(f"{self.path}: SYSTEM.CNF not found in the root directory")
        return self.read_file(entry)


# ---------------------------------------------------------------------------
# SYSTEM.CNF parsing
# ---------------------------------------------------------------------------

def parse_system_cnf(data: bytes) -> dict[str, str]:
    text = data.decode("latin-1", errors="replace")
    result: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(";"):
            continue
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        result[key.strip().upper()] = value.strip()
    return result


def extract_game_id_from_boot2(boot2_value: str) -> str:
    """
    BOOT2 = cdrom0:\\SLUS_200.62;1  ->  SLUS_200.62
    """
    value = boot2_value.strip().rstrip(";1")
    value = value.replace("\\", "/")
    leaf = value.rsplit("/", 1)[-1]
    leaf = leaf.split(";")[0]
    return normalize_game_id(leaf)


# ---------------------------------------------------------------------------
# CUE / BIN handling
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class CueTrack:
    number: int
    mode: str
    file_name: str
    index01: int  # in sectors of the raw file


def _msf_to_sectors(msf: str) -> int:
    parts = msf.strip().split(":")
    if len(parts) != 3:
        raise CueError(f"Invalid MSF timestamp: {msf!r}")
    minutes, seconds, frames = (int(p) for p in parts)
    return (minutes * 60 + seconds) * 75 + frames


def parse_cue(path: str | os.PathLike[str]) -> list[CueTrack]:
    cue_path = Path(path)
    if not cue_path.is_file():
        raise CueError(f"CUE sheet not found: {cue_path}")
    text = cue_path.read_text(encoding="latin-1", errors="replace")
    current_file: Optional[str] = None
    tracks: list[CueTrack] = []
    current: Optional[dict] = None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("REM"):
            continue
        upper = line.upper()

        if upper.startswith("FILE "):
            m = re.match(r'FILE\s+"?([^"]+)"?\s+\w+', line, re.IGNORECASE)
            if not m:
                raise CueError(f"Malformed FILE line: {line!r}")
            current_file = m.group(1)
            continue

        if upper.startswith("TRACK "):
            m = re.match(r"TRACK\s+(\d+)\s+(\S+)", line, re.IGNORECASE)
            if not m:
                raise CueError(f"Malformed TRACK line: {line!r}")
            if current is not None and current.get("index01") is not None:
                tracks.append(CueTrack(
                    number=current["number"],
                    mode=current["mode"],
                    file_name=current["file"],
                    index01=current["index01"],
                ))
            current = {
                "number": int(m.group(1)),
                "mode": m.group(2).upper(),
                "file": current_file,
                "index01": None,
            }
            continue

        if upper.startswith("INDEX "):
            m = re.match(r"INDEX\s+(\d+)\s+(\d+:\d+:\d+)", line, re.IGNORECASE)
            if not m:
                raise CueError(f"Malformed INDEX line: {line!r}")
            index_no = int(m.group(1))
            if index_no == 1 and current is not None:
                current["index01"] = _msf_to_sectors(m.group(2))
            continue

    if current is not None and current.get("index01") is not None:
        tracks.append(CueTrack(
            number=current["number"],
            mode=current["mode"],
            file_name=current["file"],
            index01=current["index01"],
        ))

    if not tracks:
        raise CueError(f"No tracks with INDEX 01 found in {cue_path}")
    return tracks


def _track_layout(mode: str) -> IsoLayout:
    m = mode.upper()
    if "MODE1/2352" in m:
        return ISO_2352_MODE1
    if "MODE2/2352" in m:
        return ISO_2352_MODE2
    if "MODE2/2336" in m:
        return ISO_2336_MODE2
    if "MODE1/2048" in m or "MODE1/2048" in m:
        return ISO_2048
    raise CueError(f"Unsupported CUE track mode: {mode!r}")


def convert_bin_cue_to_iso(
    cue_path: str | os.PathLike[str],
    output_iso: str | os.PathLike[str],
    progress: Optional[ProgressCallback] = None,
) -> Path:
    """
    Convert a single- or multi-track BIN/CUE set into a 2048-byte/sector ISO.
    Only the first data track is converted; audio tracks are ignored, which is
    what OPL expects for PS2 CD titles.
    """
    cue = Path(cue_path)
    out = Path(output_iso)
    tracks = parse_cue(cue)

    data_tracks = [t for t in tracks if "MODE1" in t.mode or "MODE2" in t.mode]
    if not data_tracks:
        raise CueError(f"{cue}: no data track found")

    # PS2 CD images normally have a single data track.  Use the first one.
    track = data_tracks[0]
    layout = _track_layout(track.mode)
    bin_path = (cue.parent / track.file_name).resolve()
    if not bin_path.is_file():
        raise CueError(f"{cue}: referenced BIN file not found: {bin_path}")

    # Determine track length from the next track's INDEX 01, if present.
    next_indices = [t.index01 for t in tracks if t.index01 > track.index01]
    start_sector = track.index01
    if next_indices:
        end_sector = min(next_indices)
    else:
        end_sector = bin_path.stat().st_size // layout.sector_size
    sector_count = end_sector - start_sector
    if sector_count <= 0:
        raise CueError(f"{cue}: data track has no sectors")

    _emit(progress, f"Converting {bin_path.name} to ISO", 0, sector_count)
    out.parent.mkdir(parents=True, exist_ok=True)
    with bin_path.open("rb") as src, out.open("wb") as dst:
        for i in range(sector_count):
            src.seek((start_sector + i) * layout.sector_size + layout.data_offset)
            data = src.read(layout.data_size)
            if len(data) != layout.data_size:
                raise CueError(
                    f"{bin_path}: truncated sector at index {start_sector + i}"
                )
            dst.write(data)
            if progress and (i % 1024 == 0 or i == sector_count - 1):
                _emit(progress, f"Converting {bin_path.name}", i + 1, sector_count)

    _emit(progress, f"Converted {cue.name} -> {out.name}", sector_count, sector_count)
    return out


# ---------------------------------------------------------------------------
# Disc inspection / media routing
# ---------------------------------------------------------------------------

@dataclass
class DiscInfo:
    source_path: Path
    game_id: str
    title: Optional[str]
    vmode: Optional[str]
    boot2: Optional[str]
    system_cnf_text: str
    iso_size: int
    media_type: int  # CD_MEDIA_BYTE or DVD_MEDIA_BYTE
    is_cd: bool
    layout_name: str
    iso_path: Optional[Path] = None

    @property
    def media_label(self) -> str:
        return "CD" if self.is_cd else "DVD"


def inspect_disc(
    path: str | os.PathLike[str],
    title_db: Optional[TitleDatabase] = None,
    progress: Optional[ProgressCallback] = None,
) -> DiscInfo:
    """
    Inspect an .iso, or a .cue/.bin pair.  For BIN/CUE, the data track is
    read directly so a temporary ISO is not required for inspection.
    """
    src = Path(path)
    if not src.is_file():
        raise IsoError(f"Disc image not found: {src}")

    db = title_db or TitleDatabase()
    layout: Optional[IsoLayout] = None
    sector_count: Optional[int] = None
    inspect_path: Path = src

    if src.suffix.lower() == ".cue":
        tracks = parse_cue(src)
        data_tracks = [t for t in tracks if "MODE1" in t.mode or "MODE2" in t.mode]
        if not data_tracks:
            raise IsoError(f"{src}: no data track in CUE")
        track = data_tracks[0]
        layout = _track_layout(track.mode)
        bin_path = (src.parent / track.file_name).resolve()
        if not bin_path.is_file():
            raise IsoError(f"{src}: referenced BIN not found: {bin_path}")
        next_indices = [t.index01 for t in tracks if t.index01 > track.index01]
        start = track.index01
        end = min(next_indices) if next_indices else bin_path.stat().st_size // layout.sector_size
        sector_count = end - start
        inspect_path = bin_path
        # The reader needs the raw file plus the offset of the data track.
        layout = IsoLayout(
            layout.name,
            layout.sector_size,
            layout.data_offset + start * layout.sector_size,
            layout.data_size,
        )
    elif src.suffix.lower() == ".bin":
        raise IsoError(
            f"{src}: BIN files must be accompanied by a .cue sheet so the "
            "sector layout and track offset are known"
        )

    with Iso9660Reader(inspect_path, layout=layout, sector_count=sector_count) as reader:
        cnf_bytes = reader.extract_system_cnf()
        cnf_text = cnf_bytes.decode("latin-1", errors="replace")
        cnf = parse_system_cnf(cnf_bytes)
        boot2 = cnf.get("BOOT2")
        if not boot2:
            raise IsoError(f"{src}: SYSTEM.CNF has no BOOT2 line")
        game_id = extract_game_id_from_boot2(boot2)
        vmode = cnf.get("VMODE")
        title = db.lookup(game_id)

        iso_size = src.stat().st_size
        is_cd = iso_size <= CD_SIZE_LIMIT
        # Raw Mode 2 data tracks are CD-ROM media even when small.
        if layout and layout.name in ("raw-2352-mode2", "raw-2336-mode2"):
            is_cd = True
        media_type = CD_MEDIA_BYTE if is_cd else DVD_MEDIA_BYTE

        _emit(progress, f"Inspected {src.name}", 1, 1)
        return DiscInfo(
            source_path=src,
            game_id=game_id,
            title=title,
            vmode=vmode,
            boot2=boot2,
            system_cnf_text=cnf_text,
            iso_size=iso_size,
            media_type=media_type,
            is_cd=is_cd,
            layout_name=layout.name if layout else reader._layout.name,
        )


# ---------------------------------------------------------------------------
# OPL folder hierarchy
# ---------------------------------------------------------------------------

def init_opl_hierarchy(
    root: str | os.PathLike[str],
    progress: Optional[ProgressCallback] = None,
) -> Path:
    """Create DVD/, CD/, ART/, CFG/, VMC/, CHT/, THM/, APPS/ at drive root."""
    root_path = Path(root)
    if not root_path.exists():
        root_path.mkdir(parents=True, exist_ok=True)
    for i, name in enumerate(OPL_FOLDERS, start=1):
        folder = root_path / name
        folder.mkdir(parents=True, exist_ok=True)
        _emit(progress, f"Creating {name}/", i, len(OPL_FOLDERS))
    return root_path


# ---------------------------------------------------------------------------
# FAT32 detection
# ---------------------------------------------------------------------------

def is_fat32(path: str | os.PathLike[str], manual: Optional[bool] = None) -> bool:
    """
    Best-effort FAT32 detection.  Pass manual=True/False to override.
    Works on Windows and common Unix systems without external dependencies.
    """
    if manual is not None:
        return bool(manual)

    p = Path(path)
    if not p.exists():
        # Use the nearest existing ancestor.
        p = p.parent
        while not p.exists() and p != p.parent:
            p = p.parent
    try:
        if sys.platform.startswith("win"):
            return _is_fat32_windows(p)
        return _is_fat32_unix(p)
    except Exception as exc:
        raise Fat32DetectionError(f"Could not detect filesystem for {path}: {exc}") from exc


def _is_fat32_windows(path: Path) -> bool:
    drive = os.path.splitdrive(str(path.resolve()))[0]
    if not drive:
        return False
    root = drive + "\\"
    fs_name = ctypes.create_unicode_buffer(261)
    ok = ctypes.windll.kernel32.GetVolumeInformationW(
        ctypes.c_wchar_p(root),
        None,
        0,
        None,
        None,
        None,
        fs_name,
        len(fs_name),
    )
    if not ok:
        return False
    return fs_name.value.upper() == "FAT32"


def _is_fat32_unix(path: Path) -> bool:
    # `df -T` is available on Linux and macOS (with slightly different columns).
    try:
        out = subprocess.check_output(
            ["df", "-T", str(path)],
            stderr=subprocess.DEVNULL,
            text=True,
        )
    except Exception:
        return False
    lines = [ln for ln in out.splitlines() if ln.strip()]
    if len(lines) < 2:
        return False
    header = lines[0].lower()
    data = lines[1].split()
    if "type" in header:
        try:
            type_index = header.split().index("type")
        except ValueError:
            type_index = 1
        if type_index < len(data):
            return data[type_index].lower() in ("fat32", "vfat", "msdos")
    # Fallback: look for vfat/fat32 anywhere in the line.
    return any(tok.lower() in ("fat32", "vfat") for tok in data)


# ---------------------------------------------------------------------------
# OPL CRC32 (USBExtreme naming)
# ---------------------------------------------------------------------------

_OPL_CRC_TABLE: Optional[list[int]] = None


def _opl_crc_table() -> list[int]:
    global _OPL_CRC_TABLE
    if _OPL_CRC_TABLE is None:
        table = [0] * 256
        for i in range(256):
            crc = i << 24
            for _ in range(8):
                if crc & 0x80000000:
                    crc = (crc << 1) & 0xFFFFFFFF
                else:
                    crc = ((crc << 1) ^ 0x04C11DB7) & 0xFFFFFFFF
            table[255 - i] = crc
        _OPL_CRC_TABLE = table
    return _OPL_CRC_TABLE


def opl_crc32(name: str) -> int:
    """
    OPL / USBExtreme non-standard CRC32 used to name ul.* chunks.

    The C implementation hashes a null-terminated string, so trailing nulls
    after the first NUL are not processed.
    """
    data = name.encode("ascii", errors="replace") + b"\x00"
    table = _opl_crc_table()
    crc = 0
    for byte in data:
        crc = (table[byte ^ ((crc >> 24) & 0xFF)] ^ ((crc << 8) & 0xFFFFFF00)) & 0xFFFFFFFF
        if byte == 0:
            break
    return crc


# ---------------------------------------------------------------------------
# ul.cfg binary records
# ---------------------------------------------------------------------------

UL_CFG_RECORD_FORMAT = "<32s15sBB15s"
UL_CFG_RECORD_SIZE = struct.calcsize(UL_CFG_RECORD_FORMAT)  # 64


@dataclass
class UlCfgRecord:
    name: str
    game_id: str
    parts: int
    media: int  # CD_MEDIA_BYTE or DVD_MEDIA_BYTE

    def pack(self) -> bytes:
        name_bytes = self.name.encode("ascii", errors="replace")[:32].ljust(32, b"\x00")
        image_bytes = f"ul.{self.game_id}".encode("ascii", errors="replace")[:15].ljust(15, b"\x00")
        return struct.pack(
            UL_CFG_RECORD_FORMAT,
            name_bytes,
            image_bytes,
            self.parts & 0xFF,
            self.media & 0xFF,
            b"\x00" * 15,
        )

    @classmethod
    def unpack(cls, data: bytes) -> "UlCfgRecord":
        if len(data) != UL_CFG_RECORD_SIZE:
            raise SplitError(f"Invalid ul.cfg record size: {len(data)}")
        name_b, image_b, parts, media, _pad = struct.unpack(UL_CFG_RECORD_FORMAT, data)
        name = name_b.split(b"\x00", 1)[0].decode("ascii", errors="replace")
        image = image_b.split(b"\x00", 1)[0].decode("ascii", errors="replace")
        game_id = image[3:] if image.startswith("ul.") else image
        return cls(name=name, game_id=game_id, parts=parts, media=media)


def read_ul_cfg(root: str | os.PathLike[str]) -> list[UlCfgRecord]:
    path = Path(root) / "ul.cfg"
    if not path.is_file():
        return []
    data = path.read_bytes()
    if len(data) % UL_CFG_RECORD_SIZE != 0:
        raise SplitError(f"{path}: size {len(data)} is not a multiple of 64")
    return [
        UlCfgRecord.unpack(data[i:i + UL_CFG_RECORD_SIZE])
        for i in range(0, len(data), UL_CFG_RECORD_SIZE)
    ]


def write_ul_cfg(root: str | os.PathLike[str], records: Sequence[UlCfgRecord]) -> Path:
    path = Path(root) / "ul.cfg"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as fh:
        for rec in records:
            fh.write(rec.pack())
    return path


def upsert_ul_cfg_record(root: str | os.PathLike[str], record: UlCfgRecord) -> Path:
    records = read_ul_cfg(root)
    image_key = f"ul.{record.game_id}"
    replaced = False
    for i, existing in enumerate(records):
        if f"ul.{existing.game_id}" == image_key:
            records[i] = record
            replaced = True
            break
    if not replaced:
        records.append(record)
    return write_ul_cfg(root, records)


# ---------------------------------------------------------------------------
# Splitting large ISOs into USBExtreme chunks
# ---------------------------------------------------------------------------

def split_iso_ul(
    iso_path: str | os.PathLike[str],
    drive_root: str | os.PathLike[str],
    game_id: str,
    title: str,
    media_type: int,
    force: bool = False,
    progress: Optional[ProgressCallback] = None,
) -> tuple[list[Path], UlCfgRecord]:
    """
    Split an ISO into 1 GiB `ul.<CRC>.<GAME_ID>.XX` chunks and register it
    in ul.cfg.  Intended for FAT32 drives, where a single file cannot exceed
    4 GiB.  Set force=True to split regardless of size/FAT32 detection.
    """
    iso = Path(iso_path)
    root = Path(drive_root)
    if not iso.is_file():
        raise SplitError(f"ISO not found: {iso}")

    size = iso.stat().st_size
    fat32 = is_fat32(root)
    if not force and fat32 and size <= FAT32_MAX_FILE:
        raise SplitError(
            f"{iso.name} is {size} bytes; no split is required on FAT32 "
            "(pass force=True to split anyway)"
        )

    norm_id = normalize_game_id(game_id)
    crc = opl_crc32(title)
    parts = _ceil_div(size, UL_CHUNK_SIZE)
    if parts == 0:
        raise SplitError(f"{iso.name} is empty")

    _emit(progress, f"Splitting {iso.name} into {parts} chunk(s)", 0, parts)
    chunks: list[Path] = []
    with iso.open("rb") as src:
        for part in range(parts):
            chunk_name = f"ul.{crc:08X}.{norm_id}.{part:02d}"
            chunk_path = root / chunk_name
            remaining = min(UL_CHUNK_SIZE, size - part * UL_CHUNK_SIZE)
            with chunk_path.open("wb") as dst:
                written = 0
                while written < remaining:
                    block = src.read(min(4 * 1024 * 1024, remaining - written))
                    if not block:
                        raise SplitError(f"Unexpected end of ISO while writing {chunk_name}")
                    dst.write(block)
                    written += len(block)
            chunks.append(chunk_path)
            _emit(progress, f"Wrote {chunk_name}", part + 1, parts)

    record = UlCfgRecord(name=title[:32], game_id=norm_id, parts=parts, media=media_type)
    upsert_ul_cfg_record(root, record)
    _emit(progress, "Updated ul.cfg", parts, parts)
    return chunks, record


# ---------------------------------------------------------------------------
# Media routing
# ---------------------------------------------------------------------------

def route_iso(
    disc: DiscInfo,
    opl_root: str | os.PathLike[str],
    copy: bool = True,
    progress: Optional[ProgressCallback] = None,
) -> Path:
    """
    Place an ISO into CD/ or DVD/ using OPL-friendly naming.
    The destination is `GAME_ID.Title.iso` when a title is known.
    """
    root = Path(opl_root)
    folder = root / ("CD" if disc.is_cd else "DVD")
    folder.mkdir(parents=True, exist_ok=True)
    filename = _opl_title_filename(disc.game_id, disc.title)
    destination = folder / filename

    source = disc.iso_path or disc.source_path
    if source.resolve() == destination.resolve():
        return destination

    _emit(progress, f"Routing {source.name} -> {destination.relative_to(root)}", 0, 1)
    if copy:
        shutil.copy2(source, destination)
    else:
        shutil.move(str(source), str(destination))
    _emit(progress, f"Routed to {destination.name}", 1, 1)
    return destination


# ---------------------------------------------------------------------------
# PS2 VMC formatter
# ---------------------------------------------------------------------------

VMC_MAGIC = b"Sony PS2 Memory Card Format "
VMC_VERSION = b"1.2.0.0"

DF_READ = 0x0001
DF_WRITE = 0x0002
DF_EXECUTE = 0x0004
DF_DIR = 0x0020
DF_0400 = 0x0400
DF_HIDDEN = 0x2000
DF_EXISTS = 0x8000

FAT_ALLOCATED_BIT = 0x80000000
FAT_CHAIN_END = 0xFFFFFFFF
FAT_FREE = 0x7FFFFFFF
FAT_CLUSTER_MASK = 0x7FFFFFFF


@dataclass(frozen=True)
class VmcGeometry:
    size_mb: int
    page_size: int
    pages_per_cluster: int
    pages_per_block: int
    cluster_size: int
    pages_per_card: int
    clusters_per_card: int
    erase_blocks_per_card: int
    clusters_per_erase_block: int
    good_block1: int
    good_block2: int
    first_ifc: int
    indirect_fat_clusters: int
    fat_clusters: int
    alloc_offset: int
    alloc_end: int
    fat_entries_count: int


def vmc_geometry(size_mb: int) -> VmcGeometry:
    if size_mb not in (8, 16, 32, 64):
        raise VmcError("VMC size must be one of 8, 16, 32 or 64 MB")

    page_size = 512
    pages_per_cluster = 2
    pages_per_block = 16
    cluster_size = page_size * pages_per_cluster  # 1024
    entries_per_cluster = cluster_size // 4  # 256

    total_bytes = size_mb * 1024 * 1024
    pages_per_card = total_bytes // page_size
    clusters_per_card = pages_per_card // pages_per_cluster
    erase_blocks_per_card = pages_per_card // pages_per_block
    clusters_per_erase_block = pages_per_block // pages_per_cluster

    good_block1 = erase_blocks_per_card - 1
    good_block2 = erase_blocks_per_card - 2

    first_ifc = _ceil_div(0x2000, cluster_size)  # 8
    raw_allocatable = clusters_per_card - (first_ifc + 2)
    raw_fat_clusters = _ceil_div(raw_allocatable, entries_per_cluster)
    indirect_fat_clusters = _ceil_div(raw_fat_clusters, entries_per_cluster)
    indirect_fat_clusters = min(indirect_fat_clusters, 32)
    fat_clusters = indirect_fat_clusters * entries_per_cluster
    fat_entries_count = fat_clusters * entries_per_cluster

    alloc_offset = first_ifc + indirect_fat_clusters + fat_clusters
    alloc_end = good_block2 * clusters_per_erase_block - alloc_offset
    if alloc_end < 1:
        raise VmcError(f"{size_mb} MB is too small to format as a PS2 memory card")

    return VmcGeometry(
        size_mb=size_mb,
        page_size=page_size,
        pages_per_cluster=pages_per_cluster,
        pages_per_block=pages_per_block,
        cluster_size=cluster_size,
        pages_per_card=pages_per_card,
        clusters_per_card=clusters_per_card,
        erase_blocks_per_card=erase_blocks_per_card,
        clusters_per_erase_block=clusters_per_erase_block,
        good_block1=good_block1,
        good_block2=good_block2,
        first_ifc=first_ifc,
        indirect_fat_clusters=indirect_fat_clusters,
        fat_clusters=fat_clusters,
        alloc_offset=alloc_offset,
        alloc_end=alloc_end,
        fat_entries_count=fat_entries_count,
    )


def _ps2_timestamp_bytes() -> bytes:
    # A fixed, valid timestamp avoids depending on the host clock/timezone.
    # Layout: sec, min, hour, day, month, year (2 bytes), 0, 0.
    year = 2024
    return bytes((0, 0, 0, 1, 1, year & 0xFF, (year >> 8) & 0xFF, 0))


def _pack_dirent(
    mode: int,
    length: int,
    cluster: int,
    name: str,
    dir_entry: int = 0,
    attr: int = 0,
    created: Optional[bytes] = None,
    modified: Optional[bytes] = None,
) -> bytes:
    created_b = created or _ps2_timestamp_bytes()
    modified_b = modified or created_b
    name_b = name.encode("ascii", errors="replace")[:31].ljust(32, b"\x00")
    return struct.pack(
        "<HHI8sII8sI28s32s416s",
        mode & 0xFFFF,
        0,
        length & 0xFFFFFFFF,
        created_b,
        cluster & 0xFFFFFFFF,
        dir_entry & 0xFFFFFFFF,
        modified_b,
        attr & 0xFFFFFFFF,
        b"\x00" * 28,
        name_b,
        b"\x00" * 416,
    )


def _pack_superblock(g: VmcGeometry) -> bytes:
    buf = bytearray(0x154)
    buf[0:28] = VMC_MAGIC
    version = VMC_VERSION + b"\x00" * (12 - len(VMC_VERSION))
    buf[0x1C:0x28] = version[:12]

    struct.pack_into("<H", buf, 0x28, g.page_size)
    struct.pack_into("<H", buf, 0x2A, g.pages_per_cluster)
    struct.pack_into("<H", buf, 0x2C, g.pages_per_block)
    struct.pack_into("<H", buf, 0x2E, 0xFF00)
    struct.pack_into("<I", buf, 0x30, g.clusters_per_card)
    struct.pack_into("<I", buf, 0x34, g.alloc_offset)
    struct.pack_into("<I", buf, 0x38, g.alloc_end)
    struct.pack_into("<I", buf, 0x3C, 0)  # rootdir_cluster
    struct.pack_into("<I", buf, 0x40, g.good_block1)
    struct.pack_into("<I", buf, 0x44, g.good_block2)

    # ifc_list at 0x50
    for i in range(32):
        value = g.first_ifc + i if i < g.indirect_fat_clusters else 0
        struct.pack_into("<I", buf, 0x50 + i * 4, value)

    # bad_block_list at 0xD0
    for i in range(32):
        struct.pack_into("<I", buf, 0xD0 + i * 4, 0xFFFFFFFF)

    buf[0x150] = 2  # card type: PS2 memory card
    buf[0x151] = 0x2B  # compatible with mymc defaults
    return bytes(buf)


class VmcFormatter:
    """Create a blank, formatted PS2 memory-card image (raw 512-byte pages)."""

    @staticmethod
    def format_image(size_mb: int) -> bytes:
        g = vmc_geometry(size_mb)
        total_bytes = g.pages_per_card * g.page_size
        image = bytearray(total_bytes)

        # --- FAT ---------------------------------------------------------
        fat_entries = [0] * g.fat_entries_count
        for i in range(g.fat_entries_count - 1, g.alloc_end - 1, -1):
            fat_entries[i] = FAT_CHAIN_END
        for i in range(g.alloc_end - 1, 0, -1):
            fat_entries[i] = FAT_FREE
        fat_entries[0] = FAT_CHAIN_END

        entries_per_cluster = g.cluster_size // 4
        first_fat_cluster = g.first_ifc + g.indirect_fat_clusters

        # --- Indirect FAT cluster(s) ------------------------------------
        for ifc_index in range(g.indirect_fat_clusters):
            ifc_cluster = g.first_ifc + ifc_index
            offset = ifc_cluster * g.cluster_size
            for j in range(entries_per_cluster):
                fat_cluster_index = ifc_index * entries_per_cluster + j
                value = (
                    first_fat_cluster + fat_cluster_index
                    if fat_cluster_index < g.fat_clusters
                    else 0xFFFFFFFF
                )
                struct.pack_into("<I", image, offset + j * 4, value)

        # --- FAT clusters -------------------------------------------------
        for fat_index in range(g.fat_clusters):
            actual_cluster = first_fat_cluster + fat_index
            offset = actual_cluster * g.cluster_size
            slice_entries = fat_entries[
                fat_index * entries_per_cluster:(fat_index + 1) * entries_per_cluster
            ]
            packed = struct.pack(f"<{entries_per_cluster}I", *slice_entries)
            image[offset:offset + len(packed)] = packed

        # --- Superblock ---------------------------------------------------
        sb = _pack_superblock(g)
        image[0:len(sb)] = sb

        # --- Root directory ----------------------------------------------
        root_offset = g.alloc_offset * g.cluster_size
        dot = _pack_dirent(
            DF_READ | DF_WRITE | DF_EXECUTE | DF_DIR | DF_0400 | DF_EXISTS,
            length=2,
            cluster=0,
            name=".",
        )
        dotdot = _pack_dirent(
            DF_WRITE | DF_EXECUTE | DF_DIR | DF_0400 | DF_HIDDEN | DF_EXISTS,
            length=0,
            cluster=0,
            name="..",
        )
        image[root_offset:root_offset + 512] = dot
        image[root_offset + 512:root_offset + 1024] = dotdot

        # --- Erase backup block 2 to 0xFF (mymc does this) ----------------
        backup_offset = g.good_block2 * g.pages_per_block * g.page_size
        backup_len = g.pages_per_block * g.page_size
        image[backup_offset:backup_offset + backup_len] = b"\xFF" * backup_len

        return bytes(image)


def create_vmc(
    vmc_dir: str | os.PathLike[str],
    game_id: str,
    size_mb: int = 8,
    slot: int = 0,
    overwrite: bool = False,
    progress: Optional[ProgressCallback] = None,
) -> Path:
    """Create `VMC/<GAME_ID>_<slot>.bin`."""
    if slot not in (0, 1):
        raise VmcError("VMC slot must be 0 or 1")
    norm_id = normalize_game_id(game_id)
    out_dir = Path(vmc_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{norm_id}_{slot}.bin"

    if out_path.exists() and not overwrite:
        expected = size_mb * 1024 * 1024
        if out_path.stat().st_size == expected:
            _emit(progress, f"VMC already exists: {out_path.name}", 1, 1)
            return out_path
        raise VmcError(
            f"{out_path} already exists but is {out_path.stat().st_size} bytes; "
            f"expected {expected}.  Back it up or pass overwrite=True."
        )

    _emit(progress, f"Formatting {size_mb} MB VMC", 0, 2)
    image = VmcFormatter.format_image(size_mb)
    _emit(progress, f"Writing {out_path.name}", 1, 2)
    out_path.write_bytes(image)
    _emit(progress, f"Created {out_path.name}", 2, 2)
    return out_path


# ---------------------------------------------------------------------------
# Per-game CFG files
# ---------------------------------------------------------------------------

def read_game_cfg(cfg_dir: str | os.PathLike[str], game_id: str) -> dict[str, str]:
    path = Path(cfg_dir) / f"{normalize_game_id(game_id)}.cfg"
    if not path.is_file():
        return {}
    result: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        result[key.strip()] = value.strip()
    return result


def write_game_cfg(
    cfg_dir: str | os.PathLike[str],
    game_id: str,
    values: dict[str, str],
    progress: Optional[ProgressCallback] = None,
) -> Path:
    out_dir = Path(cfg_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{normalize_game_id(game_id)}.cfg"
    existing = read_game_cfg(out_dir, game_id)
    existing.update(values)
    lines = [f"{k}={v}" for k, v in existing.items()]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    _emit(progress, f"Updated {path.name}", 1, 1)
    return path


def assign_vmc_to_game_cfg(
    cfg_dir: str | os.PathLike[str],
    game_id: str,
    vmc_filename: str,
    slot: int = 0,
    progress: Optional[ProgressCallback] = None,
) -> Path:
    """
    Write `$VMC_0=<vmc_filename>` or `$VMC_1=<vmc_filename>` into
    `CFG/<GAME_ID>.cfg`.
    """
    if slot not in (0, 1):
        raise VmcError("VMC slot must be 0 or 1")
    key = f"$VMC_{slot}"
    return write_game_cfg(cfg_dir, game_id, {key: vmc_filename}, progress=progress)


# ---------------------------------------------------------------------------
# High-level convenience pipelines
# ---------------------------------------------------------------------------

def prepare_iso_for_opl(
    source_path: str | os.PathLike[str],
    opl_root: str | os.PathLike[str],
    title_db: Optional[TitleDatabase] = None,
    convert_cue: bool = True,
    progress: Optional[ProgressCallback] = None,
) -> Path:
    """
    End-to-end for a single ISO or BIN/CUE:
      1. convert CUE to a temporary ISO if needed;
      2. inspect and extract Game ID / title;
      3. route into CD/ or DVD/ with OPL naming.
    """
    src = Path(source_path)
    temp_iso: Optional[Path] = None
    try:
        if src.suffix.lower() == ".cue" and convert_cue:
            temp_iso = Path(tempfile.mkstemp(suffix=".iso", prefix="opl_")[1])
            convert_bin_cue_to_iso(src, temp_iso, progress=progress)
            inspect_target = temp_iso
        else:
            inspect_target = src

        disc = inspect_disc(inspect_target, title_db=title_db, progress=progress)
        if temp_iso is not None:
            disc.iso_path = temp_iso
            disc.source_path = temp_iso
        return route_iso(disc, opl_root, copy=False, progress=progress)
    finally:
        if temp_iso is not None and temp_iso.exists():
            temp_iso.unlink(missing_ok=True)


def prepare_large_game_for_usb(
    source_path: str | os.PathLike[str],
    drive_root: str | os.PathLike[str],
    title_db: Optional[TitleDatabase] = None,
    force_split: bool = False,
    progress: Optional[ProgressCallback] = None,
) -> tuple[list[Path], UlCfgRecord]:
    """
    End-to-end USBExtreme path for a single ISO or BIN/CUE:
      1. convert CUE if necessary;
      2. inspect Game ID / title / media type;
      3. split into 1 GiB `ul.*` chunks and update ul.cfg.
    """
    src = Path(source_path)
    temp_iso: Optional[Path] = None
    try:
        if src.suffix.lower() == ".cue":
            temp_iso = Path(tempfile.mkstemp(suffix=".iso", prefix="opl_")[1])
            convert_bin_cue_to_iso(src, temp_iso, progress=progress)
            inspect_target = temp_iso
        else:
            inspect_target = src

        disc = inspect_disc(inspect_target, title_db=title_db, progress=progress)
        title = disc.title or disc.game_id
        return split_iso_ul(
            inspect_target,
            drive_root,
            disc.game_id,
            title,
            disc.media_type,
            force=force_split,
            progress=progress,
        )
    finally:
        if temp_iso is not None and temp_iso.exists():
            temp_iso.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Demo CLI
# ---------------------------------------------------------------------------

def _demo_cli(argv: list[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="OPL Studio backend demo")
    sub = parser.add_subparsers(dest="command", required=True)

    p_inspect = sub.add_parser("inspect", help="Inspect an ISO or CUE")
    p_inspect.add_argument("path")
    p_inspect.add_argument("--json", action="store_true")

    p_convert = sub.add_parser("convert", help="Convert BIN/CUE to ISO")
    p_convert.add_argument("cue")
    p_convert.add_argument("output")

    p_route = sub.add_parser("route", help="Inspect and route an ISO/CUE")
    p_route.add_argument("path")
    p_route.add_argument("root")

    p_split = sub.add_parser("split", help="Split a large ISO for FAT32/ul.cfg")
    p_split.add_argument("iso")
    p_split.add_argument("root")
    p_split.add_argument("--force", action="store_true")

    p_vmc = sub.add_parser("vmc", help="Create a VMC and assign it in CFG")
    p_vmc.add_argument("game_id")
    p_vmc.add_argument("root")
    p_vmc.add_argument("--size", type=int, default=8, choices=(8, 16, 32, 64))
    p_vmc.add_argument("--slot", type=int, default=0, choices=(0, 1))

    args = parser.parse_args(argv)

    def progress(msg: str, cur: int, total: int) -> None:
        print(f"[{cur}/{total}] {msg}")

    try:
        if args.command == "inspect":
            disc = inspect_disc(args.path, progress=progress)
            if args.json:
                print(json.dumps(disc.__dict__, default=str, indent=2))
            else:
                print(f"Game ID : {disc.game_id}")
                print(f"Title   : {disc.title}")
                print(f"VMODE   : {disc.vmode}")
                print(f"Media   : {disc.media_label}")
                print(f"Size    : {disc.iso_size} bytes")
                print(f"Layout  : {disc.layout_name}")
            return 0

        if args.command == "convert":
            convert_bin_cue_to_iso(args.cue, args.output, progress=progress)
            return 0

        if args.command == "route":
            init_opl_hierarchy(args.root, progress=progress)
            prepare_iso_for_opl(args.path, args.root, progress=progress)
            return 0

        if args.command == "split":
            chunks, record = prepare_large_game_for_usb(
                args.iso, args.root, force_split=args.force, progress=progress
            )
            print(f"Created {len(chunks)} chunk(s); ul.cfg record: {record}")
            return 0

        if args.command == "vmc":
            init_opl_hierarchy(args.root, progress=progress)
            vmc_path = create_vmc(
                Path(args.root) / "VMC",
                args.game_id,
                size_mb=args.size,
                slot=args.slot,
                progress=progress,
            )
            assign_vmc_to_game_cfg(
                Path(args.root) / "CFG",
                args.game_id,
                vmc_path.name,
                slot=args.slot,
                progress=progress,
            )
            print(f"Created and assigned {vmc_path.name}")
            return 0

    except OplError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(_demo_cli(sys.argv[1:]))