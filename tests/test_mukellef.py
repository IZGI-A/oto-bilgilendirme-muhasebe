import io

import pytest
from openpyxl import Workbook

from app import excel_io, mukellef_repo
from app.mukellef_repo import MukellefInput, ValidationError

VALID_TC = "10000000146"


def test_tckn_validation():
    assert mukellef_repo.is_valid_tckn(VALID_TC)
    assert not mukellef_repo.is_valid_tckn("10000000145")
    assert not mukellef_repo.is_valid_tckn("01234567890")


def test_create_validation_and_unique():
    mid = mukellef_repo.create(MukellefInput("ABC LTD", "0123456789", "", "", "a@b.com, c@d.com"))
    row = mukellef_repo.get(mid)
    assert row["vergi_no"] == "0123456789"
    assert row["mail"] == "a@b.com; c@d.com"
    with pytest.raises(ValidationError) as e:
        mukellef_repo.create(MukellefInput("Başka", "0123456789"))
    assert "vergi_no" in e.value.errors
    with pytest.raises(ValidationError) as e:
        mukellef_repo.create(MukellefInput("X", "", "", "", "gecersiz-mail"))
    assert set(e.value.errors) == {"vergi_no", "mail"}


def _xlsx(rows, headers=("Firma Ünvanı", "Vergi No", "TC Kimlik No", "Telefon", "Mail Adresi")) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.append(list(headers))
    for r in rows:
        ws.append(list(r))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_import_preview_and_apply():
    mukellef_repo.create(MukellefInput("MEVCUT FİRMA", "1111111111", "", "", "eski@firma.com"))
    content = _xlsx(
        [
            ("YENİ FİRMA", 123456789, None, "05321234567", "yeni@firma.com"),  # baştaki sıfır silinmiş VKN
            ("MEVCUT FİRMA", "1111111111", None, None, "yeni@mevcut.com"),
            ("BOŞ HÜCRE", "1111111111", None, None, None),  # dosya içinde tekrar
            ("HATALI", "12", None, None, "x@y.com"),
            ("ŞAHIS", None, float(VALID_TC), None, None),
            (None, None, None, None, None),  # boş satır atlanır
        ]
    )
    pv = excel_io.build_preview(content)
    durumlar = [(r.satir, r.durum) for r in pv.rows]
    assert durumlar == [(2, "yeni"), (3, "guncelle"), (4, "hatali"), (5, "hatali"), (6, "yeni")]
    assert pv.rows[0].data.vergi_no == "0123456789"
    assert pv.rows[4].data.tc_no == VALID_TC

    added, updated = excel_io.apply_preview(pv)
    assert (added, updated) == (2, 1)
    rows, total = mukellef_repo.search("")
    assert total == 3
    assert mukellef_repo.search("mevcut")[0][0]["mail"] == "yeni@mevcut.com"


def test_import_empty_cells_keep_existing_values():
    mukellef_repo.create(MukellefInput("FİRMA", "2222222222", "", "05329999999", "a@b.com"))
    pv = excel_io.build_preview(_xlsx([("FİRMA", "2222222222", None, None, None)]))
    assert pv.rows[0].durum == "ayni"


def test_import_is_atomic(monkeypatch):
    pv = excel_io.build_preview(_xlsx([("A", "3333333333", None, None, None), ("B", "4444444444", None, None, None)]))
    # Önizlemeden sonra başka bir yoldan aynı vergi no eklenirse transaction tamamen geri alınmalı
    mukellef_repo.create(MukellefInput("ARA KAYIT", "4444444444"))
    with pytest.raises(Exception):
        excel_io.apply_preview(pv)
    assert mukellef_repo.search("")[1] == 1


def test_import_bad_header():
    with pytest.raises(excel_io.ExcelFormatError):
        excel_io.build_preview(_xlsx([("a", "b", "c")], headers=("x", "y", "z")))
    with pytest.raises(excel_io.ExcelFormatError):
        excel_io.build_preview(b"not an excel file")


def test_export_roundtrip():
    mukellef_repo.create(MukellefInput("FİRMA 1", "0000000001", "", "", "a@b.com"))
    mukellef_repo.create(MukellefInput("FİRMA 2", "", VALID_TC, "02121234567", ""))
    pv = excel_io.build_preview(excel_io.export_mukellefler())
    assert [r.durum for r in pv.rows] == ["ayni", "ayni"]


def _xls(rows) -> bytes:
    import xlwt

    wb = xlwt.Workbook()
    ws = wb.add_sheet("Mükellefler")
    for r, row in enumerate([("Firma Ünvanı", "Vergi No", "TC Kimlik No", "Telefon", "Mail Adresi"), *rows]):
        for c, value in enumerate(row):
            if value is not None:
                ws.write(r, c, value)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_import_old_xls_format():
    content = _xls([("ÇELİK İNŞAAT", 123456789, None, "05321234567", "a@b.com"), ("ŞAHIS", None, float(VALID_TC), None, None)])
    assert content[:4] == b"\xd0\xcf\x11\xe0"
    pv = excel_io.build_preview(content)
    assert [(r.durum, r.data.firma_unvani, r.data.vergi_no, r.data.tc_no) for r in pv.rows] == [
        ("yeni", "ÇELİK İNŞAAT", "0123456789", ""),
        ("yeni", "ŞAHIS", "", VALID_TC),
    ]


def test_import_html_disguised_as_xls():
    with pytest.raises(excel_io.ExcelFormatError, match="web sayfası"):
        excel_io.build_preview(b"<html><table><tr><td>Firma</td></tr></table></html>")


def test_telefon_validation_and_excel_leading_zero():
    mid = mukellef_repo.create(MukellefInput("TEL FİRMA", "3333333333", "", "  +90 (532)  123-45-67 ", ""))
    assert mukellef_repo.get(mid)["telefon"] == "+90 (532) 123-45-67"
    for bad in ("abc", "12345"):
        with pytest.raises(ValidationError) as exc:
            mukellef_repo.create(MukellefInput("X", "4444444440", "", bad, ""))
        assert "telefon" in exc.value.errors
    pv = excel_io.build_preview(_xlsx([("SAYI TEL", "5555555555", None, 5321234567, None)]))
    assert pv.rows[0].data.telefon == "05321234567"


def test_migration_clears_sgk_values(tmp_path, monkeypatch):
    import sqlite3

    from app import db, settings

    monkeypatch.setenv("TAHAKKUK_DATA_DIR", str(tmp_path / "eski"))
    conn = sqlite3.connect(settings.db_path())
    conn.executescript(db.SCHEMA_V1 + "PRAGMA user_version = 1;")
    conn.execute("INSERT INTO mukellef (firma_unvani, firma_norm, vergi_no, sgk_sicil_no) VALUES ('A', 'a', '1', 'SGK1')")
    conn.commit()
    conn.close()
    db.init()
    with db.connect() as c:
        row = c.execute("SELECT * FROM mukellef").fetchone()
    assert "sgk_sicil_no" not in row.keys() and row["telefon"] is None and row["firma_unvani"] == "A"


def test_multiple_phones():
    mid = mukellef_repo.create(MukellefInput("ÇOK TEL", "6666666666", "", "0532 111 22 33 , 0212 444 55 66;; ", ""))
    assert mukellef_repo.get(mid)["telefon"] == "0532 111 22 33; 0212 444 55 66"
    with pytest.raises(ValidationError) as exc:
        mukellef_repo.create(MukellefInput("X", "6666666660", "", "05321112233; abc", ""))
    assert exc.value.errors["telefon"] == "Geçersiz telefon: abc"
    pv = excel_io.build_preview(_xlsx([("EXCEL TEL", "7777777777", None, "5321234567 / 2124445566", None)]))
    assert pv.rows[0].data.telefon == "05321234567; 02124445566"
