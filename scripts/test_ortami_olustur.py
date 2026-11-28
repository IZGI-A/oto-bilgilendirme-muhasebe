"""Elle deneme için örnek Zirvedata klasörü ve mükellef Excel'i oluşturur.

Çalıştırma:  python -m scripts.test_ortami_olustur
Çıktı:       test_ortami/zirvenet/zirvedata/  ve  test_ortami/mukellefler_test.xlsx
Her çalıştırmada test_ortami/ sıfırdan oluşturulur.
"""
from __future__ import annotations

import os
import shutil
from datetime import date, datetime, timedelta
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font

ROOT = Path(__file__).resolve().parent.parent / "test_ortami"
ZIRVEDATA = ROOT / "zirvenet" / "zirvedata"
TODAY = date.today()
THIS_MONTH = TODAY.replace(day=1)
LAST_MONTH = (THIS_MONTH - timedelta(days=1)).replace(day=1)


def tckn(base9: str) -> str:
    d = [int(c) for c in base9]
    d10 = (sum(d[0:9:2]) * 7 - sum(d[1:8:2])) % 10
    d11 = (sum(d) + d10) % 10
    return f"{base9}{d10}{d11}"


def pdf_bytes(lines: list[str], padding: int = 0) -> bytes:
    """Metin içeren geçerli, tek sayfalık PDF. padding ile dosya boyutu büyütülür."""
    text = "BT /F1 14 Tf 60 780 Td 20 TL " + " ".join(f"({line}) '" for line in lines) + " ET"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        "/Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(text)} >>\nstream\n{text}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{obj}\nendobj\n".encode("latin-1")
    if padding:
        out += b"%" + b"0" * padding + b"\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def add_file(folder: Path, name: str, day: date, firma: str, padding: int = 0) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    ascii_firma = firma.translate(str.maketrans("ÇĞİÖŞÜçğıöşü", "CGIOSUcgiosu"))
    path.write_bytes(
        pdf_bytes(["TAHAKKUK FISI (TEST)", ascii_firma, name, f"Tarih: {day:%d.%m.%Y}"], padding)
    )
    ts = datetime(day.year, day.month, day.day, 10, 30).timestamp()
    os.utime(path, (ts, ts))


def d(month_start: date, day: int) -> date:
    """Bu ay için bugünü geçmeyen, önceki ay için ayın 28'ini geçmeyen gün."""
    limit = TODAY.day if month_start == THIS_MONTH else 28
    return month_start.replace(day=min(day, limit))


def person_dir(person: str) -> Path:
    # Zirve kişi klasörlerini boşluk yerine alt çizgiyle adlandırıyor: AHMET_YILMAZ
    return ZIRVEDATA / person.replace(" ", "_")


def tahakkuk(person: str, docs: str = "DOKÜMANLAR", tah: str = "TAHAKKUK") -> Path:
    return person_dir(person) / docs / tah


def build_folders() -> list[str]:
    notes = []

    p = tahakkuk("AHMET YILMAZ")
    for name, day in [("KDV_TAHAKKUK.pdf", 5), ("MUHTASAR_TAHAKKUK.pdf", 12), ("SGK_TAHAKKUK.pdf", 20)]:
        add_file(p, name, d(THIS_MONTH, day), "AHMET YILMAZ")
    add_file(p, "KDV_TAHAKKUK_ONCEKI_AY.pdf", d(LAST_MONTH, 15), "AHMET YILMAZ")
    add_file(tahakkuk("AHMET YILMAZ", tah="E_BİLDİRGE/TAHAKKUK"), "SGK_EBILDIRGE_TAHAKKUK.pdf", d(THIS_MONTH, 21), "AHMET YILMAZ")
    add_file(tahakkuk("AHMET YILMAZ", tah="E_BİLDİRGE/BİLDİRGE"), "SGK_BILDIRGE.pdf", d(THIS_MONTH, 21), "AHMET YILMAZ")
    notes.append(
        "AHMET YILMAZ: bu ay TAHAKKUK'ta 3 + E_BİLDİRGE/TAHAKKUK'ta 1 dosya (4'ü tek mailde gider), geçen ay 1 dosya; "
        "E_BİLDİRGE/BİLDİRGE altındaki dosya gönderilmez"
    )

    p = tahakkuk("ÇELİK İNŞAAT TİC. LTD. ŞTİ.")
    add_file(p, "KDV_TAHAKKUK.pdf", d(THIS_MONTH, 8), "CELIK INSAAT")
    add_file(p, "DAMGA_VERGISI.pdf", d(THIS_MONTH, 9), "CELIK INSAAT")
    notes.append("ÇELİK İNŞAAT: Excel'de 'Ticaret Limited Şirketi' yazılı, iki mail adresi var")

    p = tahakkuk("AYSE KAYA", tah="E_BILDIRGE/TAHAKKUK")
    add_file(p, "SGK_EBILDIRGE_TAHAKKUK.pdf", d(THIS_MONTH, 3), "AYSE KAYA")
    notes.append("AYSE KAYA: klasör Türkçe karaktersiz, Excel'de 'AYŞE KAYA'; sadece E_BILDIRGE/TAHAKKUK dosyası var")

    p = tahakkuk("DEMİR GIDA A.Ş.", docs="Dokumanlar", tah="tahakkuk")
    add_file(p, "KURUMLAR_VERGISI.pdf", d(THIS_MONTH, 14), "DEMIR GIDA")
    notes.append("DEMİR GIDA A.Ş.: alt klasörler 'Dokumanlar/tahakkuk' olarak farklı yazılmış, Excel'de 'ANONİM ŞİRKETİ'")

    p = tahakkuk("MEHMET ÖZTÜRK")
    add_file(p, "KDV_TAHAKKUK.pdf", d(THIS_MONTH, 10), "MEHMET OZTURK")
    notes.append("MEHMET ÖZTÜRK: Excel'de mail adresi yok, 'Mail adresi yok' görünmeli")

    p = tahakkuk("YILDIZ TEKSTİL SAN. VE TİC. LTD. ŞTİ.")
    for i, day in enumerate([16, 17, 18], start=1):
        add_file(p, f"TAHAKKUK_BUYUK_{i}.pdf", d(THIS_MONTH, day), "YILDIZ TEKSTIL", padding=6_000_000)
    notes.append("YILDIZ TEKSTİL: 3 x ~6 MB dosya, 20 MB sınırı nedeniyle 2 maile bölünmeli")

    p = tahakkuk("KORKMAZ OTOMOTİV")
    add_file(p, "KDV_ONCEKI_AY.pdf", d(LAST_MONTH, 10), "KORKMAZ OTOMOTIV")
    add_file(p / str(TODAY.year), "KDV_ALT_KLASOR.pdf", d(THIS_MONTH, 11), "KORKMAZ OTOMOTIV")
    (p / "~$gecici_dosya.docx").write_bytes(b"temp")
    notes.append("KORKMAZ OTOMOTİV: bu aya ait dosya TAHAKKUK altındaki alt klasörde; geçici ~$ dosyası atlanmalı")

    p = tahakkuk("AKIN ELEKTRİK")
    add_file(p, "KDV_TAHAKKUK.pdf", d(THIS_MONTH, 7), "AKIN ELEKTRIK")
    notes.append("AKIN ELEKTRİK: Excel'de 'AKIN ELEKTRONİK' -> eşleşmez, öneri olarak çıkmalı")

    p = tahakkuk("BİLİNMEYEN FİRMA")
    add_file(p, "KDV_TAHAKKUK.pdf", d(THIS_MONTH, 6), "BILINMEYEN FIRMA")
    notes.append("BİLİNMEYEN FİRMA: Excel'de yok -> 'Eşleşmedi'")

    (person_dir("ZEYNEP ARSLAN") / "BELGELER").mkdir(parents=True)
    notes.append("ZEYNEP ARSLAN: DOKÜMANLAR/TAHAKKUK klasörü yok")

    p = tahakkuk("SELİN ŞAHİN")
    add_file(p, "MUHTASAR_ESKI.pdf", d(LAST_MONTH, 20), "SELIN SAHIN")
    notes.append("SELİN ŞAHİN: sadece geçen aya ait dosya, bu ay taramasında görünmemeli")

    # Beyanname gibi TAHAKKUK dışındaki klasörler taranmaz
    add_file(person_dir("AHMET YILMAZ") / "DOKÜMANLAR" / "BEYANNAME", "KDV_BEYANNAME.pdf", d(THIS_MONTH, 5), "AHMET YILMAZ")
    notes.append("AHMET YILMAZ/DOKÜMANLAR/BEYANNAME altındaki dosya gönderime dahil edilmemeli")
    return notes


def build_excel() -> list[str]:
    wb = Workbook()
    ws = wb.active
    ws.title = "Mükellefler"
    ws.append(["Firma Ünvanı", "Vergi No", "TC Kimlik No", "Telefon", "Mail Adresi"])
    for cell in ws[1]:
        cell.font = Font(bold=True)
    rows = [
        ["AHMET YILMAZ", "1234567890", tckn("123456789"), "0532 111 22 33", "ahmet.yilmaz@example.com"],
        ["Çelik İnşaat Ticaret Limited Şirketi", "2345678901", None, "0212 444 55 66", "muhasebe@celik.example.com; patron@celik.example.com"],
        ["AYŞE KAYA", None, tckn("234567891"), None, "ayse.kaya@example.com"],
        ["DEMİR GIDA ANONİM ŞİRKETİ", "3456789012", None, "05051234567", "info@demirgida.example.com"],
        ["MEHMET ÖZTÜRK", "4567890123", tckn("345678912"), None, None],
        ["YILDIZ TEKSTİL SAN. VE TİC. LTD. ŞTİ.", "5678901234", None, "+90 532 765 43 21", "yildiz@example.com"],
        ["KORKMAZ OTOMOTİV", 678901234, None, None, "korkmaz@example.com"],  # sayı olarak girilmiş, baştaki 0 silinmiş
        ["AKIN ELEKTRONİK", "7890123456", None, None, "akin@example.com"],
        ["SELİN ŞAHİN", None, tckn("456789123"), None, "selin@example.com"],
        ["HATALI VERGİ NO", "12345", None, None, "hatali@example.com"],
        ["HATALI MAİL", "8901234567", None, None, "bu-bir-mail-degil"],
        ["TEKRAR EDEN SATIR", "1234567890", None, None, "tekrar@example.com"],
    ]
    for r in rows:
        ws.append(r)
    for col, width in zip("ABCDE", (42, 14, 16, 14, 56)):
        ws.column_dimensions[col].width = width
    for (cell,) in ws.iter_rows(min_row=2, min_col=2, max_col=2):
        if isinstance(cell.value, str):
            cell.number_format = "@"
    wb.save(ROOT / "mukellefler_test.xlsx")
    return [
        "Excel: 9 satır eklenmeli, 3 satır hatalı olarak atlanmalı",
        "  - HATALI VERGİ NO (5 hane), HATALI MAİL, TEKRAR EDEN SATIR (AHMET YILMAZ ile aynı vergi no)",
        "  - KORKMAZ OTOMOTİV vergi no sayı olarak girilmiş -> 0678901234 olarak düzeltilmeli",
    ]


def main() -> None:
    if ROOT.exists():
        shutil.rmtree(ROOT)
    ZIRVEDATA.mkdir(parents=True)
    notes = build_folders() + build_excel()
    (ROOT / "SENARYOLAR.txt").write_text("\n".join(notes) + "\n", encoding="utf-8")
    print(f"Zirvedata klasörü : {ZIRVEDATA}")
    print(f"Excel dosyası     : {ROOT / 'mukellefler_test.xlsx'}")
    print(f"Tarama aralığı    : {THIS_MONTH:%d.%m.%Y} - {TODAY:%d.%m.%Y} (bu ay)\n")
    print("\n".join(notes))


if __name__ == "__main__":
    main()
