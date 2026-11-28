"""WhatsApp Business Cloud API (Meta) ile belge gönderimi.

Mükellefe ilk mesajı işletme attığı için serbest metin gönderilemez; Meta'nın onayladığı,
başlığı "Belge" olan bir şablon kullanılır. Her mesajda tek belge gider.
"""
from __future__ import annotations

import json
import logging
import re
import ssl
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import keyring

from . import mailer
from .mailer import FatalSendError, MailConfigError
from .mukellef_repo import digits_only, split_phones
from .settings import Settings

log = logging.getLogger(__name__)

GRAPH_URL = "https://graph.facebook.com/v23.0"
KEYRING_SERVICE = mailer.KEYRING_SERVICE
# Meta'nın belge sınırı
MAX_DOCUMENT_BYTES = 100 * 1024 * 1024
# WhatsApp'ın belge olarak kabul ettiği türler
DOCUMENT_TYPES = {
    ".pdf": "application/pdf",
    ".txt": "text/plain",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xls": "application/vnd.ms-excel",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".ppt": "application/vnd.ms-powerpoint",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}
# Şablon değişkenlerine ({{1}}, {{2}}, ...) sırayla yazılabilecek alanlar. Tarih alanları
# ayarlar sayfasından eklenemez (mail şablonundaki gibi); eski şablonlarda varsa çalışmaya devam eder.
PARAM_FIELDS = {
    "firma": "Firma adı",
    "baslangic": "Başlangıç tarihi",
    "bitis": "Bitiş tarihi",
    "dosya_adi": "Dosya adı",
}

# Tüm gönderimi durduran Meta hata kodları: geçersiz/süresi dolmuş token, yetki, hız limiti,
# şablon bulunamadı / değişken sayısı uyuşmuyor, numara kayıtlı değil, hesap kısıtlı, ödeme sorunu.
# Diğer kodlar (ör. geçersiz alıcı numarası) sadece o mükellefi etkiler.
_FATAL_CODES = {
    0, 3, 4, 10, 190, 368, 80007, 130429, 130472, 131031, 131042, 131048,
    132000, 132001, 132005, 132007, 132012, 132015, 132016, 133010,
}


class WhatsAppConfigError(MailConfigError):
    pass


class SendError(Exception):
    """Sadece o mesajı etkileyen hata (ör. geçersiz numara)."""


def normalize_phone(raw: str) -> str | None:
    """WhatsApp'ın beklediği uluslararası biçim, başında + olmadan: 0532 123 45 67 -> 905321234567.

    Ülke kodu yazılmamışsa Türkiye kabul edilir. Anlaşılamayan numara için None.
    """
    text = (raw or "").strip()
    d = digits_only(text)
    if text.startswith("00"):
        d, text = d[2:], "+" + d[2:]
    if text.startswith("+"):
        return d if 8 <= len(d) <= 15 else None
    if len(d) == 11 and d[0] == "0":
        return "90" + d[1:]
    if len(d) == 10 and d[0] != "0":
        return "90" + d
    if len(d) == 12 and d.startswith("90"):
        return d
    return None


def phones_of(telefon: str) -> list[str]:
    """Mükellefin telefon alanındaki geçerli numaralar (tekrarlar çıkarılır, sıra korunur)."""
    out: list[str] = []
    for p in split_phones(telefon):
        n = normalize_phone(p)
        if n and n not in out:
            out.append(n)
    return out


def display_phone(number: str) -> str:
    if len(number) == 12 and number.startswith("90"):
        return f"+90 {number[2:5]} {number[5:8]} {number[8:10]} {number[10:]}"
    return "+" + number


def document_type(name: str) -> str | None:
    return DOCUMENT_TYPES.get(Path(name).suffix.lower())


INSERTABLE_FIELDS = {k: PARAM_FIELDS[k] for k in ("firma", "dosya_adi")}

_NAMED_VAR = re.compile(r"\{(" + "|".join(PARAM_FIELDS) + r")\}")
_NUMBERED_VAR = re.compile(r"\{\{\s*(\d+)\s*\}\}")


def meta_body(body: str) -> tuple[str, list[str]]:
    """Etiketli şablon metni -> (Meta'ya girilecek numaralı metin, değişkenlere yazılacak alanlar).

    "Sayın {firma}, {bitis}" -> ("Sayın {{1}}, {{2}}", ["firma", "bitis"]). Aynı alan iki kez
    geçerse iki ayrı değişken olur; Meta'da her numara bir kez kullanılır.
    """
    params: list[str] = []

    def number(m: re.Match) -> str:
        params.append(m.group(1))
        return "{{%d}}" % len(params)

    return _NAMED_VAR.sub(number, body), params


def named_body(body: str, params: list[str]) -> str:
    """Numaralı ({{1}}) eski şablon metnini etiketli biçime çevirir; eşleşmeyen numara olduğu gibi kalır."""

    def name(m: re.Match) -> str:
        i = int(m.group(1)) - 1
        return "{" + params[i] + "}" if 0 <= i < len(params) and params[i] in PARAM_FIELDS else m.group(0)

    return _NUMBERED_VAR.sub(name, body)


def _param_text(value: str) -> str:
    # Meta şablon değişkenlerinde satır sonu, sekme ve 4'ten fazla art arda boşluk kabul etmez
    text = " ".join(str(value).split())
    return text or "-"


def template_params(cfg: Settings, **values: str) -> list[str]:
    return [_param_text(values.get(key, "")) for key in cfg.wa_body_params]


def _token_user(cfg: Settings) -> str:
    return f"whatsapp|{cfg.wa_phone_number_id}"


def set_token(cfg: Settings, token: str) -> None:
    keyring.set_password(KEYRING_SERVICE, _token_user(cfg), token)


def get_token(cfg: Settings) -> str | None:
    if not cfg.wa_phone_number_id:
        return None
    return keyring.get_password(KEYRING_SERVICE, _token_user(cfg))


def has_token(cfg: Settings) -> bool:
    try:
        return get_token(cfg) is not None
    except Exception:
        return False


def _error_info(body: bytes) -> tuple[int | None, str]:
    try:
        err = json.loads(body.decode("utf-8", "replace")).get("error") or {}
    except (ValueError, AttributeError):
        return None, body.decode("utf-8", "replace")[:300]
    code = err.get("code")
    details = (err.get("error_data") or {}).get("details") or ""
    message = err.get("message") or "Bilinmeyen hata"
    if details and details not in message:
        message = f"{message} ({details})"
    return code, f"[{code}] {message}" if code is not None else message


class WhatsAppSession:
    """MailSession ile aynı arayüz: with bloğu içinde mesaj gönderir."""

    def __init__(self, cfg: Settings):
        self.cfg = cfg
        if not cfg.whatsapp_enabled:
            raise WhatsAppConfigError("WhatsApp gönderimi Ayarlar sayfasında açık değil.")
        if not cfg.wa_phone_number_id.strip():
            raise WhatsAppConfigError("WhatsApp telefon numarası kimliği (Phone Number ID) ayarlanmamış.")
        if not cfg.wa_template_name.strip():
            raise WhatsAppConfigError("WhatsApp şablon adı ayarlanmamış.")
        token = get_token(cfg)
        if not token:
            raise WhatsAppConfigError("WhatsApp erişim anahtarı (token) kayıtlı değil. Ayarlar sayfasından girin.")
        self._token = token
        self._ctx: ssl.SSLContext = mailer.ssl_context()

    def __enter__(self) -> "WhatsAppSession":
        return self

    def __exit__(self, *exc) -> None:
        pass

    def _request(self, path: str, body: bytes, content_type: str) -> dict:
        url = f"{GRAPH_URL}/{self.cfg.wa_phone_number_id.strip()}/{path}"
        req = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={"Authorization": f"Bearer {self._token}", "Content-Type": content_type},
        )
        for attempt in (1, 2):
            try:
                with urllib.request.urlopen(req, timeout=120, context=self._ctx) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                code, text = _error_info(exc.read())
                if code in _FATAL_CODES or exc.code in (401, 403):
                    raise FatalSendError(f"WhatsApp gönderimi durdurdu: {text}") from exc
                if exc.code >= 500 and attempt == 1:
                    log.warning("WhatsApp sunucu hatası %s, tekrar deneniyor", exc.code)
                    continue
                raise SendError(text) from exc
            except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
                if attempt == 2:
                    reason = getattr(exc, "reason", exc)
                    raise ConnectionError(f"WhatsApp sunucusuna bağlanılamadı: {reason}") from exc
                log.warning("WhatsApp bağlantı hatası, tekrar deneniyor: %s", exc)
        raise AssertionError("ulaşılmaz")

    def upload(self, filename: str, content: bytes, mime: str) -> str:
        """Belgeyi Meta'ya yükler, mesajda kullanılacak media id'yi döner (30 gün geçerli)."""
        boundary = uuid.uuid4().hex
        safe_name = filename.replace('"', "'").replace("\r", " ").replace("\n", " ")
        parts = [
            f'--{boundary}\r\nContent-Disposition: form-data; name="messaging_product"\r\n\r\nwhatsapp\r\n'.encode(),
            f'--{boundary}\r\nContent-Disposition: form-data; name="type"\r\n\r\n{mime}\r\n'.encode(),
            (
                f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{safe_name}"\r\n'
                f"Content-Type: {mime}\r\n\r\n"
            ).encode("utf-8")
            + content
            + b"\r\n",
            f"--{boundary}--\r\n".encode(),
        ]
        data = self._request("media", b"".join(parts), f"multipart/form-data; boundary={boundary}")
        media_id = data.get("id")
        if not media_id:
            raise SendError(f"Belge yüklenemedi: {data}")
        return media_id

    def send_document(self, to: str, media_id: str, filename: str, params: list[str]) -> str:
        """Şablon mesajını belgeyle birlikte gönderir. Meta'nın mesaj kimliğini döner.

        Başarılı yanıt mesajın Meta'ya ulaştığını gösterir; alıcının telefonuna teslim
        edildiğini değil (numara WhatsApp kullanmıyorsa mesaj sonradan düşer).
        """
        components: list[dict] = [
            {"type": "header", "parameters": [{"type": "document", "document": {"id": media_id, "filename": filename}}]}
        ]
        if params:
            components.append({"type": "body", "parameters": [{"type": "text", "text": p} for p in params]})
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to,
            "type": "template",
            "template": {
                "name": self.cfg.wa_template_name.strip(),
                "language": {"code": self.cfg.wa_template_lang.strip() or "tr"},
                "components": components,
            },
        }
        data = self._request("messages", json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json")
        messages = data.get("messages") or [{}]
        return messages[0].get("id", "")


def sample_pdf(text: str = "Musavir Postasi - WhatsApp test belgesi") -> bytes:
    """Test mesajı için tek sayfalık küçük PDF."""
    safe = re.sub(r"[^\x20-\x7e]", "?", text).replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 18 Tf 72 720 Td ({safe}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + obj + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)
