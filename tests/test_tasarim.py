"""Yeni site tasarımıyla gelen özellikler: süzgeçler, düzenleme paneli, üst menü bilgileri, geçmiş grupları."""
import io
import re
from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

from app import excel_io, jobs, main, mukellef_repo, preview, settings
from app.main import app
from app.mukellef_repo import MukellefInput
from tests.conftest import make_file
from tests.test_jobs import FakeSession

HX = {"HX-Request": "true"}


@pytest.fixture
def client():
    main.invalidate_header()
    with TestClient(app, base_url="http://127.0.0.1") as c:
        yield c


@pytest.fixture
def kayitlar():
    a = mukellef_repo.create(MukellefInput("ACAR GIDA", "1000000001", "", "0532 111 22 33", "a@x.com"))
    b = mukellef_repo.create(MukellefInput("BAŞARAN", "1000000002", "", "", "b@x.com"))
    c = mukellef_repo.create(MukellefInput("CEYLAN", "1000000003", "", "0533 000 00 00", ""))
    d = mukellef_repo.create(MukellefInput("DURU", "1000000004", "", "", "d@x.com"))
    mukellef_repo.set_active(d, False)
    return a, b, c, d


def test_filters_and_counts(kayitlar):
    assert mukellef_repo.filter_counts() == {"tumu": 3, "mail_yok": 1, "tel_yok": 1, "pasif": 1}
    names = lambda f: [r["firma_unvani"] for r in mukellef_repo.search("", filtre=f)[0]]
    assert names("mail_yok") == ["CEYLAN"]
    assert names("tel_yok") == ["BAŞARAN"]
    assert names("pasif") == ["DURU"]
    # Telefonla da aranır
    assert [r["firma_unvani"] for r in mukellef_repo.search("0533")[0]] == ["CEYLAN"]


def test_list_page_filter_and_htmx_partial(client, kayitlar):
    r = client.get("/mukellefler?filtre=mail_yok")
    assert "CEYLAN" in r.text and "ACAR GIDA" not in r.text
    assert re.search(r'value="mail_yok" checked', r.text)
    part = client.get("/mukellefler?filtre=pasif", headers={**HX, "HX-Target": "mukellef-list"})
    assert "<html" not in part.text and "DURU" in part.text
    # Eski adres (?pasif=true) pasifleri gösterir
    assert "DURU" in client.get("/mukellefler?pasif=true").text


def test_last_send_shown(client, kayitlar, zirvedata):
    settings.save(settings.Settings(zirvedata_path=str(zirvedata), send_delay_sec=0, sender_email="b@x.com"))
    make_file(zirvedata / "ACAR GIDA" / "DOKÜMANLAR" / "TAHAKKUK" / "kdv.pdf", datetime(2026, 10, 5))
    pv = preview.build(str(zirvedata), date(2026, 10, 1), date(2026, 10, 31))
    runner = jobs.JobRunner(FakeSession())
    runner.start(jobs.create_job(pv, {f.id for r in pv.rows for f in r.files}))
    runner.wait(10)
    son = mukellef_repo.last_sends([kayitlar[0], kayitlar[1]])
    assert set(son) == {kayitlar[0]} and son[kayitlar[0]]["kanallar"] == ["mail"]
    page = client.get("/mukellefler").text
    assert "Hiç gönderilmedi" in page and date.today().strftime("%d.%m.%Y") in page


def test_drawer_panel_save_and_errors(client, kayitlar):
    a = kayitlar[0]
    panel = client.get(f"/mukellefler/{a}/panel", headers=HX)
    assert 'class="drawer"' in panel.text and 'value="ACAR GIDA"' in panel.text and "Son gönderimler" in panel.text

    # Hatalı kayıt: panel hatalarla yeniden gelir, sayfa yönlenmez
    bad = client.post("/mukellefler/kaydet", data={"mid": a, "firma_unvani": "ACAR GIDA", "vergi_no": "12"}, headers=HX)
    assert "HX-Redirect" not in bad.headers and "10 haneli" in bad.text and 'class="drawer"' in bad.text

    ok = client.post(
        "/mukellefler/kaydet",
        data={"mid": a, "firma_unvani": "ACAR GIDA A.Ş.", "vergi_no": "1000000001", "mail": "yeni@x.com"},
        headers=HX,
    )
    assert ok.headers["HX-Redirect"].startswith("/mukellefler?q=ACAR")
    assert mukellef_repo.get(a)["mail"] == "yeni@x.com"

    new = client.get("/mukellefler/yeni/panel?firma=YENİ FİRMA", headers=HX)
    assert "Yeni mükellef" in new.text and 'value="YENİ FİRMA"' in new.text and "Pasifleştir" not in new.text

    off = client.post(f"/mukellefler/{a}/aktif", data={"aktif": "0"}, headers=HX)
    assert off.headers["HX-Redirect"] == "/mukellefler?filtre=pasif" and not mukellef_repo.get(a)["aktif"]
    # htmx olmadan eski davranış: forma yönlendirme
    assert client.post(f"/mukellefler/{a}/aktif", data={"aktif": "1"}, follow_redirects=False).status_code == 303


def test_full_page_new_form_prefilled(client):
    r = client.get("/mukellefler/yeni?firma=OZTURK HUKUK")
    assert 'value="OZTURK HUKUK"' in r.text


def test_header_unmatched_count_and_refresh(client, zirvedata):
    settings.save(settings.Settings(zirvedata_path=str(zirvedata), sender_email="buro@gmail.com"))
    make_file(zirvedata / "TANIMSIZ" / "DOKÜMANLAR" / "TAHAKKUK" / "x.pdf", datetime(2026, 10, 5))
    make_file(zirvedata / "BILINMEYEN" / "DOKÜMANLAR" / "TAHAKKUK" / "y.pdf", datetime(2026, 10, 5))
    main.invalidate_header()
    page = client.get("/").text
    assert '<span class="nav-count" aria-label="2 eşleşmeyen klasör">2</span>' in page
    assert "buro@gmail.com" in page and 'class="account warn"' in page

    mid = mukellef_repo.create(MukellefInput("TANIMSIZ", "1000000009"))
    # Mükellef panelden değil doğrudan eklendi: saklanan bilgi süresi dolana kadar aynı kalır
    assert 'aria-label="2 eşleşmeyen klasör"' in client.get("/").text
    client.post("/eslesme", data={"klasor": "BILINMEYEN", "mukellef_id": mid})
    assert "nav-count" not in client.get("/").text


def test_history_groups_and_status_filter(client, zirvedata):
    settings.save(settings.Settings(zirvedata_path=str(zirvedata), send_delay_sec=0, sender_email="b@x.com"))
    for name, vkn, mail in [("AHMET", "1000000001", "a@x.com"), ("AYŞE", "1000000002", "ayse@x.com")]:
        mukellef_repo.create(MukellefInput(name, vkn, "", "", mail))
        make_file(zirvedata / name / "DOKÜMANLAR" / "TAHAKKUK" / f"{vkn}.pdf", datetime(2026, 10, 5))
    pv = preview.build(str(zirvedata), date(2026, 10, 1), date(2026, 10, 31))
    runner = jobs.JobRunner(FakeSession(fail_for={"ayse@x.com"}))
    runner.start(jobs.create_job(pv, {f.id for r in pv.rows for f in r.files}))
    runner.wait(10)

    today = date.today().isoformat()
    r = client.get(f"/gecmis?baslangic=2000-01-01&bitis={today}").text
    assert "01.10.2026 – 31.10.2026 dönemi · 2 gönderim" in r and "1 hatalıyı tekrar dene" in r
    assert "Adresi düzelt" in r and "AHMET" in r
    only_err = client.get(f"/gecmis?baslangic=2000-01-01&bitis={today}&durum=hata").text
    assert "AYŞE" in only_err and "<b>AHMET</b>" not in only_err
    # Özet sayılar durum süzgecinden bağımsız
    assert re.search(r'<b class="c-ok">1</b><span>Gönderildi</span>', only_err)


def test_import_preview_shows_old_and_new(client, kayitlar):
    wb = Workbook()
    ws = wb.active
    ws.append(["Firma Ünvanı", "Vergi No", "TC Kimlik No", "Telefon", "Mail Adresi"])
    ws.append(["ACAR GIDA", "1000000001", "", "0532 999 88 77", ""])
    buf = io.BytesIO()
    wb.save(buf)
    pv = excel_io.build_preview(buf.getvalue())
    row = pv.rows[0]
    assert row.durum == "guncelle" and row.eski_yeni == {"Telefon": ("0532 111 22 33", "0532 999 88 77")}
    r = client.post("/ice-aktar/onizle", files={"dosya": ("l.xlsx", buf.getvalue())})
    assert "0532 111 22 33" in r.text and "0532 999 88 77" in r.text and "Onayla ve kaydet" in r.text


def test_sample_workbook_imports_cleanly(client):
    r = client.get("/ice-aktar/ornek")
    assert r.status_code == 200 and "ornek_mukellef_listesi.xlsx" in r.headers["content-disposition"]
    headers = [c.value for c in load_workbook(io.BytesIO(r.content)).active[1]]
    assert headers == [label for _, label in excel_io.COLUMNS]
    pv = excel_io.build_preview(r.content)
    assert [x.durum for x in pv.rows] == ["yeni", "yeni"]


def test_header_refresh_right_after_boot(monkeypatch, zirvedata):
    # Windows'ta time.monotonic() bilgisayarın açık kalma süresidir; açılıştan sonraki
    # ilk dakikalarda küçük olur. Yenileme isteği yine de saklanan bilgiyi geçersiz kılmalı.
    monkeypatch.setattr(main.time, "monotonic", lambda: 42.0)
    settings.save(settings.Settings(zirvedata_path=str(zirvedata)))
    make_file(zirvedata / "TANIMSIZ" / "DOKÜMANLAR" / "TAHAKKUK" / "x.pdf", datetime(2026, 10, 5))
    main.invalidate_header()
    assert main.header_info()["unmatched"] == 1
    mukellef_repo.create(MukellefInput("TANIMSIZ", "1000000009"))
    main.invalidate_header()
    assert main.header_info()["unmatched"] == 0
