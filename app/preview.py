"""Tarama sonucunu mükelleflerle eşleştirip gönderim önizlemesi oluşturur."""
from __future__ import annotations

import sqlite3
import threading
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import date
from typing import Sequence

from . import db, mukellef_repo, scanner, whatsapp
from .matcher import Matcher
from .mukellef_repo import split_mails
from .scanner import FileInfo

KANALLAR = ("mail", "whatsapp")


@dataclass
class PreviewFile:
    id: str
    info: FileInfo
    # kanal -> o kanaldan son gönderim tarihi
    sent: dict[str, str] = field(default_factory=dict)

    @property
    def sent_at(self) -> str | None:
        """Herhangi bir kanaldan son gönderim tarihi."""
        return max(self.sent.values(), default=None)


@dataclass
class PreviewRow:
    mukellef: sqlite3.Row | None
    folders: list[str]
    files: list[PreviewFile] = field(default_factory=list)
    # hazir | alici_yok | eslesmedi | gonderildi
    status: str = "hazir"
    note: str = ""
    # Önizlemede gösterilen kanallar (WhatsApp kapalıysa sadece mail)
    kanallar: tuple[str, ...] = ("mail",)
    # Tabloda işaretli gelen kanallar: mükellefe en son kullanılanlar, yoksa mail (yoksa WhatsApp)
    default_kanallar: list[str] = field(default_factory=list)

    def recipients_for(self, kanal: str) -> list[str]:
        """Mail adresleri veya WhatsApp numaraları (905321234567 biçiminde)."""
        if self.mukellef is None or kanal not in self.kanallar:
            return []
        if kanal == "whatsapp":
            return whatsapp.phones_of(self.mukellef["telefon"] or "")
        return split_mails(self.mukellef["mail"])

    @property
    def available_kanallar(self) -> list[str]:
        return [k for k in self.kanallar if self.recipients_for(k)]

    @property
    def recipients(self) -> list[str]:
        return [r for k in self.kanallar for r in self.recipients_for(k)]

    def missing_note(self, kanal: str) -> str:
        """Kanalın neden kullanılamadığı (tabloda kutunun yanında gösterilir)."""
        if kanal == "mail":
            return "Mail adresi yok"
        return "Telefon anlaşılamadı" if (self.mukellef and (self.mukellef["telefon"] or "").strip()) else "Telefon yok"

    def file_selected_by_default(self, f: PreviewFile) -> bool:
        return any(k not in f.sent for k in self.default_kanallar)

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
    kanallar: tuple[str, ...] = ("mail",)

    def count(self, status: str) -> int:
        return sum(1 for r in self.rows if r.status == status)

    def files_by_id(self) -> dict[str, tuple[PreviewRow, PreviewFile]]:
        return {f.id: (row, f) for row in self.rows for f in row.files}


def sent_lookup(files: list[FileInfo]) -> dict[tuple[str, int, float], dict[str, str]]:
    """(yol, boyut, mtime) -> {kanal: son gönderim tarihi}."""
    out: dict[tuple[str, int, float], dict[str, str]] = {}
    paths = list({f.path for f in files})
    with db.connect() as conn:
        for i in range(0, len(paths), 500):
            chunk = paths[i : i + 500]
            marks = ",".join("?" * len(chunk))
            for r in conn.execute(
                f"SELECT yol, boyut, mtime, kanal, MAX(sent_at) FROM gonderilen_dosya WHERE yol IN ({marks}) "
                "GROUP BY yol, boyut, mtime, kanal",
                chunk,
            ):
                out.setdefault((r[0], r[1], r[2]), {})[r[3]] = r[4]
    return out


def last_kanallar(mukellef_ids: list[int]) -> dict[int, set[str]]:
    """Her mükellefin son gönderim işinde kullanılan kanallar."""
    out: dict[int, set[str]] = {}
    with db.connect() as conn:
        for i in range(0, len(mukellef_ids), 500):
            chunk = mukellef_ids[i : i + 500]
            marks = ",".join("?" * len(chunk))
            for mid, kanal in conn.execute(
                "SELECT k.mukellef_id, k.kanal FROM gonderim_kalem k "
                "JOIN (SELECT mukellef_id, MAX(is_id) AS son FROM gonderim_kalem "
                f"      WHERE mukellef_id IN ({marks}) GROUP BY mukellef_id) s "
                "  ON s.mukellef_id = k.mukellef_id AND s.son = k.is_id",
                chunk,
            ):
                out.setdefault(mid, set()).add(kanal)
    return out


def _finish_row(row: PreviewRow, last: set[str]) -> None:
    """Varsayılan kanalları ve satırın durumunu belirler."""
    available = row.available_kanallar
    row.default_kanallar = [k for k in available if k in last] or available[:1]
    if not available:
        if "whatsapp" in row.kanallar:
            row.status, row.note = "alici_yok", "Mail adresi ve telefonu yok"
        else:
            row.status, row.note = "alici_yok", "Mükellefin mail adresi yok"
    elif row.files and not any(row.file_selected_by_default(f) for f in row.files):
        row.status, row.note = "gonderildi", "Tüm dosyalar daha önce gönderildi"
    else:
        row.status, row.note = "hazir", ""


def build(
    root: str,
    start: date,
    end: date,
    subpaths: Sequence[str] = scanner.DEFAULT_SUBPATHS,
    whatsapp_enabled: bool = False,
) -> Preview:
    kanallar = KANALLAR if whatsapp_enabled else ("mail",)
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
    last = last_kanallar(list(grouped))

    rows: list[PreviewRow] = []
    counter = 0

    def make_files(infos: list[FileInfo]) -> list[PreviewFile]:
        nonlocal counter
        out = []
        for info in infos:
            counter += 1
            out.append(PreviewFile(str(counter), info, dict(sent.get((info.path, info.size, info.mtime), {}))))
        return out

    for mid, folders in grouped.items():
        row = PreviewRow(mukellefler[mid], [f.name for f in folders], kanallar=kanallar)
        row.files = make_files([fi for f in folders for fi in f.files])
        _finish_row(row, last.get(mid, set()))
        rows.append(row)
    rows.sort(key=lambda r: r.mukellef["firma_norm"])

    for folder, how in unmatched:
        row = PreviewRow(None, [folder.name], status="eslesmedi", note=how, kanallar=kanallar)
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
        kanallar=kanallar,
    )


def refresh_sent(pv: Preview) -> None:
    """Önizleme sonradan tekrar gösterildiğinde (sekme değişince) arada gönderilen dosyaları işaretler."""
    sent = sent_lookup([f.info for row in pv.rows for f in row.files])
    rows = [r for r in pv.rows if r.mukellef is not None]
    last = last_kanallar([r.mukellef["id"] for r in rows])
    for row in pv.rows:
        for f in row.files:
            f.sent = dict(sent.get((f.info.path, f.info.size, f.info.mtime), {}))
    for row in rows:
        _finish_row(row, last.get(row.mukellef["id"], set()))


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
