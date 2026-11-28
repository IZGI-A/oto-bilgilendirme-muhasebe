"""Yeni sürüm açılırken çalışan eski kopyanın kapatılması."""
import time

import pytest
from fastapi.testclient import TestClient

from app import __version__, main
from app.main import SHUTDOWN_HEADER, SHUTDOWN_PATH, VERSION_PATH, app


@pytest.fixture
def client():
    with TestClient(app, base_url="http://127.0.0.1") as c:
        yield c


def test_version_endpoint(client):
    assert client.get(VERSION_PATH).text == __version__


def test_shutdown_requires_header_and_stops_server(client, monkeypatch):
    class FakeServer:
        should_exit = False

    fake = FakeServer()
    monkeypatch.setattr(main, "_server", fake)
    assert client.post(SHUTDOWN_PATH).status_code == 400
    # Başka bir siteden gelen istek (tarayıcı Origin ekler) reddedilir
    r = client.post(SHUTDOWN_PATH, headers={SHUTDOWN_HEADER: "kapat", "origin": "https://kotu.example"})
    assert r.status_code == 403 and not fake.should_exit

    assert client.post(SHUTDOWN_PATH, headers={SHUTDOWN_HEADER: "kapat"}).text == "kapaniyor"
    for _ in range(50):
        if fake.should_exit:
            break
        time.sleep(0.02)
    assert fake.should_exit


@pytest.mark.parametrize(
    "v, expected",
    [("0.3.0", (0, 3, 0)), ("v0.10.1", (0, 10, 1)), ("0.3.0-beta", (0, 3)), (None, ()), ("", ())],
)
def test_version_tuple(v, expected):
    assert main._version_tuple(v) == expected


def test_listening_pid_from_netstat():
    # Türkçe Windows'ta durum sütunu çevrilmiş olabilir; dinleyen soket 0.0.0.0:0 karşı adresinden anlaşılır
    out = """
Etkin Bağlantılar

  Proto  Yerel Adres            Yabancı Adres          Durum           PID
  TCP    0.0.0.0:135            0.0.0.0:0              DİNLENİYOR      1000
  TCP    127.0.0.1:8765         127.0.0.1:50000        KURULDU         4321
  TCP    127.0.0.1:8765         0.0.0.0:0              DİNLENİYOR      4321
  TCP    127.0.0.1:87650        0.0.0.0:0              DİNLENİYOR      9999
"""
    assert main._listening_pid_windows(out, 8765) == 4321
    assert main._listening_pid_windows(out, 80) is None


@pytest.fixture
def calls(monkeypatch):
    rec = {"open": [], "stop": []}
    monkeypatch.setattr(main.webbrowser, "open", lambda url: rec["open"].append(url))
    monkeypatch.setattr(main, "_stop_running", lambda port, v: rec["stop"].append((port, v)) or rec.get("stop_ok", True))
    return rec


def _running(monkeypatch, version):
    monkeypatch.setattr(main, "_get", lambda port, path, timeout=1: version if path == VERSION_PATH else main.APP_ID)


def test_same_or_newer_version_just_opens(monkeypatch, calls):
    _running(monkeypatch, __version__)
    assert main._replace_or_open(8765) is False
    _running(monkeypatch, "99.0.0")
    assert main._replace_or_open(8765) is False
    assert calls["stop"] == [] and calls["open"] == [main.app_url(8765)] * 2


def test_old_version_is_replaced(monkeypatch, calls):
    _running(monkeypatch, None)  # 0.2.x: sürüm adresi yok
    assert main._replace_or_open(8765) is True
    assert calls["stop"] == [(8765, None)] and calls["open"] == []


def test_old_version_that_cannot_be_stopped_opens_legacy_address(monkeypatch, calls):
    _running(monkeypatch, "0.0.1")
    calls["stop_ok"] = False
    assert main._replace_or_open(8765) is False
    # Eski kopya yeni adı tanımaz; her iki sürümün tanıdığı eski adresle açılır
    assert calls["open"] == ["http://tahakkukmail.localhost:8765/"]


def test_stop_running_refuses_own_process(monkeypatch):
    monkeypatch.setattr(main, "_listening_pid", lambda port: main.os.getpid())
    killed = []
    monkeypatch.setattr(main, "_kill", killed.append)
    assert main._stop_running(8765, None) is False and killed == []
