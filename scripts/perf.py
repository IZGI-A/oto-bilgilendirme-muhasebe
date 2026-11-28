"""Performans ölçümü: python -m scripts.perf

1000 kişi klasörü / 10.000 dosyalık sahte Zirvedata ağacında tarama ve önizleme,
5000 satırlık Excel'in içe aktarılması.
"""
import io
import os
import random
import tempfile
import time
from datetime import date, datetime
from pathlib import Path

from openpyxl import Workbook


def main() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="tahakkuk_perf_"))
    os.environ["TAHAKKUK_DATA_DIR"] = str(tmp / "data")

    from app import db, excel_io, preview

    db.init()
    root = tmp / "zirvedata"
    random.seed(1)
    names = [f"FİRMA {i:04d} TİC. LTD. ŞTİ." for i in range(1000)]
    for name in names:
        folder = root / name / "DOKÜMANLAR" / "TAHAKKUK"
        folder.mkdir(parents=True)
        for j in range(10):
            p = folder / f"tahakkuk_{j}.pdf"
            p.write_bytes(b"%PDF")
            ts = datetime(2026, random.randint(1, 12), random.randint(1, 28)).timestamp()
            os.utime(p, (ts, ts))

    wb = Workbook()
    ws = wb.active
    ws.append(["Firma Ünvanı", "Vergi No", "TC Kimlik No", "Telefon", "Mail Adresi"])
    for i in range(5000):
        unvan = names[i] if i < 1000 else f"DİĞER FİRMA {i}"
        ws.append([unvan, f"{1000000000 + i}", None, f"0532{i:07d}", f"firma{i}@ornek.com"])
    buf = io.BytesIO()
    wb.save(buf)

    t = time.perf_counter()
    pv = excel_io.build_preview(buf.getvalue())
    excel_io.apply_preview(pv)
    print(f"Excel içe aktarma (5000 satır): {time.perf_counter() - t:.2f} sn")

    for label in ("ilk tarama", "ikinci tarama"):
        t = time.perf_counter()
        pv = preview.build(str(root), date(2026, 10, 1), date(2026, 10, 31))
        files = sum(len(r.files) for r in pv.rows)
        print(
            f"Tarama + önizleme, {label} (1000 klasör / 10.000 dosya): {time.perf_counter() - t:.2f} sn "
            f"-> {len(pv.rows)} mükellef, {files} dosya, eşleşmeyen {pv.count('eslesmedi')}"
        )


if __name__ == "__main__":
    main()
