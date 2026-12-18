# opl_scraper.py
"""
OPL Studio artwork scraper and per-game CFG generator.

Integrates with opl_core.py:
  * downloads OPL artwork into ART/<GAME_ID>_*.jpg|png
  * resizes images to OPL-safe dimensions
  * writes/merges CFG/<GAME_ID>.cfg without clobbering user VMC or
    compatibility settings

External dependency: Pillow (PIL) for image decoding/resizing.
Network access uses only the Python standard library (urllib) inside a
ThreadPoolExecutor, so aiohttp is not required.
"""

from __future__ import annotations

import io
import json
import os
import ssl
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Mapping, Optional, Sequence

try:  # package import
    from .opl_core import (
        ProgressCallback,
        TitleDatabase,
        game_id_variants,
        init_opl_hierarchy,
        normalize_game_id,
        read_game_cfg,
        write_game_cfg,
    )
except ImportError:  # script / same-directory import
    from opl_core import (  # type: ignore
        ProgressCallback,
        TitleDatabase,
        game_id_variants,
        init_opl_hierarchy,
        normalize_game_id,
        read_game_cfg,
        write_game_cfg,
    )

try:
    from PIL import Image, ImageOps

    _PIL_AVAILABLE = True
except Exception:  # Pillow is optional at import time, required for art processing
    Image = None  # type: ignore[assignment]
    ImageOps = None  # type: ignore[assignment]
    _PIL_AVAILABLE = False


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DEFAULT_ART_MIRROR = (
    "https://raw.githubusercontent.com/Luden02/"
    "psx-ps2-opl-art-database/main/PS2/{game_id}/{filename}"
)

DEFAULT_MAX_WORKERS = 8
DEFAULT_TIMEOUT = 20.0
DEFAULT_RETRIES = 2
MAX_DOWNLOAD_BYTES = 32 * 1024 * 1024
MAX_SOURCE_PIXELS = 64_000_000

METADATA_KEYS = ("Title", "Genre", "Release", "Developer", "Description")
CFG_VERSION = 8

# OPL compatibility mode bit values:
# Mode 1 = accurate reads, Mode 2 = synchronous reads, Mode 3 = unhook syscalls,
# Mode 4 = disable DVD9, Mode 5 = disable IGR, Mode 6 = disable PADEMU.
COMPAT_MODE_BITS: dict[int, int] = {
    1: 0x01,
    2: 0x02,
    3: 0x04,
    4: 0x08,
    5: 0x10,
    6: 0x20,
}


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

class ArtError(Exception):
    """Raised for artwork download / image-processing failures."""


class CfgError(Exception):
    """Raised for invalid CFG metadata or keys."""


class _NotFound(Exception):
    """Internal: remote artwork file does not exist."""


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ArtSpec:
    kind: str
    output_suffix: str
    size: tuple[int, int]
    output_format: str  # "JPEG" or "PNG"
    candidates: tuple[str, ...]


@dataclass
class ArtAssetResult:
    game_id: str
    kind: str
    status: str  # downloaded | skipped | missing | failed | cancelled
    paths: list[Path] = field(default_factory=list)
    source_urls: list[str] = field(default_factory=list)
    error: Optional[str] = None
    source_size: Optional[tuple[int, int]] = None
    output_size: Optional[tuple[int, int]] = None

    @property
    def path(self) -> Optional[Path]:
        return self.paths[0] if self.paths else None


@dataclass
class GameMetadata:
    game_id: Optional[str] = None
    title: Optional[str] = None
    genre: Optional[str] = None
    release: Optional[str] = None
    developer: Optional[str] = None
    description: Optional[str] = None


@dataclass
class ScrapeResult:
    game_id: str
    art: list[ArtAssetResult]
    cfg_path: Optional[Path] = None


MetadataProvider = Callable[[str], Optional[GameMetadata]]


# ---------------------------------------------------------------------------
# Artwork specifications
# ---------------------------------------------------------------------------
# Sizes follow the OPL / OPL Manager artwork conventions.  COV defaults to
# 140x200; pass cover_hires=True to ArtDownloader/OplScraper for 280x400.
# ---------------------------------------------------------------------------

ART_SPECS: tuple[ArtSpec, ...] = (
    ArtSpec(
        kind="COV",
        output_suffix="_COV.jpg",
        size=(140, 200),
        output_format="JPEG",
        candidates=(
            "_COV.png",
            "_COV.jpg",
            "_COV.jpeg",
            "_COV_00.png",
            "_COV_00.jpg",
        ),
    ),
    ArtSpec(
        kind="COV2",
        output_suffix="_COV2.jpg",
        size=(242, 344),
        output_format="JPEG",
        candidates=(
            "_COV2.png",
            "_COV2.jpg",
            "_COV2.jpeg",
            "_COV2_00.png",
            "_COV2_00.jpg",
        ),
    ),
    ArtSpec(
        kind="LAB",
        output_suffix="_LAB.jpg",
        size=(18, 240),
        output_format="JPEG",
        candidates=(
            "_LAB.png",
            "_LAB.jpg",
            "_LAB.jpeg",
            "_LAB_00.png",
        ),
    ),
    ArtSpec(
        kind="ICO",
        output_suffix="_ICO.png",
        size=(64, 64),
        output_format="PNG",
        candidates=(
            "_ICO.png",
            "_ICO.jpg",
            "_ICO_00.png",
        ),
    ),
    ArtSpec(
        kind="BG",
        output_suffix="_BG.jpg",
        size=(640, 480),
        output_format="JPEG",
        candidates=(
            "_BG.png",
            "_BG.jpg",
            "_BG_00.png",
            "_BG_00.jpg",
            "_BG_01.png",
        ),
    ),
    ArtSpec(
        kind="LGO",
        output_suffix="_LGO.png",
        size=(300, 125),
        output_format="PNG",
        candidates=(
            "_LGO.png",
            "_LGO.jpg",
            "_LGO_00.png",
        ),
    ),
    ArtSpec(
        kind="SCR",
        output_suffix="",  # handled specially: _SCR.jpg + _SCR2.jpg
        size=(250, 188),
        output_format="JPEG",
        candidates=(),  # generated dynamically
    ),
)


# ---------------------------------------------------------------------------
# Small utilities
# ---------------------------------------------------------------------------

def _emit(progress: Optional[ProgressCallback], message: str, current: int, total: int) -> None:
    if progress is None:
        return
    try:
        progress(message, current, total)
    except Exception:
        pass


def _clean_cfg_value(value: object) -> str:
    """CFG values are single-line.  Collapse newlines and surrounding spaces."""
    text = str(value).replace("\r", " ").replace("\n", " ")
    return " ".join(text.split())


def _atomic_write_bytes(destination: Path, data: bytes) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{destination.name}.",
        suffix=".tmp",
        dir=str(destination.parent),
    )
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp_name, destination)
    except Exception:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def _resample_lanczos():
    resampling = getattr(Image, "Resampling", None)
    if resampling is not None:
        return resampling.LANCZOS
    return Image.LANCZOS  # type: ignore[union-attr]


def _quantize_method(name: str):
    quantize = getattr(Image, "Quantize", None)
    if quantize is not None:
        return getattr(quantize, name)
    return getattr(Image, name)  # type: ignore[union-attr]


def _flatten_to_rgb(img: "Image.Image") -> "Image.Image":
    """Flatten alpha against black so JPEG output never has transparency."""
    if img.mode == "RGB":
        return img
    has_alpha = img.mode in ("RGBA", "LA") or (
        img.mode == "P" and "transparency" in img.info
    )
    if has_alpha:
        rgba = img.convert("RGBA")
        background = Image.new("RGBA", rgba.size, (0, 0, 0, 255))
        background.alpha_composite(rgba)
        return background.convert("RGB")
    return img.convert("RGB")


def _screenshot_candidates(game_id: str) -> tuple[str, ...]:
    names: list[str] = []

    # Modern OPL Manager dumps often use _SCR_00, _SCR_01, ...
    for base in ("_SCR",):
        for ext in (".png", ".jpg", ".jpeg"):
            names.append(base + ext)

    for index in range(24):
        for ext in (".png", ".jpg"):
            names.append(f"_SCR_{index:02d}{ext}")

    # Alternate naming used by some databases.
    for base in ("_SCR2",):
        for ext in (".png", ".jpg", ".jpeg"):
            names.append(base + ext)

    # Deduplicate while preserving order.
    seen: set[str] = set()
    result: list[str] = []
    for name in names:
        if name not in seen:
            seen.add(name)
            result.append(name)
    return tuple(result)


# ---------------------------------------------------------------------------
# Metadata helpers
# ---------------------------------------------------------------------------

def _coerce_metadata(game_id: str, value: object) -> Optional[GameMetadata]:
    if value is None:
        return None
    if isinstance(value, GameMetadata):
        if value.game_id is None:
            value.game_id = game_id
        return value
    if isinstance(value, Mapping):
        return GameMetadata(
            game_id=game_id,
            title=value.get("title") or value.get("name") or value.get("Title"),
            genre=value.get("genre") or value.get("Genre"),
            release=value.get("release") or value.get("Release") or value.get("date"),
            developer=value.get("developer") or value.get("Developer"),
            description=value.get("description") or value.get("Description"),
        )
    return None


class JsonMetadataProvider:
    """
    Optional local metadata source.

    JSON may be either:
      {"SLUS_200.62": {"title": "...", "genre": "...", ...}}
    or:
      [{"id": "SLUS_200.62", "title": "...", ...}]
    """

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        if not self.path.is_file():
            raise CfgError(f"Metadata JSON not found: {self.path}")
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self._entries: dict[str, GameMetadata] = {}
        if isinstance(raw, dict):
            for raw_id, entry in raw.items():
                meta = _coerce_metadata(str(raw_id), entry)
                if meta is not None:
                    self._store(str(raw_id), meta)
        elif isinstance(raw, list):
            for entry in raw:
                if not isinstance(entry, Mapping):
                    continue
                raw_id = entry.get("id") or entry.get("game_id") or entry.get("serial")
                meta = _coerce_metadata(str(raw_id), entry)
                if raw_id and meta is not None:
                    self._store(str(raw_id), meta)
        else:
            raise CfgError("Metadata JSON must be an object or a list of objects")

    def _store(self, raw_id: str, meta: GameMetadata) -> None:
        try:
            normalized = normalize_game_id(raw_id)
        except Exception:
            normalized = raw_id.strip().upper()
        self._entries[normalized] = meta

    def lookup(self, game_id: str) -> Optional[GameMetadata]:
        for key in game_id_variants(game_id):
            if key in self._entries:
                return self._entries[key]
        return None


# ---------------------------------------------------------------------------
# OPL artwork downloader
# ---------------------------------------------------------------------------

class ArtDownloader:
    """Concurrent artwork fetcher for one or more PS2 Game IDs."""

    def __init__(
        self,
        art_dir: str | os.PathLike[str],
        *,
        mirrors: Optional[Sequence[str]] = None,
        max_workers: int = DEFAULT_MAX_WORKERS,
        timeout: float = DEFAULT_TIMEOUT,
        retries: int = DEFAULT_RETRIES,
        progress: Optional[ProgressCallback] = None,
        overwrite: bool = False,
        cover_hires: bool = False,
        verify_ssl: bool = True,
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        self.art_dir = Path(art_dir)
        self.art_dir.mkdir(parents=True, exist_ok=True)
        self.mirrors = tuple(mirrors) if mirrors else (DEFAULT_ART_MIRROR,)
        for mirror in self.mirrors:
            if "{game_id}" not in mirror or "{filename}" not in mirror:
                raise ArtError(
                    "Art mirror URL must contain {game_id} and {filename}: "
                    f"{mirror!r}"
                )
        self.max_workers = max(1, int(max_workers))
        self.timeout = max(1.0, float(timeout))
        self.retries = max(0, int(retries))
        self.progress = progress
        self.overwrite = overwrite
        self.cover_hires = cover_hires
        self.verify_ssl = verify_ssl
        self.cancel_event = cancel_event or threading.Event()
        self._progress_lock = threading.Lock()
        self._headers = {
            "User-Agent": "OPLStudio/1.0 (+https://github.com/ps2homebrew/Open-PS2-Loader)",
            "Accept": "image/png,image/jpeg,image/*;q=0.8,*/*;q=0.5",
        }

    # -- public API --------------------------------------------------------

    def download_game(self, game_id: str) -> list[ArtAssetResult]:
        return self.download([game_id]).get(normalize_game_id(game_id), [])

    def download(self, game_ids: Iterable[str]) -> dict[str, list[ArtAssetResult]]:
        normalized: list[str] = []
        for raw_id in game_ids:
            gid = normalize_game_id(raw_id)
            if gid not in normalized:
                normalized.append(gid)

        results: dict[str, list[ArtAssetResult]] = {gid: [] for gid in normalized}
        tasks = [(gid, spec) for gid in normalized for spec in ART_SPECS]
        if not tasks:
            return results

        total = len(tasks)
        completed = 0
        with ThreadPoolExecutor(
            max_workers=self.max_workers,
            thread_name_prefix="opl-art",
        ) as executor:
            future_map = {
                executor.submit(self._download_one, gid, spec): (gid, spec)
                for gid, spec in tasks
            }
            for future in as_completed(future_map):
                gid, spec = future_map[future]
                try:
                    result = future.result()
                except Exception as exc:  # defensive: never lose a task
                    result = ArtAssetResult(
                        game_id=gid,
                        kind=spec.kind,
                        status="failed",
                        error=str(exc),
                    )
                results[gid].append(result)
                completed += 1
                self._emit(
                    f"{gid} {spec.kind}: {result.status}",
                    completed,
                    total,
                )

        order = {spec.kind: index for index, spec in enumerate(ART_SPECS)}
        for gid in normalized:
            results[gid].sort(key=lambda item: order.get(item.kind, 999))
        return results

    # -- per-asset logic ---------------------------------------------------

    def _download_one(self, game_id: str, spec: ArtSpec) -> ArtAssetResult:
        if self.cancel_event.is_set():
            return ArtAssetResult(
                game_id=game_id,
                kind=spec.kind,
                status="cancelled",
                error="cancelled",
            )
        if spec.kind == "SCR":
            return self._download_screenshots(game_id, spec)
        return self._download_single(game_id, spec)

    def _download_single(self, game_id: str, spec: ArtSpec) -> ArtAssetResult:
        destination = self.art_dir / f"{game_id}{spec.output_suffix}"
        if destination.exists() and not self.overwrite:
            return ArtAssetResult(
                game_id=game_id,
                kind=spec.kind,
                status="skipped",
                paths=[destination],
            )

        errors: list[str] = []
        for filename in spec.candidates:
            if self.cancel_event.is_set():
                return ArtAssetResult(
                    game_id=game_id,
                    kind=spec.kind,
                    status="cancelled",
                    error="cancelled",
                )
            for url in self._candidate_urls(game_id, filename):
                try:
                    data = self._fetch(url)
                except _NotFound:
                    continue
                except Exception as exc:
                    errors.append(f"{url}: {exc}")
                    continue

                try:
                    output_size, source_size = self._write_processed(
                        data=data,
                        destination=destination,
                        spec=spec,
                        target_size=self._target_size(spec),
                    )
                except Exception as exc:
                    errors.append(f"{url}: {exc}")
                    continue

                return ArtAssetResult(
                    game_id=game_id,
                    kind=spec.kind,
                    status="downloaded",
                    paths=[destination],
                    source_urls=[url],
                    source_size=source_size,
                    output_size=output_size,
                )

        if errors:
            return ArtAssetResult(
                game_id=game_id,
                kind=spec.kind,
                status="failed",
                error="; ".join(errors[:3]),
            )
        return ArtAssetResult(
            game_id=game_id,
            kind=spec.kind,
            status="missing",
        )

    def _download_screenshots(self, game_id: str, spec: ArtSpec) -> ArtAssetResult:
        destinations = [
            self.art_dir / f"{game_id}_SCR.jpg",
            self.art_dir / f"{game_id}_SCR2.jpg",
        ]

        if all(dest.exists() for dest in destinations) and not self.overwrite:
            return ArtAssetResult(
                game_id=game_id,
                kind="SCR",
                status="skipped",
                paths=list(destinations),
            )

        needed_slots = [
            index
            for index, destination in enumerate(destinations)
            if self.overwrite or not destination.exists()
        ]
        errors: list[str] = []
        source_urls: list[str] = []
        downloaded_any = False
        output_sizes: list[tuple[int, int]] = []

        for filename in _screenshot_candidates(game_id):
            if not needed_slots:
                break
            if self.cancel_event.is_set():
                return ArtAssetResult(
                    game_id=game_id,
                    kind="SCR",
                    status="cancelled",
                    error="cancelled",
                )

            for url in self._candidate_urls(game_id, filename):
                try:
                    data = self._fetch(url)
                except _NotFound:
                    continue
                except Exception as exc:
                    errors.append(f"{url}: {exc}")
                    continue

                slot = needed_slots[0]
                destination = destinations[slot]
                try:
                    output_size, _source_size = self._write_processed(
                        data=data,
                        destination=destination,
                        spec=spec,
                        target_size=spec.size,
                    )
                except Exception as exc:
                    errors.append(f"{url}: {exc}")
                    continue

                source_urls.append(url)
                output_sizes.append(output_size)
                needed_slots.pop(0)
                downloaded_any = True
                break

        existing_paths = [dest for dest in destinations if dest.exists()]
        if downloaded_any:
            return ArtAssetResult(
                game_id=game_id,
                kind="SCR",
                status="downloaded",
                paths=existing_paths,
                source_urls=source_urls,
                output_size=output_sizes[0] if output_sizes else None,
            )
        if errors:
            return ArtAssetResult(
                game_id=game_id,
                kind="SCR",
                status="failed",
                error="; ".join(errors[:3]),
            )
        return ArtAssetResult(
            game_id=game_id,
            kind="SCR",
            status="missing",
        )

    # -- URL / HTTP --------------------------------------------------------

    def _candidate_urls(self, game_id: str, filename: str) -> Iterable[str]:
        safe_id = urllib.parse.quote(game_id, safe="_.")
        safe_name = urllib.parse.quote(filename, safe="._-")
        for mirror in self.mirrors:
            try:
                yield mirror.format(game_id=safe_id, filename=safe_name)
            except Exception as exc:
                raise ArtError(f"Invalid mirror template {mirror!r}: {exc}") from exc

    def _fetch(self, url: str) -> bytes:
        if self.cancel_event.is_set():
            raise ArtError("cancelled")

        last_error: Optional[Exception] = None
        for attempt in range(self.retries + 1):
            if self.cancel_event.is_set():
                raise ArtError("cancelled")
            try:
                request = urllib.request.Request(url, headers=self._headers)
                context = None
                if not self.verify_ssl:
                    context = ssl._create_unverified_context()
                with urllib.request.urlopen(
                    request,
                    timeout=self.timeout,
                    context=context,
                ) as response:
                    content_length = response.headers.get("Content-Length")
                    if content_length:
                        try:
                            if int(content_length) > MAX_DOWNLOAD_BYTES:
                                raise ArtError(
                                    f"Remote file too large ({content_length} bytes): {url}"
                                )
                        except ValueError:
                            pass
                    data = response.read(MAX_DOWNLOAD_BYTES + 1)
                    if len(data) > MAX_DOWNLOAD_BYTES:
                        raise ArtError(f"Download exceeded {MAX_DOWNLOAD_BYTES} bytes: {url}")
                    if not data:
                        raise ArtError(f"Empty response: {url}")
                    return data
            except urllib.error.HTTPError as exc:
                if exc.code in (404, 410):
                    raise _NotFound(url) from exc
                last_error = ArtError(f"HTTP {exc.code} for {url}")
            except urllib.error.URLError as exc:
                last_error = ArtError(f"Network error for {url}: {exc.reason}")
            except TimeoutError as exc:
                last_error = ArtError(f"Timeout for {url}")
            except ArtError:
                raise
            except Exception as exc:
                last_error = ArtError(f"Download failed for {url}: {exc}")

            if attempt < self.retries:
                delay = min(2 ** attempt, 4)
                time.sleep(delay)

        assert last_error is not None
        raise last_error

    # -- image processing --------------------------------------------------

    def _target_size(self, spec: ArtSpec) -> tuple[int, int]:
        if spec.kind == "COV" and self.cover_hires:
            return (280, 400)
        return spec.size

    def _write_processed(
        self,
        data: bytes,
        destination: Path,
        spec: ArtSpec,
        target_size: tuple[int, int],
    ) -> tuple[tuple[int, int], tuple[int, int]]:
        if not _PIL_AVAILABLE:
            raise ArtError(
                "Pillow is required to resize/validate artwork. "
                "Install it with: python -m pip install Pillow"
            )

        try:
            with Image.open(io.BytesIO(data)) as img:
                img.load()
                source_size = img.size
                if source_size[0] <= 0 or source_size[1] <= 0:
                    raise ArtError("Image has zero dimensions")
                if source_size[0] * source_size[1] > MAX_SOURCE_PIXELS:
                    raise ArtError(
                        f"Source image is too large: {source_size[0]}x{source_size[1]}"
                    )

                img = ImageOps.exif_transpose(img)

                if spec.output_format == "JPEG":
                    rgb = _flatten_to_rgb(img)
                    output = ImageOps.fit(
                        rgb,
                        target_size,
                        method=_resample_lanczos(),
                        centering=(0.5, 0.5),
                    )
                    buffer = io.BytesIO()
                    output.save(
                        buffer,
                        format="JPEG",
                        quality=90,
                        optimize=True,
                        progressive=False,
                    )
                else:
                    has_alpha = img.mode in ("RGBA", "LA") or (
                        img.mode == "P" and "transparency" in img.info
                    )
                    working = img.convert("RGBA") if has_alpha else img.convert("RGB")
                    output = ImageOps.fit(
                        working,
                        target_size,
                        method=_resample_lanczos(),
                        centering=(0.5, 0.5),
                    )
                    if output.mode == "RGBA":
                        output = output.quantize(
                            colors=256,
                            method=_quantize_method("FASTOCTREE"),
                        )
                    else:
                        output = output.convert("RGB").quantize(
                            colors=256,
                            method=_quantize_method("MEDIANCUT"),
                        )
                    buffer = io.BytesIO()
                    output.save(buffer, format="PNG", optimize=True)

                final_size = output.size
                if final_size != target_size:
                    raise ArtError(
                        f"Internal resize error: wanted {target_size}, got {final_size}"
                    )
        except ArtError:
            raise
        except Exception as exc:
            raise ArtError(f"Invalid or unsupported image: {exc}") from exc

        _atomic_write_bytes(destination, buffer.getvalue())
        return final_size, source_size

    # -- progress ----------------------------------------------------------

    def _emit(self, message: str, current: int, total: int) -> None:
        if self.progress is None:
            return
        with self._progress_lock:
            _emit(self.progress, message, current, total)


# ---------------------------------------------------------------------------
# CFG generation / merging
# ---------------------------------------------------------------------------

def compatibility_bitmask(modes: Iterable[int] | int) -> int:
    """
    Convert OPL compatibility modes 1..6 to the $Compatibility bitmask.

    An integer is treated as an already-computed mask and validated.
    """
    if isinstance(modes, int):
        if modes < 0 or modes > 0x3F:
            raise CfgError(
                "Compatibility mask must be between 0 and 63 (bits for modes 1-6)"
            )
        return modes

    mask = 0
    for mode in modes:
        if mode not in COMPAT_MODE_BITS:
            raise CfgError(
                f"Compatibility mode must be between 1 and 6; got {mode!r}"
            )
        mask |= COMPAT_MODE_BITS[mode]
    return mask


def generate_game_cfg(
    cfg_dir: str | os.PathLike[str],
    game_id: str,
    metadata: Optional[GameMetadata] = None,
    *,
    title: Optional[str] = None,
    genre: Optional[str] = None,
    release: Optional[str] = None,
    developer: Optional[str] = None,
    description: Optional[str] = None,
    compatibility_modes: Optional[Iterable[int]] = None,
    compatibility_mask: Optional[int] = None,
    force_compatibility: bool = False,
    progress: Optional[ProgressCallback] = None,
) -> Path:
    """
    Create or merge CFG/<GAME_ID>.cfg.

    Existing $Compatibility and $VMC_0/$VMC_1 entries are preserved unless
    force_compatibility=True.  Metadata keys are updated from the supplied
    values; if a value is not supplied and already exists, it is kept.
    """
    gid = normalize_game_id(game_id)
    meta = metadata or GameMetadata(game_id=gid)
    existing = read_game_cfg(cfg_dir, gid)

    explicit: dict[str, Optional[str]] = {
        "Title": title,
        "Genre": genre,
        "Release": release,
        "Developer": developer,
        "Description": description,
    }

    values: dict[str, str] = {"CfgVersion": str(CFG_VERSION)}

    for key in METADATA_KEYS:
        supplied = explicit.get(key)
        if supplied is None:
            supplied = getattr(meta, key.lower(), None)
        if supplied is not None:
            values[key] = _clean_cfg_value(supplied)
        elif key in existing:
            # Preserve what the user already had.
            continue
        elif key == "Title":
            values[key] = gid
        else:
            values[key] = ""

    computed_mask: Optional[int] = compatibility_mask
    if computed_mask is None and compatibility_modes is not None:
        computed_mask = compatibility_bitmask(compatibility_modes)

    if computed_mask is not None:
        if force_compatibility or "$Compatibility" not in existing:
            values["$Compatibility"] = str(computed_mask)

    path = write_game_cfg(cfg_dir, gid, values, progress=progress)
    _emit(progress, f"CFG ready: {path.name}", 1, 1)
    return path


def assign_vmc_to_cfg(
    cfg_dir: str | os.PathLike[str],
    game_id: str,
    vmc_filename: str,
    slot: int = 0,
    progress: Optional[ProgressCallback] = None,
) -> Path:
    """
    Preserve existing settings and set $VMC_0 or $VMC_1.
    Wrapper around opl_core.write_game_cfg for scraper users.
    """
    if slot not in (0, 1):
        raise CfgError("VMC slot must be 0 or 1")
    gid = normalize_game_id(game_id)
    existing = read_game_cfg(cfg_dir, gid)
    key = f"$VMC_{slot}"
    if key in existing and existing[key] == vmc_filename:
        path = Path(cfg_dir) / f"{gid}.cfg"
        _emit(progress, f"VMC already assigned: {path.name}", 1, 1)
        return path
    return write_game_cfg(
        cfg_dir,
        gid,
        {key: _clean_cfg_value(vmc_filename)},
        progress=progress,
    )


# ---------------------------------------------------------------------------
# High-level orchestrator
# ---------------------------------------------------------------------------

class OplScraper:
    """
    Download artwork and generate per-game CFG files for an OPL drive root.

    Typical use:
        scraper = OplScraper("/media/usb0")
        result = scraper.scrape_game("SLUS-20062")
    """

    def __init__(
        self,
        opl_root: str | os.PathLike[str],
        *,
        mirrors: Optional[Sequence[str]] = None,
        title_db: Optional[TitleDatabase] = None,
        metadata_provider: Optional[MetadataProvider] = None,
        progress: Optional[ProgressCallback] = None,
        cover_hires: bool = False,
        max_workers: int = DEFAULT_MAX_WORKERS,
        overwrite_art: bool = False,
        timeout: float = DEFAULT_TIMEOUT,
        retries: int = DEFAULT_RETRIES,
    ) -> None:
        self.opl_root = Path(opl_root)
        init_opl_hierarchy(self.opl_root, progress=progress)
        self.art_dir = self.opl_root / "ART"
        self.cfg_dir = self.opl_root / "CFG"
        self.title_db = title_db or TitleDatabase()
        self.metadata_provider = metadata_provider
        self.progress = progress
        self.mirrors = mirrors
        self.cover_hires = cover_hires
        self.max_workers = max_workers
        self.overwrite_art = overwrite_art
        self.timeout = timeout
        self.retries = retries

    def _metadata_for(
        self,
        game_id: str,
        supplied: Optional[GameMetadata | Mapping[str, object]] = None,
    ) -> GameMetadata:
        if supplied is not None:
            meta = _coerce_metadata(game_id, supplied)
            if meta is not None:
                if not meta.title:
                    meta.title = self.title_db.lookup(game_id)
                return meta

        meta = None
        if self.metadata_provider is not None:
            meta = self.metadata_provider(game_id)
            if isinstance(meta, Mapping):
                meta = _coerce_metadata(game_id, meta)

        if meta is None:
            meta = GameMetadata(game_id=game_id)

        if not meta.title:
            meta.title = self.title_db.lookup(game_id)
        return meta

    def _new_downloader(self) -> ArtDownloader:
        return ArtDownloader(
            self.art_dir,
            mirrors=self.mirrors,
            max_workers=self.max_workers,
            timeout=self.timeout,
            retries=self.retries,
            progress=self.progress,
            overwrite=self.overwrite_art,
            cover_hires=self.cover_hires,
        )

    def scrape_game(
        self,
        game_id: str,
        *,
        metadata: Optional[GameMetadata | Mapping[str, object]] = None,
        compatibility_modes: Optional[Iterable[int]] = None,
        compatibility_mask: Optional[int] = None,
        force_compatibility: bool = False,
        write_cfg: bool = True,
    ) -> ScrapeResult:
        gid = normalize_game_id(game_id)
        downloader = self._new_downloader()
        art = downloader.download_game(gid)

        cfg_path: Optional[Path] = None
        if write_cfg:
            meta = self._metadata_for(gid, metadata)
            cfg_path = generate_game_cfg(
                self.cfg_dir,
                gid,
                meta,
                compatibility_modes=compatibility_modes,
                compatibility_mask=compatibility_mask,
                force_compatibility=force_compatibility,
                progress=self.progress,
            )

        return ScrapeResult(game_id=gid, art=art, cfg_path=cfg_path)

    def scrape_games(
        self,
        game_ids: Iterable[str],
        *,
        metadata: Optional[Mapping[str, GameMetadata | Mapping[str, object]]] = None,
        compatibility_modes: Optional[Iterable[int]] = None,
        compatibility_mask: Optional[int] = None,
        force_compatibility: bool = False,
        write_cfg: bool = True,
    ) -> list[ScrapeResult]:
        normalized: list[str] = []
        for raw_id in game_ids:
            gid = normalize_game_id(raw_id)
            if gid not in normalized:
                normalized.append(gid)

        if not normalized:
            return []

        downloader = self._new_downloader()
        art_results = downloader.download(normalized)

        results: list[ScrapeResult] = []
        metadata_map = metadata or {}
        for gid in normalized:
            cfg_path: Optional[Path] = None
            if write_cfg:
                supplied = metadata_map.get(gid)
                if supplied is None:
                    supplied = metadata_map.get(gid.replace("_", "-"))
                meta = self._metadata_for(gid, supplied)
                cfg_path = generate_game_cfg(
                    self.cfg_dir,
                    gid,
                    meta,
                    compatibility_modes=compatibility_modes,
                    compatibility_mask=compatibility_mask,
                    force_compatibility=force_compatibility,
                    progress=self.progress,
                )
            results.append(
                ScrapeResult(
                    game_id=gid,
                    art=art_results.get(gid, []),
                    cfg_path=cfg_path,
                )
            )
        return results


# ---------------------------------------------------------------------------
# Convenience functions
# ---------------------------------------------------------------------------

def download_art(
    game_ids: Iterable[str],
    art_dir: str | os.PathLike[str],
    *,
    mirrors: Optional[Sequence[str]] = None,
    max_workers: int = DEFAULT_MAX_WORKERS,
    overwrite: bool = False,
    cover_hires: bool = False,
    progress: Optional[ProgressCallback] = None,
) -> dict[str, list[ArtAssetResult]]:
    downloader = ArtDownloader(
        art_dir,
        mirrors=mirrors,
        max_workers=max_workers,
        overwrite=overwrite,
        cover_hires=cover_hires,
        progress=progress,
    )
    return downloader.download(game_ids)


def scrape_library(
    opl_root: str | os.PathLike[str],
    game_ids: Iterable[str],
    *,
    mirrors: Optional[Sequence[str]] = None,
    title_db: Optional[TitleDatabase] = None,
    metadata_provider: Optional[MetadataProvider] = None,
    progress: Optional[ProgressCallback] = None,
    cover_hires: bool = False,
    overwrite_art: bool = False,
    compatibility_modes: Optional[Iterable[int]] = None,
    compatibility_mask: Optional[int] = None,
) -> list[ScrapeResult]:
    scraper = OplScraper(
        opl_root,
        mirrors=mirrors,
        title_db=title_db,
        metadata_provider=metadata_provider,
        progress=progress,
        cover_hires=cover_hires,
        overwrite_art=overwrite_art,
    )
    return scraper.scrape_games(
        game_ids,
        compatibility_modes=compatibility_modes,
        compatibility_mask=compatibility_mask,
    )