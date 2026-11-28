import io
import json
import re
import sqlite3
import urllib.error
from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient

from app import db, jobs, mailer, mukellef_repo, preview, settings, whatsapp
from app.main import app
from app.mukellef_repo import MukellefInput
from tests.conftest import make_file
from tests.test_jobs import FakeSession


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("0532 123 45 67", "905321234567"),
        ("5321234567", "905321234567"),
        ("+90 (532) 123-45-67", "905321234567"),
        ("90 532 123 45 67", "905321234567"),
        ("0090 532 123 45 67", "905321234567"),
        ("0352 222 33 44", "903522223344"),
        ("+49 151 23456789", "4915123456789"),
        ("123", None),
        ("0532 123", None),
        ("", None),
    ],
)
def test_normalize_phone(raw, expected):
    assert whatsapp.normalize_phone(raw) == expected


def test_phones_of_dedups_and_skips_invalid():
    assert whatsapp.phones_of("0532 123 45 67; +90 532 123 45 67; 12; 0352 222 33 44") == [
        "905321234567",
        "903522223344",
    ]
    assert whatsapp.display_phone("905321234567") == "+90 532 123 45 67"


def test_template_params_are_cleaned():
    cfg = settings.Settings(wa_body_params=["firma", "bitis", "dosya_adi"])
    assert whatsapp.template_params(cfg, firma="A\nB\t  LTD", bitis="", dosya_adi="x.pdf") == ["A B LTD", "-", "x.pdf"]


def test_sample_pdf_is_pdf():
    pdf = whatsapp.sample_pdf()
    assert pdf.startswith(b"%PDF-1.4") and pdf.rstrip().endswith(b"%%EOF")


# --- HTTP katmanı ---


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass


@pytest.fixture
def wa_cfg(monkeypatch):
    cfg = settings.Settings(whatsapp_enabled=True, wa_phone_number_id="111222", wa_template_name="tahakkuk_bildirimi")
    monkeypatch.setattr(whatsapp, "get_token", lambda c: "TOKEN")
    return cfg


def _http_error(status: int, code: int, message: str = "hata"):
    body = json.dumps({"error": {"code": code, "message": message}}).encode()
    return urllib.error.HTTPError("https://graph.facebook.com", status, "err", {}, io.BytesIO(body))


def test_session_requests(wa_cfg, monkeypatch):
    calls = []

    def fake_urlopen(req, timeout, context):
        calls.append(req)
        if req.full_url.endswith("/media"):
            return FakeResponse(b'{"id": "MEDIA1"}')
        return FakeResponse(b'{"messages": [{"id": "wamid.1"}]}')

    monkeypatch.setattr(whatsapp.urllib.request, "urlopen", fake_urlopen)
    with whatsapp.WhatsAppSession(wa_cfg) as s:
        media_id = s.upload("kdv.pdf", b"%PDF-data", "application/pdf")
        msg_id = s.send_document("905321234567", media_id, "kdv.pdf", ["ACME", "01.10.2026", "31.10.2026"])
    assert (media_id, msg_id) == ("MEDIA1", "wamid.1")

    upload, send = calls
    assert upload.full_url == f"{whatsapp.GRAPH_URL}/111222/media"
    assert upload.get_header("Authorization") == "Bearer TOKEN"
    assert b'name="messaging_product"\r\n\r\nwhatsapp' in upload.data and b"%PDF-data" in upload.data

    payload = json.loads(send.data)
    assert payload["to"] == "905321234567"
    assert payload["template"]["name"] == "tahakkuk_bildirimi"
    assert payload["template"]["language"] == {"code": "tr"}
    header, body = payload["template"]["components"]
    assert header["parameters"][0]["document"] == {"id": "MEDIA1", "filename": "kdv.pdf"}
    assert [p["text"] for p in body["parameters"]] == ["ACME", "01.10.2026", "31.10.2026"]


@pytest.mark.parametrize(
    "status, code, fatal",
    [
        (401, 190, True),  # token geçersiz / süresi dolmuş
        (400, 132001, True),  # şablon yok
        (400, 132000, True),  # değişken sayısı uyuşmuyor
        (429, 130429, True),  # hız limiti
        (400, 131030, False),  # alıcı izinli listede değil (test numarası)
        (400, 100, False),  # geçersiz parametre (ör. numara)
    ],
)
def test_error_classification(wa_cfg, monkeypatch, status, code, fatal):
    def fake_urlopen(req, timeout, context):
        raise _http_error(status, code)

    monkeypatch.setattr(whatsapp.urllib.request, "urlopen", fake_urlopen)
    expected = mailer.FatalSendError if fatal else whatsapp.SendError
    with pytest.raises(expected, match=str(code)):
        whatsapp.WhatsAppSession(wa_cfg).send_document("905321234567", "M", "a.pdf", [])


def test_session_config_errors(monkeypatch):
    monkeypatch.setattr(whatsapp, "get_token", lambda c: None)
    with pytest.raises(whatsapp.WhatsAppConfigError, match="açık değil"):
        whatsapp.WhatsAppSession(settings.Settings())
    with pytest.raises(whatsapp.WhatsAppConfigError, match="token"):
        whatsapp.WhatsAppSession(settings.Settings(whatsapp_enabled=True, wa_phone_number_id="1"))


# --- Gönderim akışı ---


class FakeWa:
    def __init__(self, fail_numbers: set[str] = frozenset()):
        self.uploads: list[str] = []
        self.sent: list[tuple[str, str, list[str]]] = []
        self.fail_numbers = set(fail_numbers)
        self.opened = 0

    def __call__(self, cfg):
        self.opened += 1
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def upload(self, name, content, mime):
        self.uploads.append(name)
        return f"media-{name}"

    def send_document(self, to, media_id, name, params):
        if to in self.fail_numbers:
            raise whatsapp.SendError("[131026] Message undeliverable")
        self.sent.append((to, name, params))
        return "wamid"


@pytest.fixture
def wa_setup(zirvedata):
    settings.save(
        settings.Settings(
            zirvedata_path=str(zirvedata), sender_email="buro@gmail.com", send_delay_sec=0, whatsapp_enabled=True
        )
    )
    for name, vkn, tel in [
        ("AHMET YILMAZ", "1000000001", "0532 111 11 11; 0352 222 22 22"),
        ("AYŞE KAYA", "1000000002", "0533 333 33 33"),
        ("TELEFONSUZ", "1000000003", ""),
        ("HATALI NUMARA", "1000000004", "12345678"),
    ]:
        mukellef_repo.create(MukellefInput(name, vkn, "", tel, "m@x.com"))
        make_file(zirvedata / name / "DOKÜMANLAR" / "TAHAKKUK" / f"{vkn}_1.pdf", datetime(2026, 10, 10))
        make_file(zirvedata / name / "DOKÜMANLAR" / "TAHAKKUK" / f"{vkn}_2.pdf", datetime(2026, 10, 11))
    return zirvedata


def _preview(root, whatsapp_enabled=True):
    return preview.build(str(root), date(2026, 10, 1), date(2026, 10, 31), whatsapp_enabled=whatsapp_enabled)


def _ids(pv):
    return {f.id for row in pv.rows for f in row.files}


def _mids(pv, kanallar):
    """Tüm mükellefler için aynı kanal seçimi."""
    return {r.mukellef["id"]: set(kanallar) for r in pv.rows if r.mukellef}


def _rows(pv):
    return {r.mukellef["firma_unvani"]: r for r in pv.rows if r.mukellef}


def test_preview_channels_per_row(wa_setup):
    mukellef_repo.create(MukellefInput("SADECE TEL", "1000000005", "", "0544 555 55 55", ""))
    mukellef_repo.create(MukellefInput("HİÇBİRİ", "1000000006", "", "", ""))
    for name, vkn in [("SADECE TEL", "1000000005"), ("HİÇBİRİ", "1000000006")]:
        make_file(wa_setup / name / "DOKÜMANLAR" / "TAHAKKUK" / f"{vkn}.pdf", datetime(2026, 10, 10))
    rows = _rows(_preview(wa_setup))
    assert rows["AHMET YILMAZ"].available_kanallar == ["mail", "whatsapp"]
    assert rows["AHMET YILMAZ"].recipients_for("whatsapp") == ["905321111111", "903522222222"]
    # İlk gönderimde varsayılan: mail varsa mail, yoksa WhatsApp
    assert rows["AHMET YILMAZ"].default_kanallar == ["mail"]
    assert rows["SADECE TEL"].default_kanallar == ["whatsapp"]
    assert rows["TELEFONSUZ"].available_kanallar == ["mail"]
    assert rows["HATALI NUMARA"].missing_note("whatsapp") == "Telefon anlaşılamadı"
    assert rows["TELEFONSUZ"].missing_note("whatsapp") == "Telefon yok"
    assert (rows["HİÇBİRİ"].status, rows["HİÇBİRİ"].note) == ("alici_yok", "Mail adresi ve telefonu yok")

    # WhatsApp kapalıysa telefon dikkate alınmaz
    rows = _rows(_preview(wa_setup, whatsapp_enabled=False))
    assert rows["SADECE TEL"].status == "alici_yok" and rows["AHMET YILMAZ"].available_kanallar == ["mail"]


def test_mixed_channels_in_one_job(wa_setup):
    mail, wa = FakeSession(), FakeWa()
    runner = jobs.JobRunner(mail, wa)
    pv = _preview(wa_setup)
    rows = _rows(pv)
    secim = {
        rows["AHMET YILMAZ"].mukellef["id"]: {"whatsapp"},
        rows["AYŞE KAYA"].mukellef["id"]: {"mail", "whatsapp"},
        rows["TELEFONSUZ"].mukellef["id"]: {"mail", "whatsapp"},  # telefonu yok: sadece mail
    }
    job_id = jobs.create_job(pv, _ids(pv), secim)
    runner.start(job_id)
    runner.wait(10)

    st = jobs.status(job_id)
    assert (st.durum, st.toplam, st.gonderildi, st.kanallar) == ("tamamlandi", 4, 4, ["mail", "whatsapp"])
    assert sorted(m["To"] for m in mail.sent) == ["m@x.com", "m@x.com"]  # Ayşe + Telefonsuz
    # Ahmet: 2 dosya x 2 numara, Ayşe: 2 dosya x 1 numara; her dosya bir kez yüklenir
    assert len(wa.sent) == 6 and len(wa.uploads) == 4
    assert ("905321111111", "1000000001_1.pdf", ["AHMET YILMAZ"]) in wa.sent

    # Sonraki taramada varsayılan kanal, son kullanılan kanal olur
    rows = _rows(_preview(wa_setup))
    assert rows["AHMET YILMAZ"].default_kanallar == ["whatsapp"]
    assert rows["AYŞE KAYA"].default_kanallar == ["mail", "whatsapp"]
    assert all(rows[n].status == "gonderildi" for n in ("AHMET YILMAZ", "AYŞE KAYA", "TELEFONSUZ"))
    assert rows["HATALI NUMARA"].status == "hazir"
    f = rows["AHMET YILMAZ"].files[0]
    assert set(f.sent) == {"whatsapp"} and not rows["AHMET YILMAZ"].file_selected_by_default(f) is True


def test_file_not_resent_on_channel_it_already_went(wa_setup):
    mail, wa = FakeSession(), FakeWa()
    runner = jobs.JobRunner(mail, wa)
    pv = _preview(wa_setup)
    ahmet = _rows(pv)["AHMET YILMAZ"]
    runner.start(jobs.create_job(pv, {f.id for f in ahmet.files}, {ahmet.mukellef["id"]: {"mail"}}))
    runner.wait(10)
    assert len(mail.sent) == 1

    # Mail ile gitti; şimdi ikisi seçilirse sadece WhatsApp'tan gider
    mail.sent.clear()
    pv = _preview(wa_setup)
    ahmet = _rows(pv)["AHMET YILMAZ"]
    runner.start(jobs.create_job(pv, {f.id for f in ahmet.files}, {ahmet.mukellef["id"]: {"mail", "whatsapp"}}))
    runner.wait(10)
    assert mail.sent == [] and len(wa.sent) == 4

    # İki kanaldan da gitmiş dosya bilerek seçilirse ikisine de tekrar gider
    mail.sent.clear()
    wa.sent.clear()
    pv = _preview(wa_setup)
    ahmet = _rows(pv)["AHMET YILMAZ"]
    first = ahmet.files[0]
    runner.start(jobs.create_job(pv, {first.id}, {ahmet.mukellef["id"]: {"mail", "whatsapp"}}))
    runner.wait(10)
    assert len(mail.sent) == 1 and len(wa.sent) == 2


def test_whatsapp_failed_number_marks_error_and_retry(wa_setup):
    wa = FakeWa(fail_numbers={"903522222222"})
    runner = jobs.JobRunner(FakeSession(), wa)
    pv = _preview(wa_setup)
    job_id = jobs.create_job(pv, _ids(pv), _mids(pv, {"whatsapp"}))
    runner.start(job_id)
    runner.wait(10)
    st = jobs.status(job_id)
    assert (st.gonderildi, st.hata) == (1, 1)
    with db.connect() as conn:
        hata = conn.execute("SELECT hata FROM gonderim_kalem WHERE firma_unvani='AHMET YILMAZ'").fetchone()[0]
    assert "+90 352 222 22 22" in hata and "131026" in hata

    wa.fail_numbers.clear()
    wa.sent.clear()
    jobs.retry_failed(job_id)
    runner.start(job_id)
    runner.wait(10)
    assert jobs.status(job_id).hata == 0
    # Bir numaraya gitmeyen dosyalar tekrar denemede tüm numaralara yeniden gider
    assert len(wa.sent) == 4


def test_whatsapp_error_does_not_stop_mail(wa_setup, monkeypatch):
    cfg = settings.load()
    cfg.wa_phone_number_id = "111222"
    settings.save(cfg)
    monkeypatch.setattr(whatsapp, "get_token", lambda c: None)
    mail = FakeSession()
    runner = jobs.JobRunner(mail)  # gerçek WhatsAppSession: token yok
    pv = _preview(wa_setup)
    job_id = jobs.create_job(pv, _ids(pv), _mids(pv, {"mail", "whatsapp"}))
    runner.start(job_id)
    runner.wait(10)
    st = jobs.status(job_id)
    # 4 mükellefe mail gitti, WhatsApp kalemleri (Ahmet, Ayşe) bekliyor
    assert (st.durum, st.gonderildi, st.bekliyor) == ("durduruldu", 4, 2)
    assert st.mesaj.startswith("WhatsApp:") and "token" in st.mesaj
    assert len(mail.sent) == 4


def test_unsupported_file_type_skips(wa_setup):
    make_file(wa_setup / "AYŞE KAYA" / "DOKÜMANLAR" / "TAHAKKUK" / "resim.zip", datetime(2026, 10, 12))
    runner = jobs.JobRunner(FakeSession(), FakeWa())
    pv = _preview(wa_setup)
    job_id = jobs.create_job(pv, _ids(pv), _mids(pv, {"whatsapp"}))
    runner.start(job_id)
    runner.wait(10)
    with db.connect() as conn:
        hata = conn.execute("SELECT hata FROM gonderim_kalem WHERE firma_unvani='AYŞE KAYA'").fetchone()[0]
    assert "resim.zip" in hata


def test_migration_from_v2_marks_old_rows_as_mail(tmp_path, monkeypatch):
    monkeypatch.setenv("TAHAKKUK_DATA_DIR", str(tmp_path / "eski"))
    conn = sqlite3.connect(settings.db_path())
    conn.executescript(db.MIGRATIONS[0] + db.MIGRATIONS[1] + "PRAGMA user_version = 2;")
    conn.execute("INSERT INTO gonderim_isi (baslangic, bitis, durum) VALUES ('2026-01-01', '2026-01-31', 'tamamlandi')")
    conn.execute("INSERT INTO gonderim_kalem (is_id, firma_unvani, alicilar, dosyalar) VALUES (1, 'F', 'a@x.com', '[]')")
    conn.execute("INSERT INTO gonderilen_dosya (yol, boyut, mtime, kalem_id) VALUES ('/a.pdf', 1, 1.0, 1)")
    conn.commit()
    conn.close()

    db.init()
    with db.connect() as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == len(db.MIGRATIONS)
        assert c.execute("SELECT kanal FROM gonderim_kalem").fetchone()[0] == "mail"
        assert c.execute("SELECT kanal FROM gonderilen_dosya").fetchone()[0] == "mail"


# --- Web ---


@pytest.fixture
def client():
    with TestClient(app, base_url="http://127.0.0.1") as c:
        yield c


def test_settings_save_whatsapp(client, monkeypatch):
    saved = {}
    monkeypatch.setattr(whatsapp, "set_token", lambda cfg, t: saved.update({cfg.wa_phone_number_id: t}))
    monkeypatch.setattr(whatsapp, "has_token", lambda cfg: cfg.wa_phone_number_id in saved)
    form = {
        "subject_template": "k",
        "body_template": "g",
        "whatsapp_enabled": "1",
        "wa_phone_number_id": " 111 222 ",
        "wa_template_name": "tahakkuk_bildirimi",
        "wa_template_lang": "tr",
        "wa_template_body": "Sayın {firma}, {bitis} itibarıyla {firma} belgeleri {bilinmeyen} ektedir.",
        "wa_token": " EAAG abc ",
    }
    r = client.post("/ayarlar", data=form)
    cfg = settings.load()
    assert cfg.whatsapp_enabled and cfg.wa_phone_number_id == "111222"
    # Değişkenler metindeki etiketlerin sırasıyla; aynı alan iki kez geçerse iki değişken olur
    assert cfg.wa_body_params == ["firma", "bitis", "firma"]
    assert saved == {"111222": "EAAGabc"}
    assert 'id="test-wa-btn"' in r.text and "kayıtlı" in r.text

    # Kutucuk işaretlenmezse kapanır; anahtar alanı boşsa kayıtlı anahtar değişmez
    client.post("/ayarlar", data={**form, "whatsapp_enabled": "", "wa_token": ""})
    assert not settings.load().whatsapp_enabled and saved == {"111222": "EAAGabc"}


def test_scan_and_send_with_row_channels(client, wa_setup, monkeypatch):
    fake_mail, fake_wa = FakeSession(), FakeWa()
    monkeypatch.setattr(jobs, "runner", jobs.JobRunner(fake_mail, fake_wa))
    r = client.post("/tara", data={"baslangic": "2026-10-01", "bitis": "2026-10-31"})
    assert "+90 532 111 11 11" in r.text and "Telefon yok" in r.text and 'data-all-kanal="whatsapp"' in r.text
    pv = preview.store.latest()
    rows = _rows(pv)
    ahmet, ayse = rows["AHMET YILMAZ"].mukellef["id"], rows["AYŞE KAYA"].mukellef["id"]
    assert re.search(rf'value="{ahmet}:mail" data-kanal="mail"\s+checked', r.text)

    files = [f.id for n in ("AHMET YILMAZ", "AYŞE KAYA") for f in rows[n].files]
    r = client.post(
        "/gonder",
        data={"preview_id": pv.id, "dosya": files, "kanal": [f"{ahmet}:whatsapp", f"{ayse}:mail", "x:mail", f"{ayse}:fax"]},
    )
    assert r.status_code == 200
    jobs.runner.wait(10)
    assert [m["To"] for m in fake_mail.sent] == ["m@x.com"]
    assert {to for to, _, _ in fake_wa.sent} == {"905321111111", "903522222222"}

    # WhatsApp kapatılırsa telefonlar gösterilmez, WhatsApp seçimi kabul edilmez
    cfg = settings.load()
    cfg.whatsapp_enabled = False
    settings.save(cfg)
    r = client.post("/tara", data={"baslangic": "2026-10-01", "bitis": "2026-10-31"})
    assert 'class="kanal-cb"' not in r.text and "+90 532" not in r.text


def test_history_shows_channel(client, wa_setup):
    runner = jobs.JobRunner(FakeSession(), FakeWa())
    pv = _preview(wa_setup)
    runner.start(jobs.create_job(pv, _ids(pv), _mids(pv, {"whatsapp"})))
    runner.wait(10)
    today = date.today().isoformat()
    r = client.get(f"/gecmis?baslangic=2000-01-01&bitis={today}&kanal=whatsapp")
    assert "WhatsApp" in r.text and "+90 533 333 33 33" in r.text
    assert "AYŞE KAYA" not in client.get(f"/gecmis?baslangic=2000-01-01&bitis={today}&kanal=mail").text
    x = client.get(f"/gecmis/disa-aktar?baslangic=2000-01-01&bitis={today}&kanal=whatsapp")
    assert x.status_code == 200 and x.content[:2] == b"PK"


def test_settings_template_text_and_footer(client):
    form = {
        "subject_template": "k",
        "body_template": "g",
        "wa_template_body": "Sayın {firma},\r\n{baslangic} dönemi\r\n",
        "wa_template_footer": "  Örnek   Müşavirlik ",
    }
    r = client.post("/ayarlar", data=form)
    cfg = settings.load()
    assert cfg.wa_template_body == "Sayın {firma},\n{baslangic} dönemi"
    assert cfg.wa_body_params == ["firma", "baslangic"]
    assert cfg.wa_template_footer == "Örnek Müşavirlik"
    assert 'id="wa-body-editor"' in r.text and "Sayın {firma},\n{baslangic} dönemi</div>" in r.text
    assert 'data-wa-ph="dosya_adi"' in r.text and 'id="wa-meta-text"' in r.text
    # Tarih alanları eklenemez, ama kayıtlı metindeki tarih etiket olarak gösterilir ve gönderimde doldurulur
    assert 'data-wa-ph="baslangic"' not in r.text and 'data-wa-ph="bitis"' not in r.text
    assert re.search(r'const LABELS = \{[^}]*"baslangic": ', r.text)


def test_old_numbered_template_shown_with_labels(client):
    # Önceki sürümde metin {{1}} biçiminde ve değişkenler ayrı seçiliyordu
    settings.save(settings.Settings(wa_template_body="Sayın {{1}}, {{2}} dönemi", wa_body_params=["firma", "bitis"]))
    assert "Sayın {firma}, {bitis} dönemi</div>" in client.get("/ayarlar").text


def test_meta_body_conversion():
    assert whatsapp.meta_body("Sayın {firma},\n{baslangic} - {bitis}. {firma} {yok}") == (
        "Sayın {{1}},\n{{2}} - {{3}}. {{4}} {yok}",
        ["firma", "baslangic", "bitis", "firma"],
    )
    assert whatsapp.named_body("A {{1}} B {{ 2 }} C {{3}}", ["firma", "bitis"]) == "A {firma} B {bitis} C {{3}}"
    # Varsayılan metin, varsayılan değişken sırasıyla aynı
    assert whatsapp.meta_body(settings.DEFAULT_WA_BODY)[1] == settings.Settings().wa_body_params
