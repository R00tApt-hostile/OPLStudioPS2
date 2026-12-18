# main.py
"""
OPL Studio - Modern desktop GUI for preparing PS2 libraries for Open PS2 Loader.

Requires:
    pip install PySide6
    pip install Pillow  (for artwork)

Runs on Python 3.11+ alongside opl_core.py and opl_scraper.py.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Sequence

from PySide6.QtCore import (
    Property, QEasingCurve, QPropertyAnimation, QRect, QSize, Qt,
    QThread, QTimer, Signal, Slot, QPoint,
)
from PySide6.QtGui import (
    QBrush, QColor, QFont, QIcon, QPainter, QPainterPath, QPen,
    QPixmap, QDragEnterEvent, QDropEvent, QImage, QCursor,
)
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QGridLayout, QFormLayout, QLabel, QPushButton, QLineEdit,
    QComboBox, QFileDialog, QFrame, QScrollArea, QStackedWidget,
    QProgressBar, QMessageBox, QSizePolicy, QSpacerItem,
    QGraphicsDropShadowEffect, QTextEdit, QDialog, QDialogButtonBox,
    QCheckBox, QToolButton, QSplitter,
)

sys.path.insert(0, str(Path(__file__).parent))

from opl_core import (
    DiscInfo, TitleDatabase, CD_MEDIA_BYTE, DVD_MEDIA_BYTE,
    FAT32_MAX_FILE, UL_CHUNK_SIZE, CD_SIZE_LIMIT, OPL_FOLDERS,
    OplError, IsoError, CueError, VmcError, SplitError,
    inspect_disc, convert_bin_cue_to_iso, init_opl_hierarchy,
    is_fat32, route_iso, split_iso_ul, create_vmc, assign_vmc_to_game_cfg,
    read_game_cfg, write_game_cfg, read_ul_cfg, normalize_game_id,
)
from opl_scraper import (
    ArtDownloader, OplScraper, generate_game_cfg, assign_vmc_to_cfg,
    COMPAT_MODE_BITS, compatibility_bitmask,
)


# =========================================================================
# THEME
# =========================================================================

QSS = """
* {
    color: #E5E7EB;
    font-family: "Inter", "Segoe UI", "SF Pro Display", -apple-system, sans-serif;
    font-size: 13px;
}
QMainWindow, QWidget#CentralWidget {
    background-color: #0F1117;
}
QWidget#Sidebar {
    background-color: #141720;
    border-right: 1px solid #232838;
}
QLabel#SidebarLogo {
    color: #FFFFFF;
    font-size: 20px;
    font-weight: 700;
    letter-spacing: 0.3px;
}
QLabel#SidebarSub {
    color: #8B92A5;
    font-size: 11px;
    font-weight: 500;
}
QPushButton#NavButton {
    background-color: transparent;
    color: #8B92A5;
    border: none;
    border-radius: 10px;
    padding: 11px 16px;
    text-align: left;
    font-size: 13px;
    font-weight: 500;
}
QPushButton#NavButton:hover {
    background-color: #1E2230;
    color: #E5E7EB;
}
QPushButton#NavButton[active="true"] {
    background-color: #1E2A44;
    color: #60A5FA;
    font-weight: 600;
}
QLabel#PageTitle {
    color: #FFFFFF;
    font-size: 26px;
    font-weight: 700;
    letter-spacing: -0.5px;
}
QLabel#PageSubtitle {
    color: #8B92A5;
    font-size: 13px;
    font-weight: 400;
}
QLabel#SectionTitle {
    color: #E5E7EB;
    font-size: 13px;
    font-weight: 600;
    letter-spacing: 0.2px;
}
QLabel#MutedText {
    color: #8B92A5;
    font-size: 12px;
}
QFrame#Card {
    background-color: #181B24;
    border: 1px solid #232838;
    border-radius: 12px;
}
QFrame#CardFlat {
    background-color: #141720;
    border: 1px solid #232838;
    border-radius: 10px;
}
QPushButton#PrimaryButton {
    background-color: #3B82F6;
    color: white;
    border: none;
    border-radius: 10px;
    padding: 14px 24px;
    font-size: 14px;
    font-weight: 600;
}
QPushButton#PrimaryButton:hover {
    background-color: #2563EB;
}
QPushButton#PrimaryButton:pressed {
    background-color: #1D4ED8;
}
QPushButton#PrimaryButton:disabled {
    background-color: #232838;
    color: #5A6275;
}
QPushButton#SecondaryButton {
    background-color: #232838;
    color: #E5E7EB;
    border: 1px solid #2A2F3E;
    border-radius: 10px;
    padding: 9px 16px;
    font-size: 12px;
    font-weight: 500;
}
QPushButton#SecondaryButton:hover {
    background-color: #2A2F3E;
    border-color: #3B82F6;
}
QPushButton#SecondaryButton:disabled {
    background-color: #1A1E28;
    color: #4A5060;
    border-color: #1E2230;
}
QPushButton#GhostButton {
    background-color: transparent;
    color: #8B92A5;
    border: none;
    border-radius: 8px;
    padding: 6px 10px;
    font-size: 12px;
}
QPushButton#GhostButton:hover {
    background-color: #1E2230;
    color: #E5E7EB;
}
QPushButton#DangerButton {
    background-color: transparent;
    color: #EF4444;
    border: 1px solid #EF4444;
    border-radius: 10px;
    padding: 9px 16px;
    font-size: 12px;
    font-weight: 500;
}
QPushButton#DangerButton:hover {
    background-color: #3B1010;
}
QComboBox {
    background-color: #141720;
    border: 1px solid #232838;
    border-radius: 10px;
    padding: 9px 14px;
    color: #E5E7EB;
    font-size: 13px;
    min-height: 20px;
}
QComboBox:hover {
    border-color: #3B82F6;
}
QComboBox:focus {
    border-color: #3B82F6;
}
QComboBox::drop-down {
    border: none;
    width: 30px;
}
QComboBox::down-arrow {
    image: none;
    width: 0;
    height: 0;
    border-left: 5px solid transparent;
    border-right: 5px solid transparent;
    border-top: 6px solid #8B92A5;
    margin-right: 10px;
}
QComboBox QAbstractItemView {
    background-color: #181B24;
    border: 1px solid #2A2F3E;
    border-radius: 8px;
    selection-background-color: #1E2A44;
    selection-color: #60A5FA;
    padding: 4px;
    outline: none;
    color: #E5E7EB;
}
QLineEdit {
    background-color: #141720;
    border: 1px solid #232838;
    border-radius: 10px;
    padding: 9px 14px;
    color: #E5E7EB;
    font-size: 13px;
    min-height: 20px;
}
QLineEdit:focus {
    border-color: #3B82F6;
}
QProgressBar {
    background-color: #1A1E28;
    border: none;
    border-radius: 5px;
    height: 6px;
    text-align: center;
    color: transparent;
}
QProgressBar::chunk {
    background-color: #3B82F6;
    border-radius: 5px;
}
QScrollArea {
    background-color: transparent;
    border: none;
}
QScrollBar:vertical {
    background-color: transparent;
    width: 10px;
    margin: 0;
}
QScrollBar::handle:vertical {
    background-color: #2A2F3E;
    border-radius: 5px;
    min-height: 30px;
}
QScrollBar::handle:vertical:hover {
    background-color: #3B82F6;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0;
    background: transparent;
}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: transparent;
}
QScrollBar:horizontal {
    background-color: transparent;
    height: 10px;
    margin: 0;
}
QScrollBar::handle:horizontal {
    background-color: #2A2F3E;
    border-radius: 5px;
    min-width: 30px;
}
QScrollBar::handle:horizontal:hover {
    background-color: #3B82F6;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0;
    background: transparent;
}
QTextEdit {
    background-color: #141720;
    border: 1px solid #232838;
    border-radius: 10px;
    padding: 10px;
    color: #8B92A5;
    font-family: "JetBrains Mono", "Consolas", monospace;
    font-size: 11px;
    selection-background-color: #1E2A44;
}
QFrame#DrawerPanel {
    background-color: #181B24;
    border-left: 1px solid #232838;
}
QLabel#GameIdPill {
    background-color: #1E2A44;
    color: #60A5FA;
    border-radius: 5px;
    padding: 3px 8px;
    font-family: "JetBrains Mono", "Consolas", monospace;
    font-size: 10px;
    font-weight: 600;
}
"""


# =========================================================================
# UTILITIES
# =========================================================================

def format_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    value = float(num_bytes)
    for unit in ("KB", "MB", "GB", "TB"):
        value /= 1024.0
        if value < 1024:
            return f"{value:.1f} {unit}"
    return f"{value:.1f} PB"


def detect_drives() -> list[dict]:
    """Detect mounted drives (removable first)."""
    drives: list[dict] = []
    seen: set[str] = set()

    if sys.platform.startswith("win"):
        import string
        import ctypes
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        for letter in string.ascii_uppercase:
            root = f"{letter}:\\"
            if not os.path.exists(root):
                continue
            dtype = kernel32.GetDriveTypeW(root)
            # 2 = removable, 3 = fixed
            if dtype not in (2, 3):
                continue
            try:
                usage = shutil.disk_usage(root)
                if usage.total == 0:
                    continue
            except OSError:
                continue
            drives.append({
                "path": root,
                "label": f"{letter}:",
                "total": usage.total,
                "free": usage.free,
                "removable": dtype == 2,
            })
            seen.add(root)
    else:
        bases = ["/media", "/mnt", "/run/media", "/Volumes"]
        candidates: list[str] = []
        for base in bases:
            if not os.path.isdir(base):
                continue
            try:
                for entry in os.listdir(base):
                    path = os.path.join(base, entry)
                    if not os.path.isdir(path):
                        continue
                    if os.path.ismount(path):
                        candidates.append(path)
                    else:
                        try:
                            for sub in os.listdir(path):
                                subpath = os.path.join(path, sub)
                                if os.path.ismount(subpath):
                                    candidates.append(subpath)
                        except OSError:
                            pass
            except OSError:
                pass
        for path in candidates:
            if path in seen:
                continue
            try:
                usage = shutil.disk_usage(path)
                if usage.total == 0:
                    continue
            except OSError:
                continue
            drives.append({
                "path": path,
                "label": os.path.basename(path) or path,
                "total": usage.total,
                "free": usage.free,
                "removable": True,
            })
            seen.add(path)

    drives.sort(key=lambda d: (not d["removable"], d["label"].lower()))
    return drives


def _safe_fat32(path: Path) -> bool:
    try:
        return bool(is_fat32(path))
    except Exception:
        return False


def _opl_title_filename(game_id: str, title: Optional[str]) -> str:
    """Mirror of opl_core._opl_title_filename."""
    def clean(text: str) -> str:
        cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1F]', "_", text).strip(" .")
        return cleaned or "UNKNOWN"

    game_part = clean(game_id)
    if title:
        title_part = clean(title)
        max_title = max(1, 255 - len(game_part) - 2 - 4)
        return f"{game_part}.{title_part[:max_title]}.iso"
    return f"{game_part}.iso"


def scan_drive_games(opl_root: Path) -> list[dict]:
    """Scan an OPL drive and return structured game info."""
    games: list[dict] = []

    # ISOs in DVD/ and CD/
    for folder_name in ("DVD", "CD"):
        folder = opl_root / folder_name
        if not folder.exists():
            continue
        for iso in sorted(folder.glob("*.iso"), key=lambda p: p.name.lower()):
            stem = iso.stem
            game_id = stem
            title = None
            parts = stem.split(".", 1)
            try:
                game_id = normalize_game_id(parts[0])
            except OplError:
                game_id = parts[0].upper()
            if len(parts) > 1:
                title = parts[1].replace("_", " ")

            try:
                size = iso.stat().st_size
            except OSError:
                size = 0

            games.append({
                "game_id": game_id,
                "title": title or game_id,
                "path": str(iso),
                "media_type": folder_name,
                "size": size,
                "split": False,
            })

    # Split games via ul.cfg
    if (opl_root / "ul.cfg").exists():
        try:
            records = read_ul_cfg(opl_root)
        except Exception:
            records = []
        for record in records:
            size = 0
            for chunk in opl_root.glob(f"ul.*.{record.game_id}.*"):
                try:
                    size += chunk.stat().st_size
                except OSError:
                    pass
            games.append({
                "game_id": record.game_id,
                "title": record.name or record.game_id,
                "path": str(opl_root),
                "media_type": "CD" if record.media == CD_MEDIA_BYTE else "DVD",
                "size": size,
                "split": True,
                "parts": record.parts,
            })

    # Enhance with ART / CFG / VMC status
    art_dir = opl_root / "ART"
    cfg_dir = opl_root / "CFG"
    vmc_dir = opl_root / "VMC"

    for game in games:
        gid = game["game_id"]

        art_found: list[str] = []
        if art_dir.exists():
            for suffix, label in (
                ("_COV.jpg", "COV"), ("_COV.png", "COV"),
                ("_COV2.jpg", "COV2"), ("_COV2.png", "COV2"),
                ("_LAB.jpg", "LAB"), ("_LAB.png", "LAB"),
                ("_ICO.png", "ICO"),
                ("_BG.jpg", "BG"), ("_BG.png", "BG"),
                ("_LGO.png", "LGO"),
                ("_SCR.jpg", "SCR"), ("_SCR2.jpg", "SCR2"),
            ):
                if (art_dir / f"{gid}{suffix}").exists() and label not in art_found:
                    art_found.append(label)
        game["art"] = art_found
        game["has_art"] = bool(art_found)

        cfg_path = cfg_dir / f"{gid}.cfg" if cfg_dir.exists() else None
        game["has_cfg"] = bool(cfg_path and cfg_path.exists())
        game["cfg"] = read_game_cfg(cfg_dir, gid) if game["has_cfg"] else {}

        vmc_found: list[tuple[int, str]] = []
        if vmc_dir.exists():
            for slot in (0, 1):
                vmc_path = vmc_dir / f"{gid}_{slot}.bin"
                if vmc_path.exists():
                    vmc_found.append((slot, vmc_path.name))
        game["vmc"] = vmc_found
        game["has_vmc"] = bool(vmc_found)

    return games


# =========================================================================
# WORKERS
# =========================================================================

class BatchProcessWorker(QThread):
    """Process an entire source folder end-to-end."""

    log = Signal(str)
    progress = Signal(str, int, int)                  # message, current, total
    file_progress = Signal(str, int, int, float)      # filename, done, total, MB/s
    game_done = Signal(dict)
    finished_all = Signal(list)

    def __init__(
        self,
        source_folder: str,
        target_drive: str,
        options: dict,
        title_db: TitleDatabase,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.source_folder = Path(source_folder)
        self.target_drive = Path(target_drive)
        self.options = dict(options)
        self.title_db = title_db
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def _is_cancelled(self) -> bool:
        return self._cancelled

    # -- discovery --------------------------------------------------------

    def _find_games(self) -> list[Path]:
        patterns = ("*.iso", "*.ISO", "*.cue", "*.CUE", "*.zso", "*.ZSO")
        files: list[Path] = []
        for pattern in patterns:
            files.extend(self.source_folder.glob(pattern))

        seen: set[tuple[Path, str]] = set()
        unique: list[Path] = []
        for f in files:
            key = (f.parent, f.stem.lower())
            if key not in seen:
                seen.add(key)
                unique.append(f)
        unique.sort(key=lambda p: p.name.lower())
        return unique

    # -- entry point ------------------------------------------------------

    def run(self) -> None:
        results: list[dict] = []
        try:
            games = self._find_games()
        except Exception as exc:
            self.log.emit(f"Scan failed: {exc}")
            self.finished_all.emit(results)
            return

        total = len(games)
        if total == 0:
            self.log.emit("No game images found in source folder.")
            self.finished_all.emit(results)
            return

        self.progress.emit(f"Found {total} game(s)", 0, total)

        for idx, game_file in enumerate(games):
            if self._cancelled:
                self.log.emit("Cancelled.")
                break
            self.progress.emit(f"Processing {game_file.name}", idx, total)
            result = self._process_game(game_file)
            results.append(result)
            self.game_done.emit(result)

        self.progress.emit("Complete", total, total)
        self.finished_all.emit(results)

    # -- per-game pipeline ------------------------------------------------

    def _process_game(self, game_file: Path) -> dict:
        result = {
            "source": str(game_file),
            "game_id": None,
            "title": None,
            "status": "processing",
            "error": None,
            "destination": None,
            "split": False,
            "art_status": None,
            "cfg_status": None,
            "vmc_status": None,
        }

        temp_iso: Optional[Path] = None
        try:
            # 1. Convert CUE if requested
            if game_file.suffix.lower() == ".cue" and self.options.get("convert_cue", True):
                self.log.emit(f"Converting {game_file.name} → ISO...")
                fd, tmp_name = tempfile.mkstemp(suffix=".iso", prefix="oplstudio_")
                os.close(fd)
                temp_iso = Path(tmp_name)

                def cb(msg: str, cur: int, tot: int) -> None:
                    self.progress.emit(msg, cur, tot)

                convert_bin_cue_to_iso(game_file, temp_iso, progress=cb)
                iso_to_process = temp_iso
            elif game_file.suffix.lower() == ".cue":
                iso_to_process = game_file
            else:
                iso_to_process = game_file

            # 2. Inspect
            self.log.emit(f"Inspecting {iso_to_process.name}...")
            disc = inspect_disc(iso_to_process, title_db=self.title_db)
            result["game_id"] = disc.game_id
            result["title"] = disc.title
            self.log.emit(f"  → {disc.game_id} · {disc.title or 'Unknown'} · {disc.media_label}")

            # 3. Route or split
            fat32 = _safe_fat32(self.target_drive)
            needs_split = (
                self.options.get("auto_split", True)
                and fat32
                and disc.iso_size > FAT32_MAX_FILE
            )

            if needs_split:
                self.log.emit(f"Splitting {disc.game_id} into 1 GiB chunks...")
                title = disc.title or disc.game_id
                split_iso_ul(
                    iso_to_process,
                    self.target_drive,
                    disc.game_id,
                    title,
                    disc.media_type,
                    force=False,
                )
                result["destination"] = str(self.target_drive)
                result["split"] = True
            else:
                self.log.emit(f"Routing {disc.game_id} → {disc.media_label}/")
                self._route_with_progress(disc, iso_to_process, result)

            # 4. Art
            if self.options.get("download_art", True):
                try:
                    self.log.emit(f"Downloading art for {disc.game_id}...")
                    downloader = ArtDownloader(
                        self.target_drive / "ART",
                        progress=lambda m, c, t: self.log.emit(m),
                    )
                    art_results = downloader.download_game(disc.game_id)
                    downloaded = sum(1 for r in art_results if r.status == "downloaded")
                    missing = sum(1 for r in art_results if r.status == "missing")
                    result["art_status"] = f"{downloaded} found, {missing} missing"
                except Exception as exc:
                    result["art_status"] = f"failed: {exc}"
                    self.log.emit(f"Art failed: {exc}")

            # 5. CFG
            if self.options.get("generate_cfg", True):
                try:
                    generate_game_cfg(
                        self.target_drive / "CFG",
                        disc.game_id,
                        title=disc.title or disc.game_id,
                    )
                    result["cfg_status"] = "created"
                except Exception as exc:
                    result["cfg_status"] = f"failed: {exc}"
                    self.log.emit(f"CFG failed: {exc}")

            # 6. VMC
            if self.options.get("create_vmc", True):
                try:
                    vmc_path = create_vmc(
                        self.target_drive / "VMC",
                        disc.game_id,
                        size_mb=8,
                        slot=0,
                    )
                    assign_vmc_to_game_cfg(
                        self.target_drive / "CFG",
                        disc.game_id,
                        vmc_path.name,
                        slot=0,
                    )
                    result["vmc_status"] = "created"
                except Exception as exc:
                    result["vmc_status"] = f"failed: {exc}"
                    self.log.emit(f"VMC failed: {exc}")

            result["status"] = "done"

        except Exception as exc:
            result["status"] = "error"
            result["error"] = str(exc)
            self.log.emit(f"Error: {exc}")
        finally:
            if temp_iso is not None and temp_iso.exists():
                try:
                    temp_iso.unlink()
                except OSError:
                    pass
        return result

    # -- copy with progress -----------------------------------------------

    def _route_with_progress(
        self,
        disc: DiscInfo,
        iso_path: Path,
        result: dict,
    ) -> None:
        folder = self.target_drive / ("CD" if disc.is_cd else "DVD")
        folder.mkdir(parents=True, exist_ok=True)
        filename = _opl_title_filename(disc.game_id, disc.title)
        destination = folder / filename

        if iso_path.resolve() == destination.resolve():
            result["destination"] = str(destination)
            return

        total = iso_path.stat().st_size
        copied = 0
        start = time.monotonic()
        last_emit = start
        chunk_size = 4 * 1024 * 1024

        with iso_path.open("rb") as src, destination.open("wb") as dst:
            while True:
                if self._is_cancelled():
                    dst.close()
                    try:
                        destination.unlink()
                    except OSError:
                        pass
                    raise OplError("Cancelled")
                buf = src.read(chunk_size)
                if not buf:
                    break
                dst.write(buf)
                copied += len(buf)
                now = time.monotonic()
                if now - last_emit >= 0.1:
                    elapsed = now - start
                    mbps = (copied / elapsed) / (1024 * 1024) if elapsed > 0 else 0.0
                    self.file_progress.emit(destination.name, copied, total, mbps)
                    last_emit = now

        try:
            shutil.copystat(iso_path, destination)
        except Exception:
            pass

        self.file_progress.emit(destination.name, total, total, 0.0)
        result["destination"] = str(destination)


class DriveScanWorker(QThread):
    """Scan an OPL drive for games with ART/CFG/VMC status."""

    game_found = Signal(dict)
    finished_all = Signal(list)

    def __init__(self, opl_root: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.opl_root = Path(opl_root)

    def run(self) -> None:
        try:
            games = scan_drive_games(self.opl_root)
        except Exception:
            games = []
        for g in games:
            self.game_found.emit(g)
        self.finished_all.emit(games)


class VmcCreateWorker(QThread):
    """Create a VMC and assign it to CFG."""

    done = Signal(str, str)  # vmc filename, error (empty on success)

    def __init__(
        self,
        opl_root: str,
        game_id: str,
        size_mb: int,
        slot: int,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.opl_root = Path(opl_root)
        self.game_id = game_id
        self.size_mb = size_mb
        self.slot = slot

    def run(self) -> None:
        try:
            vmc_path = create_vmc(
                self.opl_root / "VMC",
                self.game_id,
                size_mb=self.size_mb,
                slot=self.slot,
                overwrite=False,
            )
            assign_vmc_to_cfg(
                self.opl_root / "CFG",
                self.game_id,
                vmc_path.name,
                slot=self.slot,
            )
            self.done.emit(vmc_path.name, "")
        except Exception as exc:
            self.done.emit("", str(exc))


class ArtRefreshWorker(QThread):
    """Download art for a single game."""

    done = Signal(str, str)  # summary, error

    def __init__(
        self,
        opl_root: str,
        game_id: str,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.opl_root = Path(opl_root)
        self.game_id = game_id

    def run(self) -> None:
        try:
            downloader = ArtDownloader(self.opl_root / "ART")
            results = downloader.download_game(self.game_id)
            got = sum(1 for r in results if r.status == "downloaded")
            skipped = sum(1 for r in results if r.status == "skipped")
            self.done.emit(f"{got} new, {skipped} existing", "")
        except Exception as exc:
            self.done.emit("", str(exc))


# =========================================================================
# CUSTOM WIDGETS
# =========================================================================

class ToggleSwitch(QWidget):
    """Custom styled toggle switch with label."""

    toggled = Signal(bool)

    def __init__(self, label: str = "", checked: bool = False, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._checked = bool(checked)
        self._label = label
        self._position = 1.0 if self._checked else 0.0
        self.setMinimumHeight(34)
        self.setCursor(Qt.PointingHandCursor)
        self._anim = QPropertyAnimation(self, b"position", self)
        self._anim.setDuration(160)
        self._anim.setEasingCurve(QEasingCurve.InOutCubic)

    def get_position(self) -> float:
        return self._position

    def set_position(self, value: float) -> None:
        self._position = float(value)
        self.update()

    position = Property(float, get_position, set_position)

    def isChecked(self) -> bool:
        return self._checked

    def setChecked(self, value: bool) -> None:
        value = bool(value)
        if self._checked == value:
            return
        self._checked = value
        self._anim.stop()
        self._anim.setStartValue(self._position)
        self._anim.setEndValue(1.0 if value else 0.0)
        self._anim.start()
        self.toggled.emit(value)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.setChecked(not self._checked)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        track_w = 40
        track_h = 22
        track_y = (self.height() - track_h) // 2

        track_color = QColor("#3B82F6") if self._checked else QColor("#2A2F3E")
        painter.setPen(Qt.NoPen)
        painter.setBrush(track_color)
        painter.drawRoundedRect(0, track_y, track_w, track_h, 11, 11)

        thumb_size = 18
        thumb_x = 2 + self._position * (track_w - thumb_size - 4)
        thumb_y = track_y + 2
        painter.setBrush(QColor("#FFFFFF"))
        painter.drawEllipse(int(thumb_x), thumb_y, thumb_size, thumb_size)

        if self._label:
            painter.setPen(QColor("#E5E7EB"))
            font = painter.font()
            font.setPointSize(10)
            painter.setFont(font)
            text_rect = QRect(track_w + 12, 0, self.width() - track_w - 12, self.height())
            painter.drawText(text_rect, Qt.AlignVCenter | Qt.AlignLeft, self._label)


class DropZone(QFrame):
    """Drag-and-drop zone for a folder."""

    folderSelected = Signal(str)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setMinimumHeight(130)
        self.setStyleSheet("""
            QFrame {
                background-color: #141720;
                border: 2px dashed #2A2F3E;
                border-radius: 12px;
            }
            QFrame[drag="true"] {
                border-color: #3B82F6;
                background-color: #1A2338;
            }
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(6)

        title = QLabel("Drop a games folder here")
        title.setStyleSheet("font-size: 14px; font-weight: 600; color: #E5E7EB; border: none;")
        title.setAlignment(Qt.AlignCenter)
        layout.addWidget(title)

        subtitle = QLabel("Accepts .iso, .bin/.cue, .zso")
        subtitle.setStyleSheet("font-size: 11px; color: #8B92A5; border: none;")
        subtitle.setAlignment(Qt.AlignCenter)
        layout.addWidget(subtitle)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            self.setProperty("drag", "true")
            self.style().polish(self)

    def dragLeaveEvent(self, event) -> None:
        self.setProperty("drag", "false")
        self.style().polish(self)

    def dropEvent(self, event: QDropEvent) -> None:
        self.setProperty("drag", "false")
        self.style().polish(self)
        for url in event.mimeData().urls():
            path = url.toLocalFile()
            if os.path.isdir(path):
                self.folderSelected.emit(path)
                return
            if os.path.isfile(path):
                self.folderSelected.emit(os.path.dirname(path))
                return


class StatusBadge(QLabel):
    """Small coloured status pill."""

    def __init__(self, text: str, color: str = "#60A5FA", bg: str = "#1E2A44", parent: Optional[QWidget] = None) -> None:
        super().__init__(text, parent)
        self.setStyleSheet(
            f"background-color: {bg}; color: {color}; "
            f"border-radius: 5px; padding: 3px 8px; "
            f"font-size: 10px; font-weight: 600; letter-spacing: 0.3px;"
        )
        self.setAlignment(Qt.AlignCenter)


class GameCard(QFrame):
    """Visual card for a game in the library grid."""

    clicked = Signal(dict)

    def __init__(self, game: dict, art_dir: Path, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.game = game
        self.setObjectName("Card")
        self.setFixedWidth(196)
        self.setCursor(Qt.PointingHandCursor)
        self.setStyleSheet("""
            QFrame#Card {
                background-color: #181B24;
                border: 1px solid #232838;
                border-radius: 12px;
            }
            QFrame#Card:hover {
                border-color: #3B82F6;
                background-color: #1A1F2E;
            }
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        # Cover art
        cover_label = QLabel()
        cover_label.setFixedHeight(180)
        cover_label.setAlignment(Qt.AlignCenter)
        cover_label.setStyleSheet(
            "background-color: #0F1117; border-radius: 8px; border: none;"
        )
        cover = self._load_cover(art_dir)
        if cover is not None:
            cover_label.setPixmap(cover)
        else:
            cover_label.setText("NO ART")
            cover_label.setStyleSheet(
                "background-color: #0F1117; border-radius: 8px; border: none; "
                "color: #4A5060; font-size: 11px; font-weight: 600;"
            )
        layout.addWidget(cover_label)

        # Title
        title = QLabel(game.get("title") or game["game_id"])
        title.setStyleSheet(
            "color: #E5E7EB; font-size: 12px; font-weight: 600; border: none;"
        )
        title.setWordWrap(False)
        title.setMaximumHeight(18)
        title.setTextInteractionFlags(Qt.NoTextInteraction)
        metrics = title.fontMetrics()
        title.setText(metrics.elidedText(title.text(), Qt.ElideRight, 172))
        layout.addWidget(title)

        # Game ID + media badge
        row = QHBoxLayout()
        row.setSpacing(6)
        id_label = QLabel(game["game_id"])
        id_label.setStyleSheet(
            "background-color: #1E2A44; color: #60A5FA; border-radius: 4px; "
            "padding: 2px 6px; font-family: 'JetBrains Mono', monospace; "
            "font-size: 9px; font-weight: 600; border: none;"
        )
        row.addWidget(id_label)

        media_label = QLabel(game["media_type"])
        media_color = "#60A5FA" if game["media_type"] == "CD" else "#A78BFA"
        media_bg = "#1E2A44" if game["media_type"] == "CD" else "#2A1E44"
        media_label.setStyleSheet(
            f"background-color: {media_bg}; color: {media_color}; "
            f"border-radius: 4px; padding: 2px 6px; font-size: 9px; font-weight: 600; border: none;"
        )
        row.addWidget(media_label)
        row.addStretch()

        size_label = QLabel(format_size(game.get("size", 0)))
        size_label.setStyleSheet("color: #8B92A5; font-size: 10px; border: none;")
        row.addWidget(size_label)
        layout.addLayout(row)

        # Status row
        status_row = QHBoxLayout()
        status_row.setSpacing(4)

        for label, active in (
            ("ART", game.get("has_art", False)),
            ("CFG", game.get("has_cfg", False)),
            ("VMC", game.get("has_vmc", False)),
        ):
            badge = QLabel(("✓ " if active else "✗ ") + label)
            badge.setAlignment(Qt.AlignCenter)
            if active:
                badge.setStyleSheet(
                    "background-color: #0F3A2E; color: #10B981; "
                    "border-radius: 4px; padding: 2px 6px; font-size: 9px; "
                    "font-weight: 600; border: none;"
                )
            else:
                badge.setStyleSheet(
                    "background-color: #1A1E28; color: #4A5060; "
                    "border-radius: 4px; padding: 2px 6px; font-size: 9px; "
                    "font-weight: 600; border: none;"
                )
            status_row.addWidget(badge)
        status_row.addStretch()
        layout.addLayout(status_row)

    def _load_cover(self, art_dir: Path) -> Optional[QPixmap]:
        for suffix in ("_COV.jpg", "_COV.png"):
            cover_path = art_dir / f"{self.game['game_id']}{suffix}"
            if cover_path.exists():
                pix = QPixmap(str(cover_path))
                if not pix.isNull():
                    return pix.scaled(
                        176, 176, Qt.KeepAspectRatio, Qt.SmoothTransformation
                    )
        return None

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self.game)


class GameDrawer(QFrame):
    """Side panel showing game details, art, and compatibility controls."""

    closed = Signal()
    refresh_requested = Signal()

    def __init__(self, opl_root: Path, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.opl_root = opl_root
        self.game: Optional[dict] = None
        self.setObjectName("DrawerPanel")
        self.setMinimumWidth(0)
        self.setMaximumWidth(0)

        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(24, 20, 24, 20)
        self._layout.setSpacing(14)

    # -- public API -------------------------------------------------------

    def load_game(self, game: dict) -> None:
        self.game = game
        self._rebuild()

    # -- rebuild ----------------------------------------------------------

    def _clear(self) -> None:
        while self._layout.count():
            item = self._layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
            elif item.layout():
                self._clear_layout(item.layout())

    def _clear_layout(self, layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
            elif item.layout():
                self._clear_layout(item.layout())

    def _rebuild(self) -> None:
        self._clear()
        if self.game is None:
            return

        g = self.game
        gid = g["game_id"]

        # Header row: title + close button
        header = QHBoxLayout()
        title_label = QLabel(g.get("title") or gid)
        title_label.setStyleSheet(
            "color: #FFFFFF; font-size: 16px; font-weight: 700; border: none;"
        )
        title_label.setWordWrap(True)
        header.addWidget(title_label, 1)

        close_btn = QPushButton("✕")
        close_btn.setObjectName("GhostButton")
        close_btn.setFixedSize(28, 28)
        close_btn.clicked.connect(self.closed.emit)
        header.addWidget(close_btn)
        self._layout.addLayout(header)

        # Game ID + media info
        meta_row = QHBoxLayout()
        meta_row.setSpacing(8)
        id_pill = QLabel(gid)
        id_pill.setObjectName("GameIdPill")
        meta_row.addWidget(id_pill)

        media_lbl = StatusBadge(g["media_type"])
        meta_row.addWidget(media_lbl)

        size_lbl = QLabel(format_size(g.get("size", 0)))
        size_lbl.setStyleSheet("color: #8B92A5; font-size: 11px; border: none;")
        meta_row.addWidget(size_lbl)
        meta_row.addStretch()
        self._layout.addLayout(meta_row)

        # Scroll area for content
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        content = QWidget()
        content.setStyleSheet("background-color: transparent;")
        c_layout = QVBoxLayout(content)
        c_layout.setContentsMargins(0, 0, 0, 0)
        c_layout.setSpacing(14)

        # --- Cover preview ---
        art_dir = self.opl_root / "ART"
        front = art_dir / f"{gid}_COV.jpg"
        if front.exists():
            cover_lbl = QLabel()
            cover_lbl.setAlignment(Qt.AlignCenter)
            cover_lbl.setStyleSheet("background-color: #0F1117; border-radius: 8px; padding: 8px; border: none;")
            pix = QPixmap(str(front))
            if not pix.isNull():
                cover_lbl.setPixmap(pix.scaled(280, 400, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            c_layout.addWidget(cover_lbl)

        # Back + disc small previews
        back = art_dir / f"{gid}_COV2.jpg"
        disc = art_dir / f"{gid}_LAB.jpg"
        if back.exists() or disc.exists():
            row = QHBoxLayout()
            row.setSpacing(8)
            for path, label in ((back, "Back"), (disc, "Label")):
                if path.exists():
                    lbl = QLabel()
                    lbl.setAlignment(Qt.AlignCenter)
                    lbl.setFixedSize(180, 180)
                    lbl.setStyleSheet("background-color: #0F1117; border-radius: 8px; border: none;")
                    pix = QPixmap(str(path))
                    if not pix.isNull():
                        lbl.setPixmap(pix.scaled(170, 170, Qt.KeepAspectRatio, Qt.SmoothTransformation))
                    row.addWidget(lbl)
            row.addStretch()
            c_layout.addLayout(row)

        # --- Compatibility modes ---
        compat_title = QLabel("Compatibility Modes")
        compat_title.setObjectName("SectionTitle")
        c_layout.addWidget(compat_title)

        compat_desc = QLabel("Enable only if the game fails to boot or crashes.")
        compat_desc.setObjectName("MutedText")
        c_layout.addWidget(compat_desc)

        # Parse current compatibility from CFG
        current_mask = 0
        if g.get("has_cfg"):
            try:
                current_mask = int(g["cfg"].get("$Compatibility", "0"))
            except ValueError:
                current_mask = 0

        self._compat_checkboxes: dict[int, QCheckBox] = {}
        mode_labels = {
            1: "Mode 1 — Accurate Reads",
            2: "Mode 2 — Synchronous Reads",
            3: "Mode 3 — Unhook Syscalls",
            4: "Mode 4 — Disable DVD9",
            5: "Mode 5 — Disable IGR",
            6: "Mode 6 — Disable PADEMU",
        }
        for mode in range(1, 7):
            cb = QCheckBox(mode_labels[mode])
            cb.setChecked(bool(current_mask & COMPAT_MODE_BITS[mode]))
            cb.setStyleSheet("QCheckBox { color: #E5E7EB; font-size: 12px; padding: 4px; border: none; } QCheckBox::indicator { width: 16px; height: 16px; border-radius: 4px; border: 1px solid #2A2F3E; background-color: #141720; } QCheckBox::indicator:checked { background-color: #3B82F6; border-color: #3B82F6; }")
            self._compat_checkboxes[mode] = cb
            c_layout.addWidget(cb)

        save_compat = QPushButton("Save Compatibility")
        save_compat.setObjectName("SecondaryButton")
        save_compat.clicked.connect(self._save_compatibility)
        c_layout.addWidget(save_compat)

        # --- VMC section ---
        vmc_title = QLabel("Virtual Memory Card")
        vmc_title.setObjectName("SectionTitle")
        c_layout.addWidget(vmc_title)

        vmc_info = QLabel(
            "VMC not assigned" if not g.get("has_vmc")
            else f"Assigned: {g['vmc'][0][1]}"
        )
        vmc_info.setObjectName("MutedText")
        c_layout.addWidget(vmc_info)

        vmc_row = QHBoxLayout()
        vmc_row.setSpacing(8)

        vmc_size_combo = QComboBox()
        for size in (8, 16, 32, 64):
            vmc_size_combo.addItem(f"{size} MB", size)
        vmc_row.addWidget(vmc_size_combo, 1)

        vmc_slot_combo = QComboBox()
        vmc_slot_combo.addItem("Slot 0", 0)
        vmc_slot_combo.addItem("Slot 1", 1)
        vmc_row.addWidget(vmc_slot_combo, 1)

        create_vmc_btn = QPushButton("Create VMC")
        create_vmc_btn.setObjectName("SecondaryButton")
        create_vmc_btn.clicked.connect(
            lambda: self._create_vmc(vmc_size_combo, vmc_slot_combo)
        )
        vmc_row.addWidget(create_vmc_btn)
        c_layout.addLayout(vmc_row)

        # --- Refresh art ---
        refresh_btn = QPushButton("Refresh Artwork")
        refresh_btn.setObjectName("GhostButton")
        refresh_btn.clicked.connect(self._refresh_art)
        c_layout.addWidget(refresh_btn)

        c_layout.addStretch()
        scroll.setWidget(content)
        self._layout.addWidget(scroll, 1)

    # -- actions ----------------------------------------------------------

    def _save_compatibility(self) -> None:
        if self.game is None:
            return
        mask = 0
        for mode, cb in self._compat_checkboxes.items():
            if cb.isChecked():
                mask |= COMPAT_MODE_BITS[mode]
        try:
            write_game_cfg(
                self.opl_root / "CFG",
                self.game["game_id"],
                {"$Compatibility": str(mask)},
            )
            self.game["cfg"]["$Compatibility"] = str(mask)
            QMessageBox.information(self, "Saved", f"$Compatibility={mask} written.")
            self.refresh_requested.emit()
        except Exception as exc:
            QMessageBox.warning(self, "Error", f"Could not save CFG: {exc}")

    def _create_vmc(self, size_combo: QComboBox, slot_combo: QComboBox) -> None:
        if self.game is None:
            return
        size = size_combo.currentData()
        slot = slot_combo.currentData()

        worker = VmcCreateWorker(
            str(self.opl_root), self.game["game_id"], size, slot, self
        )
        worker.done.connect(self._on_vmc_created)
        worker.start()

    def _on_vmc_created(self, filename: str, error: str) -> None:
        if error:
            QMessageBox.warning(self, "VMC Error", f"Failed to create VMC:\n{error}")
            return
        QMessageBox.information(
            self, "VMC Created", f"Created and assigned:\n{filename}"
        )
        self.refresh_requested.emit()
        if self.game is not None:
            self._reload_game(self.game["game_id"])

    def _reload_game(self, game_id: str) -> None:
        try:
            games = scan_drive_games(self.opl_root)
            for g in games:
                if g["game_id"] == game_id:
                    self.game = g
                    self._rebuild()
                    return
        except Exception:
            pass

    def _refresh_art(self) -> None:
        if self.game is None:
            return
        worker = ArtRefreshWorker(str(self.opl_root), self.game["game_id"], self)
        worker.done.connect(self._on_art_refreshed)
        worker.start()

    def _on_art_refreshed(self, summary: str, error: str) -> None:
        if error:
            QMessageBox.warning(self, "Art Error", error)
            return
        QMessageBox.information(self, "Artwork Updated", summary)
        if self.game is not None:
            self._reload_game(self.game["game_id"])
        self.refresh_requested.emit()


# =========================================================================
# PAGES
# =========================================================================

class AutoSyncPage(QWidget):
    """1-Click Auto-Sync workflow."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.source_folder: Optional[str] = None
        self.target_drive: Optional[dict] = None
        self.worker: Optional[BatchProcessWorker] = None
        self.title_db = TitleDatabase()

        self._build_ui()
        self.refresh_drives()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)

        content = QWidget()
        content.setStyleSheet("background-color: transparent;")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(40, 32, 40, 32)
        layout.setSpacing(20)

        # Header
        header = QVBoxLayout()
        header.setSpacing(4)
        title = QLabel("1-Click Auto-Sync")
        title.setObjectName("PageTitle")
        header.addWidget(title)
        subtitle = QLabel("Drop your game folder, pick a drive, and let OPL Studio do the rest.")
        subtitle.setObjectName("PageSubtitle")
        header.addWidget(subtitle)
        layout.addLayout(header)

        # --- Source folder card ---
        source_card = QFrame()
        source_card.setObjectName("Card")
        sc_layout = QVBoxLayout(source_card)
        sc_layout.setContentsMargins(20, 18, 20, 18)
        sc_layout.setSpacing(12)

        src_header = QHBoxLayout()
        src_title = QLabel("Source Games Folder")
        src_title.setObjectName("SectionTitle")
        src_header.addWidget(src_title)
        src_header.addStretch()

        self.source_label = QLabel("No folder selected")
        self.source_label.setObjectName("MutedText")
        src_header.addWidget(self.source_label)

        browse_btn = QPushButton("Browse…")
        browse_btn.setObjectName("SecondaryButton")
        browse_btn.clicked.connect(self._pick_source)
        src_header.addWidget(browse_btn)
        sc_layout.addLayout(src_header)

        self.drop_zone = DropZone()
        self.drop_zone.folderSelected.connect(self._set_source)
        sc_layout.addWidget(self.drop_zone)

        layout.addWidget(source_card)

        # --- Target drive card ---
        target_card = QFrame()
        target_card.setObjectName("Card")
        tc_layout = QVBoxLayout(target_card)
        tc_layout.setContentsMargins(20, 18, 20, 18)
        tc_layout.setSpacing(12)

        tc_header = QHBoxLayout()
        tc_title = QLabel("Target Drive")
        tc_title.setObjectName("SectionTitle")
        tc_header.addWidget(tc_title)
        tc_header.addStretch()

        refresh_btn = QPushButton("Refresh")
        refresh_btn.setObjectName("GhostButton")
        refresh_btn.clicked.connect(self.refresh_drives)
        tc_header.addWidget(refresh_btn)
        tc_layout.addLayout(tc_header)

        self.drive_combo = QComboBox()
        self.drive_combo.currentIndexChanged.connect(self._on_drive_changed)
        tc_layout.addWidget(self.drive_combo)

        self.drive_badge_row = QHBoxLayout()
        self.drive_badge_row.setSpacing(8)
        self.drive_free_label = QLabel("")
        self.drive_free_label.setObjectName("MutedText")
        self.drive_badge_row.addWidget(self.drive_free_label)
        self.drive_badge_row.addStretch()
        self.fs_badge = StatusBadge("—", "#8B92A5", "#1A1E28")
        self.drive_badge_row.addWidget(self.fs_badge)
        tc_layout.addLayout(self.drive_badge_row)

        layout.addWidget(target_card)

        # --- Options card ---
        options_card = QFrame()
        options_card.setObjectName("Card")
        oc_layout = QVBoxLayout(options_card)
        oc_layout.setContentsMargins(20, 18, 20, 18)
        oc_layout.setSpacing(6)

        opt_title = QLabel("Options")
        opt_title.setObjectName("SectionTitle")
        oc_layout.addWidget(opt_title)

        self.toggle_convert = ToggleSwitch("Convert BIN/CUE to ISO", True)
        self.toggle_split = ToggleSwitch("Auto-split >4GB games for FAT32", True)
        self.toggle_art = ToggleSwitch("Download OPL artwork", True)
        self.toggle_cfg = ToggleSwitch("Generate CFG metadata", True)
        self.toggle_vmc = ToggleSwitch("Auto-create 8MB VMC per game", True)

        for toggle in (
            self.toggle_convert, self.toggle_split, self.toggle_art,
            self.toggle_cfg, self.toggle_vmc,
        ):
            oc_layout.addWidget(toggle)

        layout.addWidget(options_card)

        # --- Action card ---
        action_card = QFrame()
        action_card.setObjectName("Card")
        ac_layout = QVBoxLayout(action_card)
        ac_layout.setContentsMargins(20, 18, 20, 18)
        ac_layout.setSpacing(14)

        self.cta_button = QPushButton("Prepare OPL Drive")
        self.cta_button.setObjectName("PrimaryButton")
        self.cta_button.setMinimumHeight(52)
        self.cta_button.clicked.connect(self._on_cta_clicked)
        ac_layout.addWidget(self.cta_button)

        self.status_label = QLabel("Ready")
        self.status_label.setStyleSheet("color: #8B92A5; font-size: 12px; border: none;")
        ac_layout.addWidget(self.status_label)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        ac_layout.addWidget(self.progress_bar)

        self.speed_label = QLabel("")
        self.speed_label.setStyleSheet("color: #8B92A5; font-size: 11px; border: none;")
        ac_layout.addWidget(self.speed_label)

        self.log_view = QTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setFixedHeight(140)
        ac_layout.addWidget(self.log_view)

        layout.addWidget(action_card)

        layout.addStretch()

        scroll.setWidget(content)
        outer.addWidget(scroll)

    # -- actions ----------------------------------------------------------

    def _pick_source(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Select Games Folder")
        if folder:
            self._set_source(folder)

    def _set_source(self, folder: str) -> None:
        self.source_folder = folder
        self.source_label.setText(folder)
        self.source_label.setStyleSheet("color: #60A5FA; font-size: 12px; border: none;")

    def refresh_drives(self) -> None:
        self.drive_combo.blockSignals(True)
        self.drive_combo.clear()
        drives = detect_drives()
        if not drives:
            self.drive_combo.addItem("No drives detected", None)
            self.drive_combo.setEnabled(False)
        else:
            for d in drives:
                label = d["label"]
                if not d["removable"]:
                    label += " (fixed)"
                self.drive_combo.addItem(label, d)
            self.drive_combo.setEnabled(True)
        self.drive_combo.blockSignals(False)
        self._on_drive_changed(self.drive_combo.currentIndex())

    def _on_drive_changed(self, index: int) -> None:
        if index < 0:
            return
        data = self.drive_combo.itemData(index)
        if not isinstance(data, dict):
            self.target_drive = None
            self.drive_free_label.setText("")
            self.fs_badge.setText("—")
            return
        self.target_drive = data
        free = format_size(data["free"])
        total = format_size(data["total"])
        self.drive_free_label.setText(f"{free} free of {total}")

        fat32 = _safe_fat32(Path(data["path"]))
        if fat32:
            self.fs_badge.setText("FAT32 · Auto-Split Active")
            self.fs_badge.setStyleSheet(
                "background-color: #0F3A2E; color: #10B981; border-radius: 5px; "
                "padding: 3px 8px; font-size: 10px; font-weight: 600;"
            )
        else:
            self.fs_badge.setText("exFAT / Other · Direct ISO")
            self.fs_badge.setStyleSheet(
                "background-color: #1E2A44; color: #60A5FA; border-radius: 5px; "
                "padding: 3px 8px; font-size: 10px; font-weight: 600;"
            )

    def _on_cta_clicked(self) -> None:
        if self.worker is not None and self.worker.isRunning():
            self.worker.cancel()
            self.cta_button.setText("Cancelling…")
            return

        if not self.source_folder or not os.path.isdir(self.source_folder):
            QMessageBox.warning(self, "No Source", "Please pick a games folder first.")
            return
        if not self.target_drive:
            QMessageBox.warning(self, "No Drive", "Please pick a target drive.")
            return

        target_path = Path(self.target_drive["path"])
        try:
            init_opl_hierarchy(target_path)
        except Exception as exc:
            QMessageBox.critical(self, "Setup Error", f"Could not initialise drive:\n{exc}")
            return

        options = {
            "convert_cue": self.toggle_convert.isChecked(),
            "auto_split": self.toggle_split.isChecked(),
            "download_art": self.toggle_art.isChecked(),
            "generate_cfg": self.toggle_cfg.isChecked(),
            "create_vmc": self.toggle_vmc.isChecked(),
        }

        self.log_view.clear()
        self.progress_bar.setValue(0)
        self.speed_label.setText("")
        self.status_label.setText("Starting…")
        self.cta_button.setText("Stop")
        self.cta_button.setStyleSheet(
            "background-color: #EF4444; color: white; border: none; "
            "border-radius: 10px; padding: 14px 24px; font-size: 14px; font-weight: 600;"
        )

        self.worker = BatchProcessWorker(
            self.source_folder,
            str(target_path),
            options,
            self.title_db,
            self,
        )
        self.worker.log.connect(self._on_log)
        self.worker.progress.connect(self._on_progress)
        self.worker.file_progress.connect(self._on_file_progress)
        self.worker.game_done.connect(self._on_game_done)
        self.worker.finished_all.connect(self._on_finished)
        self.worker.start()

    def _on_log(self, message: str) -> None:
        self.log_view.append(message)
        sb = self.log_view.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _on_progress(self, message: str, current: int, total: int) -> None:
        self.status_label.setText(message)
        if total > 0:
            self.progress_bar.setMaximum(total)
            self.progress_bar.setValue(current)
        else:
            self.progress_bar.setMaximum(100)
            self.progress_bar.setValue(0)

    def _on_file_progress(self, filename: str, done: int, total: int, mbps: float) -> None:
        if total > 0:
            pct = int((done / total) * 100)
            self.status_label.setText(f"Copying {filename} — {pct}%")
            self.progress_bar.setMaximum(100)
            self.progress_bar.setValue(pct)
        self.speed_label.setText(f"{mbps:.1f} MB/s" if mbps > 0 else "")

    def _on_game_done(self, result: dict) -> None:
        gid = result.get("game_id") or "?"
        status = result.get("status", "?")
        if status == "done":
            self.log_view.append(f"✓ {gid} complete")
        else:
            self.log_view.append(f"✗ {gid}: {result.get('error', 'unknown error')}")

    def _on_finished(self, results: list) -> None:
        self.cta_button.setText("Prepare OPL Drive")
        self.cta_button.setStyleSheet("")
        self.cta_button.setObjectName("PrimaryButton")
        self.cta_button.style().polish(self.cta_button)
        self.speed_label.setText("")

        ok = sum(1 for r in results if r.get("status") == "done")
        err = sum(1 for r in results if r.get("status") == "error")
        self.status_label.setText(f"Done — {ok} succeeded, {err} failed")
        self.worker = None


class LibraryPage(QWidget):
    """Grid-based library & drive inspector."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.opl_root: Optional[Path] = None
        self.games: list[dict] = []
        self.scan_worker: Optional[DriveScanWorker] = None

        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Header row
        header_widget = QWidget()
        header_layout = QHBoxLayout(header_widget)
        header_layout.setContentsMargins(40, 28, 40, 16)
        header_layout.setSpacing(12)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title = QLabel("Library & Drive Inspector")
        title.setObjectName("PageTitle")
        title_col.addWidget(title)
        subtitle = QLabel("Browse all games on the target drive.")
        subtitle.setObjectName("PageSubtitle")
        title_col.addWidget(subtitle)
        header_layout.addLayout(title_col, 1)

        self.refresh_btn = QPushButton("Refresh")
        self.refresh_btn.setObjectName("SecondaryButton")
        self.refresh_btn.clicked.connect(self.refresh)
        header_layout.addWidget(self.refresh_btn)

        layout.addWidget(header_widget)

        # Main splitter: grid | drawer
        self.splitter = QSplitter(Qt.Horizontal)
        self.splitter.setHandleWidth(1)
        self.splitter.setStyleSheet("QSplitter::handle { background-color: #232838; }")

        # Grid container
        self.grid_scroll = QScrollArea()
        self.grid_scroll.setWidgetResizable(True)
        self.grid_scroll.setFrameShape(QFrame.NoFrame)
        self.grid_container = QWidget()
        self.grid_container.setStyleSheet("background-color: transparent;")
        self.grid_layout = QGridLayout(self.grid_container)
        self.grid_layout.setContentsMargins(40, 8, 40, 32)
        self.grid_layout.setSpacing(16)
        self.grid_layout.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.grid_scroll.setWidget(self.grid_container)

        self.splitter.addWidget(self.grid_scroll)

        # Drawer
        self.drawer = GameDrawer(Path("."))
        self.drawer.closed.connect(self._close_drawer)
        self.drawer.refresh_requested.connect(self.refresh)
        self.splitter.addWidget(self.drawer)

        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 0)
        self.splitter.setSizes([1000, 0])

        layout.addWidget(self.splitter, 1)

        # Empty state
        self.empty_label = QLabel("Select a drive to load the library.")
        self.empty_label.setAlignment(Qt.AlignCenter)
        self.empty_label.setStyleSheet(
            "color: #4A5060; font-size: 14px; padding: 80px; border: none;"
        )
        self.grid_layout.addWidget(self.empty_label, 0, 0, Qt.AlignCenter)

    # -- public API -------------------------------------------------------

    def set_drive(self, drive_root: str) -> None:
        self.opl_root = Path(drive_root)
        self.drawer.opl_root = self.opl_root
        self.refresh()

    def refresh(self) -> None:
        if self.opl_root is None:
            return
        if self.scan_worker is not None and self.scan_worker.isRunning():
            return

        self._clear_grid()
        loading = QLabel("Scanning drive…")
        loading.setAlignment(Qt.AlignCenter)
        loading.setStyleSheet("color: #8B92A5; font-size: 14px; padding: 60px; border: none;")
        self.grid_layout.addWidget(loading, 0, 0, Qt.AlignCenter)

        self.refresh_btn.setEnabled(False)
        self.scan_worker = DriveScanWorker(str(self.opl_root), self)
        self.scan_worker.finished_all.connect(self._on_scan_finished)
        self.scan_worker.start()

    # -- internals --------------------------------------------------------

    def _clear_grid(self) -> None:
        while self.grid_layout.count():
            item = self.grid_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

    def _on_scan_finished(self, games: list) -> None:
        self.games = games
        self.refresh_btn.setEnabled(True)
        self._populate_grid()

    def _populate_grid(self) -> None:
        self._clear_grid()

        if not self.games:
            empty = QLabel("No games found on this drive.")
            empty.setAlignment(Qt.AlignCenter)
            empty.setStyleSheet("color: #4A5060; font-size: 14px; padding: 80px; border: none;")
            self.grid_layout.addWidget(empty, 0, 0, Qt.AlignCenter)
            return

        art_dir = self.opl_root / "ART" if self.opl_root else Path(".")
        cols = 4
        for idx, game in enumerate(self.games):
            card = GameCard(game, art_dir)
            card.clicked.connect(self._on_card_clicked)
            row, col = divmod(idx, cols)
            self.grid_layout.addWidget(card, row, col)

    def _on_card_clicked(self, game: dict) -> None:
        self.drawer.load_game(game)
        self.drawer.setMaximumWidth(460)
        total_w = self.width()
        self.splitter.setSizes([max(200, total_w - 460), 460])

    def _close_drawer(self) -> None:
        self.drawer.setMaximumWidth(0)
        self.splitter.setSizes([self.width(), 0])


# =========================================================================
# MAIN WINDOW
# =========================================================================

class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("OPL Studio")
        self.setMinimumSize(1200, 760)
        self.resize(1440, 900)

        self._build_ui()
        self._wire_drive_sync()
        self._switch_page(0)

    def _build_ui(self) -> None:
        central = QWidget()
        central.setObjectName("CentralWidget")
        self.setCentralWidget(central)

        root_layout = QHBoxLayout(central)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # --- Sidebar ---
        sidebar = QWidget()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(232)
        side_layout = QVBoxLayout(sidebar)
        side_layout.setContentsMargins(20, 28, 20, 20)
        side_layout.setSpacing(6)

        logo = QLabel("OPL Studio")
        logo.setObjectName("SidebarLogo")
        side_layout.addWidget(logo)

        sub = QLabel("Open PS2 Loader toolkit")
        sub.setObjectName("SidebarSub")
        side_layout.addWidget(sub)

        side_layout.addSpacing(24)

        self.nav_buttons: list[QPushButton] = []
        for idx, (label, _) in enumerate([
            ("⚡  Auto-Sync", None),
            ("▦  Library", None),
        ]):
            btn = QPushButton(label)
            btn.setObjectName("NavButton")
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(lambda _=False, i=idx: self._switch_page(i))
            side_layout.addWidget(btn)
            self.nav_buttons.append(btn)

        side_layout.addStretch()

        version = QLabel("v1.0 · PS2 Homebrew")
        version.setStyleSheet("color: #4A5060; font-size: 10px; border: none;")
        side_layout.addWidget(version)

        root_layout.addWidget(sidebar)

        # --- Main stack ---
        self.stack = QStackedWidget()
        self.auto_sync_page = AutoSyncPage()
        self.library_page = LibraryPage()
        self.stack.addWidget(self.auto_sync_page)
        self.stack.addWidget(self.library_page)

        root_layout.addWidget(self.stack, 1)

    def _wire_drive_sync(self) -> None:
        # When the user changes the target drive in Auto-Sync, reflect it in Library
        self.auto_sync_page.drive_combo.currentIndexChanged.connect(
            self._on_target_drive_changed
        )

    def _on_target_drive_changed(self, index: int) -> None:
        data = self.auto_sync_page.drive_combo.itemData(index)
        if isinstance(data, dict):
            self.library_page.set_drive(data["path"])

    def _switch_page(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        for i, btn in enumerate(self.nav_buttons):
            btn.setProperty("active", "true" if i == index else "false")
            btn.style().polish(btn)


# =========================================================================
# ENTRY POINT
# =========================================================================

def main() -> int:
    app = QApplication(sys.argv)
    app.setStyleSheet(QSS)

    # Use a slightly larger base font for the sidebar
    font = QFont()
    font.setPointSize(10)
    app.setFont(font)

    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())