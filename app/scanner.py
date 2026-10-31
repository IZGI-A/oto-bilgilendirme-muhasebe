"""Zirvedata altındaki tahakkuk dosyalarının taranması.

Yapı: <zirvedata>/<KİŞİ_ADI>/<tahakkuk yolu>/**
Tahakkuk yolları ayarlardan gelir (varsayılan: DOKÜMANLAR/TAHAKKUK ve DOKÜMANLAR/E_BİLDİRGE/TAHAKKUK).
Tüm ağaç gezilmez; her kişi klasöründe doğrudan bu yollara gidilir.
Kişi klasörleri paralel taranır (ağ diskinde gecikmeyi gizlemek için).
"""
from __future__ import annotations

import os
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, time
from typing import Sequence

from .matcher import normalize

DEFAULT_SUBPATHS = ("DOKÜMANLAR/TAHAKKUK", "DOKÜMANLAR/E_BİLDİRGE/TAHAKKUK")
_SKIP_NAMES = {"thumbs.db", "desktop.ini", ".ds_store"}


class ScanError(Exception):
    pass


@dataclass(frozen=True)
class FileInfo:
    path: str
    name: str
    size: int
    mtime: float
    # Kişi klasörüne göre dosyanın bulunduğu klasör, ör. DOKÜMANLAR/E_BİLDİRGE/TAHAKKUK
    folder: str = ""

    @property
    def modified(self) -> datetime:
        return datetime.fromtimestamp(self.mtime)


@dataclass
class FolderResult:
    name: str
    path: str
    files: list[FileInfo] = field(default_factory=list)
    has_tahakkuk: bool = True
    error: str = ""


@dataclass
class ScanResult:
    folders: list[FolderResult]
    folder_count: int
    seconds: float


def split_subpath(subpath: str) -> list[str]:
    return [p for p in re.split(r"[\\/]+", subpath.strip()) if p]


def list_person_folders(root: str) -> list[os.DirEntry]:
    if not root:
        raise ScanError("Zirvedata klasörü ayarlanmamış. Ayarlar sayfasından seçin.")
    try:
        with os.scandir(root) as it:
            return [e for e in it if e.is_dir() and not e.name.startswith(".")]
    except FileNotFoundError as exc:
        raise ScanError(f"Zirvedata klasörü bulunamadı: {root}") from exc
    except OSError as exc:
        raise ScanError(f"Zirvedata klasörüne erişilemiyor ({exc.strerror}): {root}") from exc


def _find_child_dir(parent: str, wanted: str) -> str | None:
    """Önce doğrudan yolu dener; adı farklı yazılmışsa (Dokumanlar, dokümanlar...) normalize ederek arar."""
    direct = os.path.join(parent, wanted)
    if os.path.isdir(direct):
        return direct
    key = normalize(wanted)
    try:
        with os.scandir(parent) as it:
            for entry in it:
                if entry.is_dir() and normalize(entry.name) == key:
                    return entry.path
    except OSError:
        return None
    return None


def resolve_subpath(person_path: str, parts: Sequence[str]) -> str | None:
    current: str | None = person_path
    for part in parts:
        current = _find_child_dir(current, part)
        if current is None:
            return None
    return current


def _scan_person(
    name: str, path: str, subpaths: Sequence[Sequence[str]], start_ts: float, end_ts: float
) -> FolderResult:
    result = FolderResult(name=name, path=path)
    roots = []
    for parts in subpaths:
        found = resolve_subpath(path, parts)
        if found and found not in roots:
            roots.append(found)
    if not roots:
        result.has_tahakkuk = False
        return result

    seen: set[str] = set()
    errors = []
    stack = list(roots)
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(entry.path)
                        continue
                    lower = entry.name.lower()
                    if lower in _SKIP_NAMES or lower.startswith("~$") or lower.startswith(".") or entry.path in seen:
                        continue
                    seen.add(entry.path)
                    # Windows'ta stat bilgisi dizin listesiyle gelir, ek sistem çağrısı yapılmaz
                    st = entry.stat()
                    if start_ts <= st.st_mtime <= end_ts:
                        rel = os.path.relpath(current, path).replace(os.sep, "/")
                        result.files.append(FileInfo(entry.path, entry.name, st.st_size, st.st_mtime, rel))
        except OSError as exc:
            errors.append(f"{current}: {exc.strerror or exc}")
    result.error = "; ".join(errors)
    result.files.sort(key=lambda f: (f.mtime, f.name))
    return result


def date_range_ts(start: date, end: date) -> tuple[float, float]:
    """Başlangıç 00:00:00 ile bitiş 23:59:59.999999 dahil."""
    return (
        datetime.combine(start, time.min).timestamp(),
        datetime.combine(end, time.max).timestamp(),
    )


def scan(
    root: str, start: date, end: date, subpaths: Sequence[str] = DEFAULT_SUBPATHS, workers: int = 16
) -> ScanResult:
    if end < start:
        raise ScanError("Bitiş tarihi başlangıç tarihinden önce olamaz.")
    parts = [split_subpath(s) for s in subpaths if split_subpath(s)]
    if not parts:
        raise ScanError("Tahakkuk klasör yolu ayarlanmamış. Ayarlar sayfasından girin.")
    t0 = datetime.now()
    people = list_person_folders(root)
    start_ts, end_ts = date_range_ts(start, end)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        folders = list(pool.map(lambda e: _scan_person(e.name, e.path, parts, start_ts, end_ts), people))
    folders.sort(key=lambda f: normalize(f.name))
    return ScanResult(folders, len(people), (datetime.now() - t0).total_seconds())
