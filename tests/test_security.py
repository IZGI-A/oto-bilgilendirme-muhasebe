"""Güvenlik incelemesindeki açıkların kapalı kaldığını doğrular."""
import pytest
from fastapi.testclient import TestClient

from app import mailer, settings
from app.main import app


@pytest.fixture
def fake_keyring(monkeypatch):
    store: dict[tuple[str, str], str] = {}
    monkeypatch.setattr(mailer.keyring, "get_password", lambda svc, user: store.get((svc, user)))
    monkeypatch.setattr(mailer.keyring, "set_password", lambda svc, user, pw: store.__setitem__((svc, user), pw))
    monkeypatch.setattr(mailer.keyring, "delete_password", lambda svc, user: store.pop((svc, user)))
    return store


@pytest.fixture
def client():
    with TestClient(app, base_url="http://127.0.0.1") as c:
        yield c


SETTINGS_FORM = {
    "mail_mode": "smtp",
    "sender_email": "buro@gmail.com",
    "smtp_host": "smtp.evil.example",
    "smtp_port": "25",
    "smtp_security": "none",
    "subject_template": "x",
    "body_template": "x",
}


# --- DNS rebinding: yabancı Host başlığı ---

@pytest.mark.parametrize("host", ["rebind.evil.example", "evil.example:80", "127.0.0.1.evil.example"])
def test_foreign_host_rejected(client, host):
    r = client.get("/mukellefler-disa-aktar", headers={"host": host})
    assert r.status_code == 400


@pytest.mark.parametrize(
    "host",
    [
        "127.0.0.1",
        "127.0.0.1:8765",
        "localhost",
        "musavirpostasi.localhost",
        "MusavirPostasi.localhost:8765",
        # Eski ad: yer imleri çalışmaya devam eder
        "tahakkukmail.localhost",
        "TahakkukMail.localhost:80",
    ],
)
def test_local_hosts_allowed(client, host):
    assert client.get("/_tahakkukmail", headers={"host": host}).status_code == 200


# --- CSRF: başka siteden gelen POST ---

@pytest.mark.parametrize(
    "headers",
    [
        {"origin": "http://evil.example"},
        {"origin": "null"},
        {"origin": "http://localhost:3000"},  # aynı bilgisayardaki başka bir yerel site
        {"origin": "http://127.0.0.1.evil.example"},
        {"sec-fetch-site": "cross-site"},
        {"sec-fetch-site": "same-site"},
    ],
)
def test_cross_site_post_rejected(client, headers):
    before = settings.load()
    r = client.post("/ayarlar", data=SETTINGS_FORM, headers=headers)
    assert r.status_code == 403
    assert settings.load() == before
    assert client.post("/ayarlar/test-mail", data={"alici": "a@evil.example"}, headers=headers).status_code == 403


def test_same_origin_post_allowed(client):
    form = {**SETTINGS_FORM, "smtp_security": "starttls"}
    headers = {"origin": "http://127.0.0.1", "sec-fetch-site": "same-origin"}
    assert client.post("/ayarlar", data=form, headers=headers).status_code == 200
    assert settings.load().smtp_host == "smtp.evil.example"


# --- Şifre sızdırma: sunucu değişince kayıtlı şifre kullanılmaz ---

def test_password_bound_to_server(fake_keyring):
    gmail = settings.Settings(mail_mode="gmail", sender_email="buro@gmail.com")
    mailer.set_smtp_password(gmail, "uygulamasifresi")
    assert mailer.get_smtp_password(gmail) == "uygulamasifresi"

    evil = settings.Settings(mail_mode="smtp", sender_email="buro@gmail.com", smtp_host="smtp.evil.example", smtp_port=587)
    assert mailer.get_smtp_password(evil) is None
    # Aynı sunucunun farklı portu da ayrı kayıt
    other_port = settings.Settings(mail_mode="smtp", sender_email="buro@gmail.com", smtp_host="smtp.gmail.com", smtp_port=465)
    assert mailer.get_smtp_password(other_port) is None


def test_legacy_password_migrates_only_for_gmail(fake_keyring):
    fake_keyring[(mailer.KEYRING_SERVICE, "buro@gmail.com")] = "eskisifre"
    evil = settings.Settings(mail_mode="smtp", sender_email="buro@gmail.com", smtp_host="smtp.evil.example")
    assert mailer.get_smtp_password(evil) is None

    gmail = settings.Settings(mail_mode="gmail", sender_email="buro@gmail.com")
    assert mailer.get_smtp_password(gmail) == "eskisifre"
    assert (mailer.KEYRING_SERVICE, "buro@gmail.com") not in fake_keyring  # eski anahtar taşındı


def test_plaintext_smtp_refused():
    cfg = settings.Settings(mail_mode="smtp", sender_email="b@x.com", smtp_host="smtp.x.com", smtp_security="none")
    with pytest.raises(mailer.MailConfigError):
        mailer.MailSession(cfg)


def test_settings_do_not_accept_plaintext(client):
    client.post("/ayarlar", data=SETTINGS_FORM)
    assert settings.load().smtp_security == "starttls"


# --- XSS: test maili yanıtı ---

class _NoopSession:
    def __init__(self, cfg):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def send(self, msg):
        pass


def test_test_mail_rejects_display_name_payload(client, monkeypatch):
    monkeypatch.setattr(mailer, "MailSession", _NoopSession)
    settings.save(settings.Settings(sender_email="buro@gmail.com"))
    payload = '"<img src=x onerror=alert(1)>" <drop@evil.example>'
    r = client.post("/ayarlar/test-mail", data={"alici": payload})
    assert "<img" not in r.text
    assert "geçerli tek bir mail adresi" in r.text


def test_test_mail_success_is_escaped(client, monkeypatch):
    monkeypatch.setattr(mailer, "MailSession", _NoopSession)
    settings.save(settings.Settings(sender_email="buro@gmail.com"))
    r = client.post("/ayarlar/test-mail", data={"alici": "a@b.com"})
    assert "Test maili a@b.com adresine gönderildi" in r.text
