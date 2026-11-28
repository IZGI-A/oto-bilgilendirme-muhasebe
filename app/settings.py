"""Uygulama ayarları ve veri klasörü yolları."""
from __future__ import annotations

import json
import os
import sys
import threading
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from .scanner import DEFAULT_SUBPATHS

# Programın eski adı. Veri klasörü (%APPDATA%\\TahakkukMail) mevcut kurulumlar bozulmasın diye bu adla kalır.
APP_NAME = "TahakkukMail"


def data_dir() -> Path:
    """Verilerin tutulduğu klasör (%APPDATA%\\TahakkukMail). Testlerde TAHAKKUK_DATA_DIR ile değiştirilir."""
    override = os.environ.get("TAHAKKUK_DATA_DIR")
    if override:
        base = Path(override)
    elif sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home())) / APP_NAME
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / APP_NAME
    else:
        base = Path.home() / f".{APP_NAME.lower()}"
    base.mkdir(parents=True, exist_ok=True)
    return base


def db_path() -> Path:
    return data_dir() / "app.db"


def log_dir() -> Path:
    path = data_dir() / "logs"
    path.mkdir(exist_ok=True)
    return path


def token_cache_path() -> Path:
    return data_dir() / "msal_token_cache.bin"


def resource_dir() -> Path:
    """templates/ ve static/ klasörlerinin yeri (PyInstaller içinde _MEIPASS)."""
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "app"  # type: ignore[attr-defined]
    return Path(__file__).resolve().parent


DEFAULT_SUBJECT = "{firma} - Tahakkuk Belgeleri"
DEFAULT_BODY = (
    "Sayın {firma},\n\n"
    "Tahakkuk belgeleriniz ektedir:\n\n"
    "{dosya_listesi}\n\n"
    "İyi çalışmalar dileriz."
)

# WhatsApp şablon metni, alan etiketleriyle ({firma}, {bitis}...). Meta'ya girilecek {{1}}, {{2}}'li
# metin ve wa_body_params bundan çıkarılır. Mesaj Meta'da onaylanan metinle gider.
DEFAULT_WA_BODY = "Sayın {firma},\nTahakkuk belgeniz ektedir. İyi çalışmalar dileriz."


@dataclass
class Settings:
    zirvedata_path: str = ""
    # Kişi klasörüne göre taranacak tahakkuk klasörleri
    tahakkuk_paths: list[str] = field(default_factory=lambda: list(DEFAULT_SUBPATHS))
    # "gmail" (uygulama şifresi), "hotmail" (OAuth) veya "smtp" (kullanıcı adı + şifre)
    mail_mode: str = "gmail"
    sender_email: str = ""
    sender_name: str = ""
    azure_client_id: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    # "starttls", "ssl" veya "none"
    smtp_security: str = "starttls"
    subject_template: str = DEFAULT_SUBJECT
    body_template: str = DEFAULT_BODY
    # True: body_template biçimlendirilmiş HTML (ayarlar sayfasındaki düzenleyiciden)
    body_is_html: bool = False
    send_delay_sec: float = 2.0
    max_mail_mb: float = 20.0
    # WhatsApp Business Cloud API (Meta). Erişim anahtarı (token) bilgisayarın şifreli kasasında tutulur.
    whatsapp_enabled: bool = False
    wa_phone_number_id: str = ""
    wa_template_name: str = "tahakkuk_bildirimi"
    wa_template_lang: str = "tr"
    # Şablondaki {{1}}, {{2}}, ... değişkenlerine sırayla yazılacak alanlar
    wa_body_params: list[str] = field(default_factory=lambda: ["firma"])
    wa_template_body: str = DEFAULT_WA_BODY
    wa_template_footer: str = ""


_lock = threading.Lock()


def _settings_file() -> Path:
    return data_dir() / "settings.json"


def load() -> Settings:
    path = _settings_file()
    if not path.exists():
        return Settings()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return Settings()
    known = {f.name for f in fields(Settings)}
    return Settings(**{k: v for k, v in raw.items() if k in known})


def save(settings: Settings) -> None:
    path = _settings_file()
    tmp = path.with_suffix(".tmp")
    with _lock:
        tmp.write_text(json.dumps(asdict(settings), ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
