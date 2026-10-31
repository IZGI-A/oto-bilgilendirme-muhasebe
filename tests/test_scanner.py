from datetime import date, datetime

import pytest

from app import scanner
from tests.conftest import make_file


def test_scan_date_range_inclusive_and_structure(zirvedata):
    t = zirvedata / "AHMET YILMAZ" / "DOKÜMANLAR" / "TAHAKKUK"
    make_file(t / "eski.pdf", datetime(2026, 9, 30, 23, 59, 59))
    make_file(t / "ilk_gun.pdf", datetime(2026, 10, 1, 0, 0, 0))
    make_file(t / "son_gun.pdf", datetime(2026, 10, 31, 23, 59, 59))
    make_file(t / "EKIM" / "alt_klasor.pdf", datetime(2026, 10, 15))
    make_file(t / "~$gecici.docx", datetime(2026, 10, 15))
    make_file(t / "Thumbs.db", datetime(2026, 10, 15))
    # TAHAKKUK dışındaki dosyalar taranmaz
    make_file(zirvedata / "AHMET YILMAZ" / "DOKÜMANLAR" / "BEYANNAME" / "b.pdf", datetime(2026, 10, 15))

    result = scanner.scan(str(zirvedata), date(2026, 10, 1), date(2026, 10, 31))
    names = sorted(f.name for f in result.folders[0].files)
    assert names == ["alt_klasor.pdf", "ilk_gun.pdf", "son_gun.pdf"]


def test_scan_finds_differently_written_folders(zirvedata):
    make_file(zirvedata / "AYŞE KAYA" / "Dokumanlar" / "tahakkuk" / "a.pdf", datetime(2026, 10, 5))
    (zirvedata / "BOŞ KLASÖR").mkdir()
    result = scanner.scan(str(zirvedata), date(2026, 10, 1), date(2026, 10, 31))
    by_name = {f.name: f for f in result.folders}
    assert [f.name for f in by_name["AYŞE KAYA"].files] == ["a.pdf"]
    assert by_name["BOŞ KLASÖR"].has_tahakkuk is False
    assert result.folder_count == 2


def test_scan_both_tahakkuk_locations(zirvedata):
    person = zirvedata / "AHMET_YILMAZ" / "DOKÜMANLAR"
    make_file(person / "TAHAKKUK" / "kdv.pdf", datetime(2026, 10, 5))
    make_file(person / "E_BİLDİRGE" / "TAHAKKUK" / "sgk.pdf", datetime(2026, 10, 6))
    make_file(person / "E_BİLDİRGE" / "BİLDİRGE" / "bildirge.pdf", datetime(2026, 10, 6))
    # Sadece E-Bildirge tahakkuku olan, adı farklı yazılmış kişi
    make_file(zirvedata / "AYSE_KAYA" / "Dokumanlar" / "E_BILDIRGE" / "tahakkuk" / "sgk.pdf", datetime(2026, 10, 7))

    result = scanner.scan(str(zirvedata), date(2026, 10, 1), date(2026, 10, 31))
    by_name = {f.name: f for f in result.folders}
    ahmet = {(f.folder, f.name) for f in by_name["AHMET_YILMAZ"].files}
    assert ahmet == {("DOKÜMANLAR/TAHAKKUK", "kdv.pdf"), ("DOKÜMANLAR/E_BİLDİRGE/TAHAKKUK", "sgk.pdf")}
    assert [f.name for f in by_name["AYSE_KAYA"].files] == ["sgk.pdf"]
    assert by_name["AYSE_KAYA"].has_tahakkuk

    only_first = scanner.scan(str(zirvedata), date(2026, 10, 1), date(2026, 10, 31), ["DOKÜMANLAR/TAHAKKUK"])
    assert [f.name for f in only_first.folders[0].files] == ["kdv.pdf"]


def test_overlapping_subpaths_do_not_duplicate(zirvedata):
    make_file(zirvedata / "X" / "DOKÜMANLAR" / "TAHAKKUK" / "a.pdf", datetime(2026, 10, 5))
    result = scanner.scan(
        str(zirvedata), date(2026, 10, 1), date(2026, 10, 31), ["DOKÜMANLAR", "DOKÜMANLAR\\TAHAKKUK"]
    )
    assert [f.name for f in result.folders[0].files] == ["a.pdf"]


def test_scan_errors(tmp_path):
    with pytest.raises(scanner.ScanError):
        scanner.scan(str(tmp_path / "yok"), date(2026, 1, 1), date(2026, 1, 2))
    with pytest.raises(scanner.ScanError):
        scanner.scan("", date(2026, 1, 1), date(2026, 1, 2))
    with pytest.raises(scanner.ScanError):
        scanner.scan(str(tmp_path), date(2026, 1, 2), date(2026, 1, 1))
