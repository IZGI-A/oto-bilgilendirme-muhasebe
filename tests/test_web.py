"""Sayfaların açıldığını ve ana akışın çalıştığını doğrulayan duman testleri."""
import re
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app import mailer, mukellef_repo, settings
from app.main import APP_ID, PING_PATH, app, app_url
from app.mukellef_repo import MukellefInput
from tests.conftest import make_file


@pytest.fixture
def client():
    # Uygulama sadece yerel adlarla gelen istekleri kabul eder
    with TestClient(app, base_url="http://127.0.0.1") as c:
        yield c


def test_pages_render(client, zirvedata):
    settings.save(settings.Settings(zirvedata_path=str(zirvedata)))
    for url in ["/", "/mukellefler", "/mukellefler/yeni", "/ice-aktar", "/eslesmeyenler", "/gecmis", "/ayarlar"]:
        r = client.get(url)
        assert r.status_code == 200, url


def test_create_and_scan_flow(client, zirvedata):
    settings.save(settings.Settings(zirvedata_path=str(zirvedata), sender_email="b@hotmail.com"))
    r = client.post(
        "/mukellefler/kaydet",
        data={"firma_unvani": "AHMET YILMAZ", "vergi_no": "1000000001", "mail": "a@x.com"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    r = client.post("/mukellefler/kaydet", data={"firma_unvani": "", "vergi_no": "12"})
    assert "Firma ünvanı boş olamaz" in r.text

    make_file(zirvedata / "Ahmet Yılmaz" / "DOKÜMANLAR" / "TAHAKKUK" / "t.pdf", datetime(2026, 10, 5))
    make_file(zirvedata / "TANIMSIZ" / "DOKÜMANLAR" / "TAHAKKUK" / "u.pdf", datetime(2026, 10, 5))
    r = client.post("/tara", data={"baslangic": "2026-10-01", "bitis": "2026-10-31"})
    assert "AHMET YILMAZ" in r.text and "t.pdf" in r.text and "Eşleşmedi" in r.text
    assert re.search(r'name="preview_id" value="[0-9a-f]+"', r.text)

    r = client.get("/eslesmeyenler")
    assert "TANIMSIZ" in r.text
    mid = mukellef_repo.search("AHMET")[0][0]["id"]
    client.post("/eslesme", data={"klasor": "TANIMSIZ", "mukellef_id": mid})
    assert "TANIMSIZ" not in client.get("/eslesmeyenler").text.split("Elle yapılmış")[0]


def test_settings_tahakkuk_paths(client):
    form = {"subject_template": "k", "body_template": "g", "tahakkuk_paths": "DOKÜMANLAR\\TAHAKKUK\r\n\r\n DOKÜMANLAR/E_BİLDİRGE/TAHAKKUK/ "}
    assert client.post("/ayarlar", data=form).status_code == 200
    assert settings.load().tahakkuk_paths == ["DOKÜMANLAR/TAHAKKUK", "DOKÜMANLAR/E_BİLDİRGE/TAHAKKUK"]
    client.post("/ayarlar", data={**form, "tahakkuk_paths": "  "})
    assert len(settings.load().tahakkuk_paths) == 2  # boş bırakılırsa varsayılana döner


def test_settings_gmail_saves_app_password(client, monkeypatch):
    saved = {}
    monkeypatch.setattr(mailer, "set_smtp_password", lambda cfg, pw: saved.update({cfg.sender_email: pw}))
    monkeypatch.setattr(mailer, "has_smtp_password", lambda cfg: cfg.sender_email in saved)
    form = {
        "subject_template": "k",
        "body_template": "g",
        "mail_mode": "gmail",
        "sender_email": "sirket@gmail.com",
        "gmail_password": "abcd efgh ijkl mnop",
        "smtp_password": "kullanilmamali",
    }
    r = client.post("/ayarlar", data=form)
    assert saved == {"sirket@gmail.com": "abcdefghijklmnop"}
    assert "kayıtlı" in r.text and settings.load().mail_mode == "gmail"

    # Şifre alanı boş bırakılırsa kayıtlı şifre değişmez
    client.post("/ayarlar", data={**form, "gmail_password": ""})
    assert saved == {"sirket@gmail.com": "abcdefghijklmnop"}

    session = mailer.MailSession(settings.load())
    assert (session.host, session.port, session.security) == ("smtp.gmail.com", 587, "starttls")


def test_export_download(client):
    mukellef_repo.create(MukellefInput("FİRMA", "0000000001"))
    r = client.get("/mukellefler-disa-aktar")
    assert r.status_code == 200 and r.content[:2] == b"PK"


def test_ping_and_url(client):
    assert client.get(PING_PATH).text == APP_ID
    assert app_url(80) == "http://musavirpostasi.localhost/"
    assert app_url(8765) == "http://musavirpostasi.localhost:8765/"


def test_scan_kept_after_navigation_and_file_view(client, zirvedata):
    settings.save(settings.Settings(zirvedata_path=str(zirvedata)))
    mukellef_repo.create(MukellefInput("AHMET YILMAZ", "1000000001", "", "", "a@x.com"))
    f = make_file(zirvedata / "AHMET YILMAZ" / "DOKÜMANLAR" / "TAHAKKUK" / "kdv.pdf", datetime(2026, 10, 5))
    make_file(zirvedata / "AHMET YILMAZ" / "DOKÜMANLAR" / "TAHAKKUK" / "sayfa.html", datetime(2026, 10, 5))
    r = client.post("/tara", data={"baslangic": "2026-10-01", "bitis": "2026-10-31"})
    # Boyut, tarih ve yol kapalı ayrıntı bölümünde
    assert re.search(r'<dl class="fdetail" id="fd-\d+" hidden>', r.text) and str(f) in r.text
    links = dict((name, url) for url, name in re.findall(r'href="(/dosya/[0-9a-f]+/\d+)"[^>]*>([^<]+)</a>', r.text))
    assert set(links) == {"kdv.pdf", "sayfa.html"}

    page = client.get("/")
    assert "kdv.pdf" in page.text and 'value="2026-10-01"' in page.text and 'value="2026-10-31"' in page.text

    pdf = client.get(links["kdv.pdf"])
    assert pdf.status_code == 200 and pdf.content == f.read_bytes()
    assert pdf.headers["content-type"] == "application/pdf"
    assert pdf.headers["content-disposition"].startswith("inline")
    # HTML dosyası uygulamanın adresinde çalıştırılmaz, indirilir
    page_file = client.get(links["sayfa.html"])
    assert page_file.headers["content-disposition"].startswith("attachment")
    assert page_file.headers["content-type"] == "application/octet-stream"
    assert client.get("/dosya/yok/1").status_code == 404
    assert client.get(links["kdv.pdf"].rsplit("/", 1)[0] + "/999").status_code == 404


def test_settings_html_body_is_sanitized(client):
    form = {"subject_template": "k", "body_template": "<b>{firma}</b><script>x()</script>", "body_format": "html"}
    client.post("/ayarlar", data=form)
    cfg = settings.load()
    assert cfg.body_is_html and cfg.body_template == "<b>{firma}</b>"
    assert "<b>{firma}</b>" in client.get("/ayarlar").text
