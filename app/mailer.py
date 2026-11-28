"""Mail oluşturma ve SMTP gönderimi (Hotmail OAuth veya kullanıcı adı + şifre)."""
from __future__ import annotations

import html
import logging
import mimetypes
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from pathlib import Path

import certifi
import keyring

from . import oauth, richtext
from .settings import Settings

log = logging.getLogger(__name__)

HOTMAIL_HOST = "smtp-mail.outlook.com"
HOTMAIL_PORT = 587
GMAIL_HOST = "smtp.gmail.com"
GMAIL_PORT = 587
# Eski program adı; kayıtlı şifreler kaybolmasın diye değiştirilmez
KEYRING_SERVICE = "TahakkukMail"
# base64 kodlaması ekleri yaklaşık %37 büyütür
BASE64_OVERHEAD = 1.37


def ssl_context() -> ssl.SSLContext:
    """Sistem sertifikaları + certifi.

    python.org'un macOS kurulumunda sistem deposu boş gelir (CERTIFICATE_VERIFY_FAILED);
    sistem deposu da korunur ki Windows'ta antivirüs / şirket ağı sertifikaları tanınmaya devam etsin.
    """
    ctx = ssl.create_default_context()
    ctx.load_verify_locations(certifi.where())
    return ctx


class MailConfigError(Exception):
    pass


class FatalSendError(Exception):
    """Gönderimin tamamen durması gereken hatalar (giriş hatası, günlük limit)."""


SECURE_MODES = ("starttls", "ssl")


def endpoint(cfg: Settings) -> tuple[str, int, str]:
    """(sunucu, port, güvenlik) — Gmail ve Hotmail için sabit, diğerleri ayarlardan."""
    if cfg.mail_mode == "hotmail":
        return HOTMAIL_HOST, HOTMAIL_PORT, "starttls"
    if cfg.mail_mode == "gmail":
        return GMAIL_HOST, GMAIL_PORT, "starttls"
    return cfg.smtp_host.strip().lower(), int(cfg.smtp_port), cfg.smtp_security


def _keyring_user(cfg: Settings) -> str:
    # Şifre sunucuya bağlı saklanır: ayarlarda sunucu değiştirilirse kayıtlı şifre
    # başka bir sunucuya gönderilmez, yeniden girilmesi gerekir.
    host, port, _ = endpoint(cfg)
    return f"{cfg.sender_email}|{host}:{port}"


def set_smtp_password(cfg: Settings, password: str) -> None:
    # Bilgisayarın şifreli kasası: Windows Kimlik Bilgisi Yöneticisi / macOS Anahtar Zinciri
    keyring.set_password(KEYRING_SERVICE, _keyring_user(cfg), password)


def get_smtp_password(cfg: Settings) -> str | None:
    if not cfg.sender_email:
        return None
    password = keyring.get_password(KEYRING_SERVICE, _keyring_user(cfg))
    if password is None and cfg.mail_mode == "gmail":
        # 0.1.2 ve öncesi şifreyi sadece mail adresiyle saklıyordu. Sunucusu sabit olan
        # Gmail için yeni anahtara taşınır; diğer modlarda eski kayıt kullanılmaz.
        password = keyring.get_password(KEYRING_SERVICE, cfg.sender_email)
        if password is not None:
            set_smtp_password(cfg, password)
            try:
                keyring.delete_password(KEYRING_SERVICE, cfg.sender_email)
            except Exception:
                pass
    return password


def has_smtp_password(cfg: Settings) -> bool:
    try:
        return get_smtp_password(cfg) is not None
    except Exception:
        return False


def split_attachments(paths_sizes: list[tuple[str, int]], max_bytes: int) -> list[list[str]]:
    """Ekleri, kodlanmış toplam boyutu max_bytes'ı aşmayacak gruplara böler (sıra korunur).

    Tek başına sınırı aşan dosya için ValueError fırlatır.
    """
    groups: list[list[str]] = []
    current: list[str] = []
    current_size = 0
    for path, size in paths_sizes:
        encoded = int(size * BASE64_OVERHEAD)
        if encoded > max_bytes:
            raise ValueError(f"{Path(path).name} mail ile gönderilemeyecek kadar büyük")
        if current and current_size + encoded > max_bytes:
            groups.append(current)
            current, current_size = [], 0
        current.append(path)
        current_size += encoded
    if current:
        groups.append(current)
    return groups


def render(template: str, **values: str) -> str:
    out = template
    for key, value in values.items():
        out = out.replace("{" + key + "}", value)
    return out


def build_message(
    sender: str,
    sender_name: str,
    recipients: list[str],
    subject: str,
    body: str,
    attachments: list[str],
    html_body: str | None = None,
) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = formataddr((sender_name, sender)) if sender_name else sender
    msg["To"] = ", ".join(recipients)
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain=sender.split("@")[-1] if "@" in sender else None)
    msg.set_content(body)
    if html_body is not None:
        # Düz metin de eklenir: HTML göstermeyen mail programları onu kullanır
        msg.add_alternative(
            f'<!doctype html><html><body style="font-family:Arial,sans-serif;font-size:14px">{html_body}</body></html>',
            subtype="html",
        )
    for path in attachments:
        ctype, _ = mimetypes.guess_type(path)
        maintype, subtype = (ctype or "application/octet-stream").split("/", 1)
        with open(path, "rb") as fh:
            msg.add_attachment(fh.read(), maintype=maintype, subtype=subtype, filename=Path(path).name)
    return msg


def render_body(cfg: Settings, firma: str, file_names: list[str], **period: str) -> tuple[str, str | None]:
    """Mail içeriği: (düz metin, HTML). Şablon düz metinse HTML None döner."""
    if not cfg.body_is_html:
        text = render(cfg.body_template, firma=firma, dosya_listesi="\n".join(f"- {n}" for n in file_names), **period)
        return text, None
    esc = {k: html.escape(v) for k, v in period.items()}
    body = render(
        richtext.sanitize(cfg.body_template),
        firma=html.escape(firma),
        dosya_listesi="<br>".join(f"- {html.escape(n)}" for n in file_names),
        **esc,
    )
    return richtext.html_to_text(body), body


class MailSession:
    """Tüm gönderim boyunca tek SMTP bağlantısı kullanır; kopan bağlantıyı yeniler."""

    def __init__(self, cfg: Settings):
        self.cfg = cfg
        self._smtp: smtplib.SMTP | None = None
        if not cfg.sender_email:
            raise MailConfigError("Gönderen mail adresi ayarlanmamış.")
        if cfg.mail_mode == "smtp" and not cfg.smtp_host.strip():
            raise MailConfigError("SMTP sunucusu ayarlanmamış.")
        self.host, self.port, self.security = endpoint(cfg)
        if self.security not in SECURE_MODES:
            # Şifre şifresiz bağlantıda düz metin gider
            raise MailConfigError("Güvenli olmayan bağlantı desteklenmiyor. Ayarlardan STARTTLS veya SSL seçin.")

    def __enter__(self) -> "MailSession":
        self.connect()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def connect(self) -> None:
        self.close()
        try:
            if self.security == "ssl":
                smtp: smtplib.SMTP = smtplib.SMTP_SSL(
                    self.host, self.port, timeout=60, context=ssl_context()
                )
            else:
                smtp = smtplib.SMTP(self.host, self.port, timeout=60)
                smtp.ehlo()
                smtp.starttls(context=ssl_context())
                smtp.ehlo()
            self._login(smtp)
        except smtplib.SMTPAuthenticationError as exc:
            raise FatalSendError(f"Mail sunucusu girişi reddetti: {_smtp_text(exc)}") from exc
        except oauth.OAuthError as exc:
            raise FatalSendError(str(exc)) from exc
        self._smtp = smtp

    def _login(self, smtp: smtplib.SMTP) -> None:
        user = self.cfg.sender_email
        if self.cfg.mail_mode == "hotmail":
            token = oauth.get_access_token(self.cfg.azure_client_id, user)

            def xoauth2(challenge=None):
                # Hata durumunda sunucu 334 ile JSON döner; boş yanıtla akış kapatılır
                return f"user={user}\x01auth=Bearer {token}\x01\x01" if challenge is None else ""

            smtp.auth("XOAUTH2", xoauth2)
        else:
            password = get_smtp_password(self.cfg)
            if password is None:
                what = "Gmail uygulama şifresi" if self.cfg.mail_mode == "gmail" else "SMTP şifresi"
                raise FatalSendError(f"{what} kayıtlı değil. Ayarlar sayfasından girin.")
            smtp.login(user, password)

    def send(self, msg: EmailMessage) -> None:
        for attempt in (1, 2):
            if self._smtp is None:
                self.connect()
            try:
                self._smtp.send_message(msg)
                return
            except (smtplib.SMTPServerDisconnected, ConnectionError, TimeoutError, ssl.SSLError):
                log.warning("SMTP bağlantısı koptu, yeniden bağlanılıyor (deneme %s)", attempt)
                self._smtp = None
                if attempt == 2:
                    raise
            except smtplib.SMTPSenderRefused as exc:
                raise FatalSendError(f"Gönderen reddedildi: {_smtp_text(exc)}") from exc
            except smtplib.SMTPDataError as exc:
                text = _smtp_text(exc)
                # 5.7.x / 4.x: limit, spam koruması veya hesap kısıtlaması -> tüm işi durdur
                if exc.smtp_code in (421, 450, 451, 452, 550, 554) and _looks_like_limit(text):
                    raise FatalSendError(f"Mail sunucusu gönderimi durdurdu: {text}") from exc
                raise

    def close(self) -> None:
        if self._smtp is not None:
            try:
                self._smtp.quit()
            except Exception:
                pass
            self._smtp = None


def _smtp_text(exc: Exception) -> str:
    raw = getattr(exc, "smtp_error", b"")
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
    code = getattr(exc, "smtp_code", "")
    return f"{code} {text}".strip() or str(exc)


def _looks_like_limit(text: str) -> bool:
    lower = text.lower()
    return any(k in lower for k in ("limit", "exceeded", "quota", "too many", "5.7.", "spam", "blocked", "suspend"))
