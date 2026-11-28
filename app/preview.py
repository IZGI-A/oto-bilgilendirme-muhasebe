"""Tarama sonucunu mükelleflerle eşleştirip gönderim önizlemesi oluşturur."""
from __future__ import annotations

import sqlite3
import threading
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import date
from typing import Sequence

from . import db, mukellef_repo, scanner
from .matcher import Matcher
from .mukellef_repo import split_mails
from .scanner import FileInfo


@dataclass
class PreviewFile:
    id: str
    info: FileInfo
    sent_at: str | None = None


@dataclass
class PreviewRow:
    mukellef: sqlite3.Row | None
    folders: list[str]
    files: list[PreviewFile] = field(default_factory=list)
    # hazir | mail_yok | eslesmedi | gonderildi
    status: str = "hazir"
    note: str = ""

    @property
    def recipients(self) -> list[str]:
        return split_mails(self.mukellef["mail"]) if self.mukellef else []

    @property
    def total_size(self) -> int:
        return sum(f.info.size for f in self.files)


@dataclass
class Preview:
    id: str
    start: date
    end: date
    rows: list[PreviewRow]
    folder_count: int
    missing_tahakkuk: list[str]
    folder_errors: list[str]
    seconds: float

    def count(self, status: str) -> int:
        return sum(1 for r in self.rows if r.status == status)

    def files_by_id(self) -> dict[str, tuple[PreviewRow, PreviewFile]]:
        return {f.id: (row, f) for row in self.rows for f in row.files}


def sent_lookup(files: list[FileInfo]) -> dict[tuple[str, int, float], str]:
    """(yol, boyut, mtime) -> son gönderim tarihi."""
    out: dict[tuple[str, int, float], str] = {}
    paths = list({f.path for f in files})
    with db.connect() as conn:
        for i in range(0, len(paths), 500):
            chunk = paths[i : i + 500]
            marks = ",".join("?" * len(chunk))
            for r in conn.execute(
                f"SELECT yol, boyut, mtime, MAX(sent_at) FROM gonderilen_dosya WHERE yol IN ({marks}) "
                "GROUP BY yol, boyut, mtime",
                chunk,
            ):
                out[(r[0], r[1], r[2])] = r[3]
    return out


def build(
    root: str, start: date, end: date, subpaths: Sequence[str] = scanner.DEFAULT_SUBPATHS
) -> Preview:
    result = scanner.scan(root, start, end, subpaths)
    matcher = Matcher(mukellef_repo.for_matching(), mukellef_repo.manual_matches())

    with_files = [f for f in result.folders if f.files]
    grouped: OrderedDict[int, list[scanner.FolderResult]] = OrderedDict()
    unmatched: list[tuple[scanner.FolderResult, str]] = []
    for folder in with_files:
        mid, how = matcher.match(folder.name)
        if mid is None:
            unmatched.append((folder, how))
        else:
            grouped.setdefault(mid, []).append(folder)

    sent = sent_lookup([f for folder in with_files for f in folder.files])
    mukellefler = mukellef_repo.by_ids(list(grouped))

    rows: list[PreviewRow] = []
    counter = 0

    def make_files(infos: list[FileInfo]) -> list[PreviewFile]:
        nonlocal counter
        out = []
        for info in infos:
            counter += 1
            out.append(PreviewFile(str(counter), info, sent.get((info.path, info.size, info.mtime))))
        return out

    for mid, folders in grouped.items():
        row = PreviewRow(mukellefler[mid], [f.name for f in folders])
        row.files = make_files([fi for f in folders for fi in f.files])
        if not row.recipients:
            row.status, row.note = "mail_yok", "Mükellefin mail adresi yok"
        elif all(f.sent_at for f in row.files):
            row.status, row.note = "gonderildi", "Tüm dosyalar daha önce gönderildi"
        rows.append(row)
    rows.sort(key=lambda r: r.mukellef["firma_norm"])

    for folder, how in unmatched:
        row = PreviewRow(None, [folder.name], status="eslesmedi", note=how)
        row.files = make_files(folder.files)
        rows.append(row)

    return Preview(
        id=uuid.uuid4().hex,
        start=start,
        end=end,
        rows=rows,
        folder_count=result.folder_count,
        missing_tahakkuk=[f.name for f in result.folders if not f.has_tahakkuk],
        folder_errors=[f.error for f in result.folders if f.error],
        seconds=result.seconds,
    )


def refresh_sent(pv: Preview) -> None:
    """Önizleme sonradan tekrar gösterildiğinde (sekme değişince) arada gönderilen dosyaları işaretler."""
    sent = sent_lookup([f.info for row in pv.rows for f in row.files])
    for row in pv.rows:
        for f in row.files:
            f.sent_at = sent.get((f.info.path, f.info.size, f.info.mtime))
        if row.status in ("hazir", "gonderildi") and row.files:
            if all(f.sent_at for f in row.files):
                row.status, row.note = "gonderildi", "Tüm dosyalar daha önce gönderildi"
            else:
                row.status, row.note = "hazir", ""


class PreviewStore:
    """Son önizlemeleri bellekte tutar (gönderimde sadece önizlemedeki dosyalar kabul edilir)."""

    def __init__(self, max_items: int = 10):
        self._items: OrderedDict[str, Preview] = OrderedDict()
        self._lock = threading.Lock()
        self._max = max_items

    def put(self, preview: Preview) -> None:
        with self._lock:
            self._items[preview.id] = preview
            while len(self._items) > self._max:
                self._items.popitem(last=False)

    def get(self, preview_id: str) -> Preview | None:
        with self._lock:
            return self._items.get(preview_id)

    def latest(self) -> Preview | None:
        with self._lock:
            return next(reversed(self._items.values()), None)


store = PreviewStore()
