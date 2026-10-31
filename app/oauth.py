"""Hotmail / Outlook.com için Microsoft OAuth girişi (cihaz kodu akışı)."""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass

import msal
from msal_extensions import FilePersistence, PersistedTokenCache, build_encrypted_persistence

from . import settings

log = logging.getLogger(__name__)

AUTHORITY = "https://login.microsoftonline.com/consumers"
SCOPES = ["https://outlook.office.com/SMTP.Send"]


class OAuthError(Exception):
    pass


def _cache() -> PersistedTokenCache:
    path = str(settings.token_cache_path())
    try:
        # Windows'ta DPAPI ile şifrelenir
        persistence = build_encrypted_persistence(path)
    except Exception:
        log.warning("Şifreli token deposu kullanılamadı, düz dosyaya yazılıyor")
        persistence = FilePersistence(path)
    return PersistedTokenCache(persistence)


def _app(client_id: str) -> msal.PublicClientApplication:
    if not client_id:
        raise OAuthError("Azure uygulama kimliği (Client ID) ayarlanmamış.")
    return msal.PublicClientApplication(client_id, authority=AUTHORITY, token_cache=_cache())


def get_access_token(client_id: str, email: str) -> str:
    app = _app(client_id)
    accounts = app.get_accounts(username=email) or app.get_accounts()
    if accounts:
        result = app.acquire_token_silent(SCOPES, account=accounts[0])
        if result and "access_token" in result:
            return result["access_token"]
    raise OAuthError("Hotmail hesabı bağlı değil veya oturum süresi doldu. Ayarlar > Hesabı bağla.")


def is_connected(client_id: str, email: str) -> bool:
    try:
        get_access_token(client_id, email)
        return True
    except Exception:
        return False


def disconnect(client_id: str) -> None:
    app = _app(client_id)
    for account in app.get_accounts():
        app.remove_account(account)


@dataclass
class DeviceFlowState:
    status: str = "bos"  # bos | bekliyor | basarili | hata
    user_code: str = ""
    verification_uri: str = ""
    message: str = ""
    account: str = ""


class DeviceFlow:
    """Arka planda kullanıcının tarayıcıda giriş yapmasını bekler."""

    def __init__(self):
        self.state = DeviceFlowState()
        self._lock = threading.Lock()

    def start(self, client_id: str) -> DeviceFlowState:
        with self._lock:
            if self.state.status == "bekliyor":
                return self.state
            app = _app(client_id)
            flow = app.initiate_device_flow(scopes=SCOPES)
            if "user_code" not in flow:
                raise OAuthError(flow.get("error_description", "Giriş başlatılamadı"))
            self.state = DeviceFlowState(
                "bekliyor", flow["user_code"], flow["verification_uri"], flow.get("message", "")
            )
        threading.Thread(target=self._wait, args=(app, flow), daemon=True).start()
        return self.state

    def _wait(self, app: msal.PublicClientApplication, flow: dict) -> None:
        try:
            result = app.acquire_token_by_device_flow(flow)
        except Exception as exc:  # ağ hataları vb.
            result = {"error_description": str(exc)}
        with self._lock:
            if "access_token" in result:
                claims = result.get("id_token_claims") or {}
                self.state.status = "basarili"
                self.state.account = claims.get("preferred_username", "")
            else:
                self.state.status = "hata"
                self.state.message = result.get("error_description", "Giriş başarısız")
                log.warning("OAuth girişi başarısız: %s", self.state.message)


device_flow = DeviceFlow()
