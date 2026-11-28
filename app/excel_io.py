"""Mükellef listesinin Excel'den içe ve Excel'e dışa aktarılması."""
from __future__ import annotations

import io
from dataclasses import dataclass, field

import xlrd
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from . import db, mukellef_repo
from .matcher import normalize
from .mukellef_repo import MukellefInput

COLUMNS = [
    ("firma_unvani", "Firma Ünvanı"),
    ("vergi_no", "Vergi No"),
    ("tc_no", "TC Kimlik No"),
    ("telefon", "Telefon"),
    ("mail", "Mail Adresi"),
]

_HEADER_ALIASES = {
    "firma_unvani": {"firma unvani", "unvan", "unvani", "firma", "firma adi", "mukellef", "ad soyad unvan"},
    "vergi_no": {"vergi no", "vergi numarasi", "vkn", "vergi kimlik no"},
    "tc_no": {"tc kimlik no", "tc no", "tckn", "tc", "tc kimlik numarasi", "kimlik no"},
    "telefon": {"telefon", "telefon no", "telefon numarasi", "tel", "tel no", "gsm", "cep", "cep telefonu", "cep tel"},
    "mail": {"mail adresi", "mail", "e posta", "eposta", "email", "e mail", "mail adresleri"},
}
_HEADER_LOOKUP = {alias: key for key, aliases in _HEADER_ALIASES.items() for alias in aliases}


class ExcelFormatError(ValueError):
    pass


@dataclass
class ImportRow:
    satir: int
    durum: str  # yeni | guncelle | ayni | hatali
    data: MukellefInput
    mukellef_id: int | None = None
    degisenler: list[str] = field(default_factory=list)
    # Değişen alanın etiketi -> (eski, yeni)
    eski_yeni: dict[str, tuple[str, str]] = field(default_factory=dict)
    hatalar: list[str] = field(default_factory=list)
    yeniden_aktif: bool = False


@dataclass
class ImportPreview:
    rows: list[ImportRow]

    def count(self, durum: str) -> int:
        return sum(1 for r in self.rows if r.durum == durum)


def _cell_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else repr(value)
    return str(value).strip()


def _fix_vergi_no(value: str) -> str:
    digits = mukellef_repo.digits_only(value)
    # Excel sayıya çevirince baştaki sıfır silinir: 9 haneli VKN -> 10 haneye tamamla
    if len(digits) == 9:
        digits = digits.zfill(10)
    return digits


def _fix_telefon(value: str) -> str:
    # Excel sayıya çevirince baştaki sıfır silinir: 5321234567 -> 05321234567
    def fix(phone: str) -> str:
        return "0" + phone if phone.isdigit() and len(phone) == 10 and phone[0] in "2345" else phone

    return "; ".join(fix(p) for p in mukellef_repo.split_phones(value))


_OLE_SIGNATURE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"  # eski .xls (Excel 97-2003)
_ZIP_SIGNATURE = b"PK\x03\x04"  # .xlsx / .xlsm
_SAVE_AS_HINT = "Dosyayı Excel'de açıp Farklı Kaydet → Excel Çalışma Kitabı (*.xlsx) olarak kaydedip tekrar deneyin."


def _sheet_rows(content: bytes) -> list[tuple]:
    """İlk sayfanın satırları. Biçim uzantıya göre değil dosya içeriğine göre belirlenir."""
    if content.startswith(_ZIP_SIGNATURE):
        try:
            wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        except Exception as exc:  # openpyxl çok çeşitli hatalar fırlatabiliyor
            raise ExcelFormatError("Dosya okunamadı. " + _SAVE_AS_HINT) from exc
        try:
            return list(wb.worksheets[0].iter_rows(values_only=True))
        finally:
            wb.close()

    if content.startswith(_OLE_SIGNATURE):
        try:
            book = xlrd.open_workbook(file_contents=content, on_demand=True)
        except xlrd.XLRDError as exc:
            if "encrypt" in str(exc).lower():
                raise ExcelFormatError("Dosya şifreli. Şifreyi kaldırıp tekrar deneyin.") from exc
            raise ExcelFormatError("Dosya okunamadı. " + _SAVE_AS_HINT) from exc
        except Exception as exc:
            raise ExcelFormatError("Dosya okunamadı. " + _SAVE_AS_HINT) from exc
        try:
            sheet = book.sheet_by_index(0)
            return [tuple(sheet.row_values(i)) for i in range(sheet.nrows)]
        finally:
            book.release_resources()

    if content.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"<"):
        # Bazı programlar web sayfasını .xls uzantısıyla kaydeder
        raise ExcelFormatError("Bu dosya gerçek bir Excel dosyası değil (web sayfası biçiminde). " + _SAVE_AS_HINT)
    raise ExcelFormatError("Dosya Excel biçiminde değil. .xlsx veya .xls dosyası seçin.")


def read_rows(content: bytes) -> list[tuple[int, MukellefInput]]:
    rows = iter(_sheet_rows(content))
    mapping: dict[int, str] = {}
    header_row = 0
    for idx, row in enumerate(rows, start=1):
        candidate = {}
        for col, value in enumerate(row):
            key = _HEADER_LOOKUP.get(normalize(_cell_text(value)))
            if key and key not in candidate.values():
                candidate[col] = key
        if len(candidate) >= 3:
            mapping, header_row = candidate, idx
            break
        if idx >= 10:
            break
    if not mapping:
        raise ExcelFormatError(
            "Başlık satırı bulunamadı. İlk satırda şu sütunlar olmalı: "
            + ", ".join(label for _, label in COLUMNS)
        )
    missing = [label for key, label in COLUMNS if key not in mapping.values()]
    if "Firma Ünvanı" in missing:
        raise ExcelFormatError("'Firma Ünvanı' sütunu bulunamadı.")

    out: list[tuple[int, MukellefInput]] = []
    for idx, row in enumerate(rows, start=header_row + 1):
        values = {key: _cell_text(row[col]) if col < len(row) else "" for col, key in mapping.items()}
        if not any(values.values()):
            continue
        if "vergi_no" in values:
            values["vergi_no"] = _fix_vergi_no(values["vergi_no"])
        if values.get("telefon"):
            values["telefon"] = _fix_telefon(values["telefon"])
        out.append((idx, MukellefInput(**values)))
    return out


def build_preview(content: bytes) -> ImportPreview:
    """Excel satırlarını mevcut kayıtlarla karşılaştırır. Boş hücreler mevcut değeri değiştirmez."""
    parsed = read_rows(content)
    existing = mukellef_repo.all_rows(include_passive=True)
    by_vkn = {r["vergi_no"]: r for r in existing if r["vergi_no"]}
    by_tc = {r["tc_no"]: r for r in existing if r["tc_no"]}
    seen_vkn: dict[str, int] = {}
    seen_tc: dict[str, int] = {}

    result: list[ImportRow] = []
    for satir, raw in parsed:
        vkn = mukellef_repo.digits_only(raw.vergi_no)
        tc = mukellef_repo.digits_only(raw.tc_no)
        hatalar: list[str] = []
        if vkn and vkn in seen_vkn:
            hatalar.append(f"Vergi no {seen_vkn[vkn]}. satırda da var")
        if tc and tc in seen_tc:
            hatalar.append(f"TC no {seen_tc[tc]}. satırda da var")
        if vkn:
            seen_vkn.setdefault(vkn, satir)
        if tc:
            seen_tc.setdefault(tc, satir)

        match_vkn = by_vkn.get(vkn) if vkn else None
        match_tc = by_tc.get(tc) if tc else None
        if match_vkn and match_tc and match_vkn["id"] != match_tc["id"]:
            hatalar.append("Vergi no ve TC no farklı mükelleflere ait")
        current = match_vkn or match_tc

        if current is None:
            data = mukellef_repo.clean(raw)
            row = ImportRow(satir, "yeni", data)
        else:
            merged = MukellefInput(
                **{f: (getattr(raw, f) or "") or (current[f] or "") for f in mukellef_repo.FIELDS}
            )
            data = mukellef_repo.clean(merged)
            eski_yeni = {
                label: (current[f] or "", getattr(data, f) or "")
                for f, label in COLUMNS
                if (getattr(data, f) or "") != (current[f] or "")
            }
            degisenler = list(eski_yeni)
            yeniden_aktif = not current["aktif"]
            durum = "guncelle" if degisenler or yeniden_aktif else "ayni"
            row = ImportRow(
                satir, durum, data, current["id"], degisenler, eski_yeni=eski_yeni, yeniden_aktif=yeniden_aktif
            )

        hatalar += list(data.errors.values())
        if hatalar:
            row.durum = "hatali"
            row.hatalar = hatalar
        result.append(row)
    return ImportPreview(result)


def apply_preview(preview: ImportPreview) -> tuple[int, int]:
    """Hatalı olmayan satırları tek transaction içinde yazar. (eklenen, güncellenen)"""
    inserts = [r for r in preview.rows if r.durum == "yeni"]
    updates = [r for r in preview.rows if r.durum == "guncelle"]
    with db.transaction() as conn:
        conn.executemany(
            "INSERT INTO mukellef (firma_unvani, firma_norm, vergi_no, tc_no, telefon, mail) "
            "VALUES (:firma_unvani, :firma_norm, :vergi_no, :tc_no, :telefon, :mail)",
            [mukellef_repo._params(r.data) for r in inserts],
        )
        conn.executemany(
            "UPDATE mukellef SET firma_unvani=:firma_unvani, firma_norm=:firma_norm, vergi_no=:vergi_no, "
            "tc_no=:tc_no, telefon=:telefon, mail=:mail, aktif=1, "
            "updated_at=datetime('now', 'localtime') WHERE id=:id",
            [{**mukellef_repo._params(r.data), "id": r.mukellef_id} for r in updates],
        )
    return len(inserts), len(updates)


def _write_sheet(ws, headers: list[str], rows: list[list], text_cols: set[int]) -> None:
    ws.append(headers)
    for cell in ws[1]:
        cell.font = Font(bold=True)
    for row in rows:
        ws.append(row)
    for col in text_cols:
        for (cell,) in ws.iter_rows(min_row=2, min_col=col, max_col=col):
            cell.number_format = "@"
    for col, header in enumerate(headers, start=1):
        width = max([len(str(header))] + [len(str(r[col - 1] or "")) for r in rows[:500]])
        ws.column_dimensions[get_column_letter(col)].width = min(max(width + 2, 10), 60)
    ws.freeze_panes = "A2"


def export_mukellefler() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Mükellefler"
    rows = [
        [r["firma_unvani"], r["vergi_no"] or "", r["tc_no"] or "", r["telefon"] or "", r["mail"]]
        for r in mukellef_repo.all_rows(include_passive=False)
    ]
    # Numaralar metin olarak yazılır, baştaki sıfırlar korunur
    _write_sheet(ws, [label for _, label in COLUMNS], rows, text_cols={2, 3, 4})
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def sample_workbook() -> bytes:
    """İçe aktarma için örnek dosya: doğru başlıklar ve iki örnek satır."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Mükellefler"
    rows = [
        ["ÖRNEK GIDA LTD. ŞTİ.", "1234567890", "", "0532 123 45 67", "muhasebe@ornekgida.com"],
        ["AYŞE ÖRNEK", "", "10000000146", "0533 765 43 21; 0352 222 33 44", "ayse@ornek.com; muhasebe@ornek.com"],
    ]
    _write_sheet(ws, [label for _, label in COLUMNS], rows, text_cols={2, 3, 4})
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def export_table(title: str, headers: list[str], rows: list[list]) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = title[:31]
    _write_sheet(ws, headers, rows, text_cols=set())
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
