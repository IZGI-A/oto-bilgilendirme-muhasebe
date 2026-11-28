"""Mükellef kayıtları: doğrulama ve CRUD."""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field

from . import db
from .matcher import normalize

_EMAIL = re.compile(r"^[^@\s;,]+@[^@\s;,]+\.[^@\s;,]+$")
_PHONE = re.compile(r"^\+?[\d\s().-]+$")
FIELDS = ("firma_unvani", "vergi_no", "tc_no", "telefon", "mail")


class ValidationError(ValueError):
    def __init__(self, errors: dict[str, str]):
        super().__init__("; ".join(errors.values()))
        self.errors = errors


@dataclass
class MukellefInput:
    firma_unvani: str = ""
    vergi_no: str = ""
    tc_no: str = ""
    telefon: str = ""
    mail: str = ""
    errors: dict[str, str] = field(default_factory=dict)


def is_valid_email(value: str) -> bool:
    return bool(_EMAIL.match(value or ""))


def digits_only(value: str) -> str:
    return re.sub(r"\D", "", value or "")


def is_valid_tckn(tc: str) -> bool:
    if len(tc) != 11 or not tc.isdigit() or tc[0] == "0":
        return False
    d = [int(c) for c in tc]
    if (sum(d[0:9:2]) * 7 - sum(d[1:8:2])) % 10 != d[9]:
        return False
    return sum(d[:10]) % 10 == d[10]


def split_phones(value: str) -> list[str]:
    """Birden fazla telefon ; , / veya satır sonu ile ayrılır (numaranın içindeki boşluklar korunur)."""
    return [" ".join(p.split()) for p in re.split(r"[;,/\n]+", value or "") if p.strip()]


def split_mails(value: str) -> list[str]:
    return [m.strip() for m in re.split(r"[;,\s]+", value or "") if m.strip()]


def clean(data: MukellefInput) -> MukellefInput:
    """Alanları temizler ve doğrular; hatalar data.errors içine yazılır."""
    out = MukellefInput(
        firma_unvani=" ".join((data.firma_unvani or "").split()),
        vergi_no=digits_only(data.vergi_no),
        tc_no=digits_only(data.tc_no),
        telefon="; ".join(split_phones(data.telefon)),
    )
    mails = split_mails(data.mail)
    out.mail = "; ".join(mails)
    errors = out.errors
    if not out.firma_unvani:
        errors["firma_unvani"] = "Firma ünvanı boş olamaz"
    if out.vergi_no and len(out.vergi_no) != 10:
        errors["vergi_no"] = "Vergi no 10 haneli olmalı"
    if out.tc_no and not is_valid_tckn(out.tc_no):
        errors["tc_no"] = "TC kimlik no geçersiz"
    if not out.vergi_no and not out.tc_no:
        errors["vergi_no"] = "Vergi no veya TC kimlik no girilmeli"
    bad_phones = [
        p for p in split_phones(out.telefon) if not _PHONE.match(p) or not 7 <= len(digits_only(p)) <= 15
    ]
    if bad_phones:
        errors["telefon"] = "Geçersiz telefon: " + ", ".join(bad_phones)
    bad = [m for m in mails if not _EMAIL.match(m)]
    if bad:
        errors["mail"] = "Geçersiz mail: " + ", ".join(bad)
    return out


def _params(data: MukellefInput) -> dict:
    return {
        "firma_unvani": data.firma_unvani,
        "firma_norm": normalize(data.firma_unvani),
        "vergi_no": data.vergi_no or None,
        "tc_no": data.tc_no or None,
        "telefon": data.telefon,
        "mail": data.mail,
    }


def _unique_error(exc: sqlite3.IntegrityError) -> ValidationError:
    msg = str(exc)
    if "vergi_no" in msg:
        return ValidationError({"vergi_no": "Bu vergi no ile kayıtlı başka bir mükellef var"})
    if "tc_no" in msg:
        return ValidationError({"tc_no": "Bu TC kimlik no ile kayıtlı başka bir mükellef var"})
    return ValidationError({"genel": msg})


def create(data: MukellefInput) -> int:
    data = clean(data)
    if data.errors:
        raise ValidationError(data.errors)
    try:
        with db.connect() as conn:
            cur = conn.execute(
                "INSERT INTO mukellef (firma_unvani, firma_norm, vergi_no, tc_no, telefon, mail) "
                "VALUES (:firma_unvani, :firma_norm, :vergi_no, :tc_no, :telefon, :mail)",
                _params(data),
            )
            return cur.lastrowid
    except sqlite3.IntegrityError as exc:
        raise _unique_error(exc) from exc


def update(mid: int, data: MukellefInput) -> None:
    data = clean(data)
    if data.errors:
        raise ValidationError(data.errors)
    try:
        with db.connect() as conn:
            conn.execute(
                "UPDATE mukellef SET firma_unvani=:firma_unvani, firma_norm=:firma_norm, "
                "vergi_no=:vergi_no, tc_no=:tc_no, telefon=:telefon, mail=:mail, "
                "updated_at=datetime('now', 'localtime') WHERE id=:id",
                {**_params(data), "id": mid},
            )
    except sqlite3.IntegrityError as exc:
        raise _unique_error(exc) from exc


def set_active(mid: int, active: bool) -> None:
    with db.connect() as conn:
        conn.execute(
            "UPDATE mukellef SET aktif=?, updated_at=datetime('now', 'localtime') WHERE id=?",
            (1 if active else 0, mid),
        )


def get(mid: int) -> sqlite3.Row | None:
    with db.connect() as conn:
        return conn.execute("SELECT * FROM mukellef WHERE id=?", (mid,)).fetchone()


# Mükellef listesindeki süzgeçler
FILTERS = {
    "tumu": "aktif = 1",
    "mail_yok": "aktif = 1 AND COALESCE(mail, '') = ''",
    "tel_yok": "aktif = 1 AND COALESCE(telefon, '') = ''",
    "pasif": "aktif = 0",
}


def filter_counts() -> dict[str, int]:
    with db.connect() as conn:
        return {k: conn.execute(f"SELECT COUNT(*) FROM mukellef WHERE {w}").fetchone()[0] for k, w in FILTERS.items()}


def search(q: str = "", page: int = 1, per_page: int = 50, include_passive: bool = False, filtre: str = ""):
    """(satırlar, toplam). Arama ünvan, vergi no, TC no, telefon ve mailde yapılır."""
    if filtre in FILTERS:
        where = [FILTERS[filtre]]
    else:
        where = [] if include_passive else ["aktif = 1"]
    params: list = []
    if q.strip():
        like = f"%{q.strip()}%"
        where.append(
            "(firma_unvani LIKE ? OR firma_norm LIKE ? OR vergi_no LIKE ? OR tc_no LIKE ? OR mail LIKE ? OR telefon LIKE ?)"
        )
        params += [like, f"%{normalize(q)}%", like, like, like, like]
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    with db.connect() as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM mukellef {clause}", params).fetchone()[0]
        rows = conn.execute(
            f"SELECT * FROM mukellef {clause} ORDER BY firma_norm LIMIT ? OFFSET ?",
            params + [per_page, (max(page, 1) - 1) * per_page],
        ).fetchall()
    return rows, total


def last_sends(ids: list[int]) -> dict[int, dict]:
    """Her mükellefin son başarılı gönderimi: {"tarih", "kanallar"} (aynı işteki kanallar)."""
    out: dict[int, dict] = {}
    if not ids:
        return out
    with db.connect() as conn:
        for i in range(0, len(ids), 500):
            chunk = ids[i : i + 500]
            marks = ",".join("?" * len(chunk))
            for r in conn.execute(
                f"SELECT mukellef_id, is_id, kanal, sent_at FROM gonderim_kalem "
                f"WHERE durum = 'gonderildi' AND mukellef_id IN ({marks}) ORDER BY is_id",
                chunk,
            ):
                cur = out.get(r["mukellef_id"])
                if cur is None or r["is_id"] > cur["is_id"]:
                    cur = out[r["mukellef_id"]] = {"is_id": r["is_id"], "tarih": r["sent_at"], "kanallar": []}
                if r["kanal"] not in cur["kanallar"]:
                    cur["kanallar"].append(r["kanal"])
                cur["tarih"] = max(cur["tarih"] or "", r["sent_at"] or "")
    return out


def recent_sends(mid: int, limit: int = 3) -> list[sqlite3.Row]:
    """Düzenleme panelinde gösterilen son gönderimler."""
    with db.connect() as conn:
        return conn.execute(
            "SELECT k.kanal, k.durum, k.dosyalar, COALESCE(k.sent_at, i.created_at) AS tarih FROM gonderim_kalem k "
            "JOIN gonderim_isi i ON i.id = k.is_id WHERE k.mukellef_id = ? ORDER BY k.id DESC LIMIT ?",
            (mid, limit),
        ).fetchall()


def all_rows(include_passive: bool = True) -> list[sqlite3.Row]:
    with db.connect() as conn:
        sql = "SELECT * FROM mukellef"
        if not include_passive:
            sql += " WHERE aktif = 1"
        return conn.execute(sql + " ORDER BY firma_norm").fetchall()


def for_matching() -> list[tuple[int, str, str]]:
    with db.connect() as conn:
        return [
            (r["id"], r["firma_unvani"], r["firma_norm"])
            for r in conn.execute("SELECT id, firma_unvani, firma_norm FROM mukellef WHERE aktif = 1")
        ]


def by_ids(ids: list[int]) -> dict[int, sqlite3.Row]:
    if not ids:
        return {}
    out: dict[int, sqlite3.Row] = {}
    with db.connect() as conn:
        for i in range(0, len(ids), 500):
            chunk = ids[i : i + 500]
            marks = ",".join("?" * len(chunk))
            for r in conn.execute(f"SELECT * FROM mukellef WHERE id IN ({marks})", chunk):
                out[r["id"]] = r
    return out


# --- Manuel klasör eşleşmeleri ---


def manual_matches() -> dict[str, int]:
    with db.connect() as conn:
        return {r[0]: r[1] for r in conn.execute("SELECT klasor_adi_norm, mukellef_id FROM klasor_eslesme")}


def manual_match_rows() -> list[sqlite3.Row]:
    with db.connect() as conn:
        return conn.execute(
            "SELECT k.klasor_adi, k.klasor_adi_norm, m.id AS mukellef_id, m.firma_unvani "
            "FROM klasor_eslesme k JOIN mukellef m ON m.id = k.mukellef_id ORDER BY k.klasor_adi"
        ).fetchall()


def save_manual_match(folder_name: str, mukellef_id: int) -> None:
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO klasor_eslesme (klasor_adi_norm, klasor_adi, mukellef_id) VALUES (?, ?, ?) "
            "ON CONFLICT(klasor_adi_norm) DO UPDATE SET klasor_adi=excluded.klasor_adi, mukellef_id=excluded.mukellef_id",
            (normalize(folder_name), folder_name, mukellef_id),
        )


def delete_manual_match(folder_norm: str) -> None:
    with db.connect() as conn:
        conn.execute("DELETE FROM klasor_eslesme WHERE klasor_adi_norm=?", (folder_norm,))
